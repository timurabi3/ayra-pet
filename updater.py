#!/usr/bin/env python3
"""Native macOS auto-updater for Ayra Pet.

Checks GitHub Releases (over HTTPS with verified CAs), downloads the release
`.dmg`, verifies byte size + SHA-256 + `hdiutil verify` + `codesign`, stages
`Ayra Pet.app`, and performs a rollback-safe atomic swap + relaunch.
"""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import providers

APP_VERSION = "1.1.3"
DEFAULT_REPO = "timurabi3/ayra-pet"
BUNDLE_ID = "xyz.ayrapet.app"
APP_BUNDLE_NAME = "Ayra Pet.app"
CHECK_INTERVALS = ["startup", "daily", "weekly"]
INTERVAL_SECONDS = {"startup": 0, "daily": 86400, "weekly": 604800}
DEFAULTS = {
    "auto_check": True,
    "auto_install": False,
    "check_interval": "daily",
}
ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "api.github.com",
})
MAX_DMG_BYTES = 500 * 1024 * 1024

_HEX64_RE = re.compile(r"([0-9a-fA-F]{64})")
_BODY_SHA_RE = re.compile(r"SHA-?256.{0,120}?\b([0-9a-fA-F]{64})\b", re.IGNORECASE)
_DMG_PREF_RE = re.compile(r"ayrapet.*macos.*\.dmg$", re.IGNORECASE)

_SWAP_SCRIPT = """
PID="$1"
TARGET="$2"
STAGED="$3"
BACKUP="$4"
TMPDIR="$5"
RELAUNCH="$6"

WAITED=0
while [ "$WAITED" -lt 150 ]; do
  if ! kill -0 "$PID" 2>/dev/null; then
    break
  fi
  sleep 0.1
  WAITED=$((WAITED + 1))
done

rm -rf "$BACKUP"
if [ -e "$TARGET" ]; then
  mv "$TARGET" "$BACKUP" || exit 1
fi

if ! ditto "$STAGED" "$TARGET"; then
  rm -rf "$TARGET"
  if [ -e "$BACKUP" ]; then
    mv "$BACKUP" "$TARGET"
  fi
  exit 1
fi

rm -rf "$BACKUP" "$TMPDIR"
if [ "$RELAUNCH" = "1" ]; then
  open -n "$TARGET"
fi
""".strip()


class UpdateError(RuntimeError):
    """Raised when downloading, verifying, or staging an update fails."""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag: str
    name: str
    notes: str
    html_url: str
    dmg_name: str
    dmg_url: str
    dmg_size: int
    sha256: str


@dataclass(frozen=True)
class CheckResult:
    status: str  # "update_available" | "up_to_date" | "error"
    current_version: str
    release: ReleaseInfo | None = None
    message: str = ""


def current_version() -> str:
    """Return the running app version (Info.plist when frozen, else APP_VERSION)."""
    if getattr(sys, "frozen", False):
        try:
            from Foundation import NSBundle

            info = NSBundle.mainBundle().infoDictionary() or {}
            ver = str(info.get("CFBundleShortVersionString") or "").strip()
            if ver:
                return ver
        except Exception:
            pass
    return APP_VERSION


def parse_version(text: str) -> tuple[tuple[int, ...], int, str]:
    """Parse semver-like tag into ((major, minor, patch, ...), stable_flag, prerelease)."""
    raw = str(text or "").strip().lstrip("vV")
    if not raw:
        return ((0,), 0, "")
    core_part = raw.split("+", 1)[0]
    if "-" in core_part:
        nums_str, pre = core_part.split("-", 1)
        stable = 0
    else:
        nums_str, pre = core_part, ""
        stable = 1
    parts = []
    for token in nums_str.split("."):
        digits = re.match(r"(\d+)", token.strip())
        parts.append(int(digits.group(1)) if digits else 0)
    if not parts:
        parts = [0]
    return (tuple(parts), stable, pre.lower())


def is_newer(remote_version: str, local_version: str) -> bool:
    """Return True if remote_version is strictly newer than local_version."""
    r_nums, r_stable, r_pre = parse_version(remote_version)
    l_nums, l_stable, l_pre = parse_version(local_version)
    width = max(len(r_nums), len(l_nums))
    r_pad = r_nums + (0,) * (width - len(r_nums))
    l_pad = l_nums + (0,) * (width - len(l_nums))
    if r_pad != l_pad:
        return r_pad > l_pad
    if r_stable != l_stable:
        return r_stable > l_stable
    return r_pre > l_pre


def update_settings(cfg_data: dict | None) -> dict:
    """Normalize the `updates` config block against safe consumer defaults."""
    raw = (cfg_data or {}).get("updates")
    block = raw if isinstance(raw, dict) else {}
    interval = str(block.get("check_interval", DEFAULTS["check_interval"])).strip().lower()
    if interval not in CHECK_INTERVALS:
        interval = DEFAULTS["check_interval"]
    return {
        "auto_check": bool(block.get("auto_check", DEFAULTS["auto_check"])),
        "auto_install": bool(block.get("auto_install", DEFAULTS["auto_install"])),
        "check_interval": interval,
    }


def state_path() -> Path:
    """Return the path to the updater persistent state file."""
    override = os.environ.get("AYRA_PET_UPDATER_STATE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Application Support" / "AyraPet" / "updater-state.json"


def load_state() -> dict:
    """Load persisted updater state (last check timestamp, skipped version)."""
    path = state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    """Persist updater state atomically."""
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))


def should_auto_check(
    cfg_data: dict | None,
    state: dict | None,
    now: float | None = None,
    is_startup: bool = False,
) -> bool:
    """Return True when an automatic background update check should run now."""
    cfg = update_settings(cfg_data)
    if not cfg["auto_check"]:
        return False
    interval = cfg["check_interval"]
    if interval == "startup":
        return bool(is_startup)
    ts_now = time.time() if now is None else float(now)
    last_ts = float((state or {}).get("last_check_ts", 0) or 0)
    return (ts_now - last_ts) >= INTERVAL_SECONDS[interval]


def is_allowed_url(url: str) -> bool:
    """Return True only for HTTPS URLs pointing at allowlisted GitHub hosts."""
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and host in ALLOWED_DOWNLOAD_HOSTS


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow HTTP redirects only toward HTTPS GitHub/CDN hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not is_allowed_url(resolved):
            raise UpdateError(f"Blocked redirect to untrusted host: {resolved}")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def extract_sha256(release_json: dict, asset: dict) -> str:
    """Extract a lowercase 64-hex SHA-256 digest from asset metadata or release notes."""
    digest = str((asset or {}).get("digest") or "").strip()
    if digest.lower().startswith("sha256:"):
        match = _HEX64_RE.search(digest)
        if match:
            return match.group(1).lower()
    body = str((release_json or {}).get("body") or "")
    body_match = _BODY_SHA_RE.search(body)
    if body_match:
        return body_match.group(1).lower()
    return ""


def parse_release(payload: dict) -> ReleaseInfo | None:
    """Parse a GitHub Release JSON object into ReleaseInfo, selecting the macOS DMG."""
    if not isinstance(payload, dict):
        return None
    if payload.get("draft") or payload.get("prerelease"):
        return None
    tag = str(payload.get("tag_name") or "").strip()
    if not tag:
        return None
    assets = payload.get("assets") or []
    dmg_assets = [
        a for a in assets
        if isinstance(a, dict)
        and str(a.get("name") or "").lower().endswith(".dmg")
        and is_allowed_url(str(a.get("browser_download_url") or ""))
    ]
    if not dmg_assets:
        return None
    preferred = [a for a in dmg_assets if _DMG_PREF_RE.search(str(a.get("name") or ""))]
    asset = preferred[0] if preferred else dmg_assets[0]
    html_url = str(payload.get("html_url") or f"https://github.com/{DEFAULT_REPO}/releases/tag/{tag}")
    return ReleaseInfo(
        version=tag.lstrip("vV"),
        tag=tag,
        name=str(payload.get("name") or tag),
        notes=str(payload.get("body") or ""),
        html_url=html_url,
        dmg_name=str(asset.get("name") or "AyraPet-macOS.dmg"),
        dmg_url=str(asset.get("browser_download_url") or ""),
        dmg_size=int(asset.get("size") or 0),
        sha256=extract_sha256(payload, asset),
    )


def _https_opener():
    return urllib.request.build_opener(
        _SafeRedirectHandler,
        urllib.request.HTTPSHandler(context=providers.ca_context()),
    )


def check_for_update(
    current: str | None = None,
    repo: str = DEFAULT_REPO,
    timeout: float = 15.0,
) -> CheckResult:
    """Query GitHub Releases for the latest stable release."""
    local = current or current_version()
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"AyraPet/{local}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with _https_opener().open(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return CheckResult("error", local, None, "No published releases found on GitHub.")
        if exc.code == 403:
            return CheckResult("error", local, None, "GitHub API rate limit reached; try again later.")
        return CheckResult("error", local, None, f"GitHub returned HTTP {exc.code}.")
    except (urllib.error.URLError, OSError, json.JSONDecodeError, UpdateError) as exc:
        return CheckResult("error", local, None, str(exc))

    release = parse_release(payload)
    if release is None:
        return CheckResult("error", local, None, "Latest release has no macOS .dmg installer.")

    try:
        st = load_state()
        st["last_check_ts"] = time.time()
        st["last_seen_version"] = release.version
        save_state(st)
    except OSError:
        pass

    if is_newer(release.version, local):
        return CheckResult(
            "update_available",
            local,
            release,
            f"v{release.version} available (current v{local}).",
        )
    return CheckResult("up_to_date", local, release, f"v{local} is up to date.")


def running_app_bundle_path() -> Path | None:
    """Return the enclosing `.app` bundle path when running frozen, else None."""
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable).resolve()
    for parent in exe.parents:
        if parent.suffix == ".app" and (parent / "Contents" / "Info.plist").is_file():
            return parent
    return None


def can_replace_bundle(app_path: Path | None) -> tuple[bool, str]:
    """Check whether the running app bundle can be atomically swapped in place."""
    if app_path is None:
        return (False, "Running from source checkout")
    path_str = str(app_path)
    if "/AppTranslocation/" in path_str or path_str.startswith("/Volumes/"):
        return (False, "Move Ayra Pet.app to Applications to enable one-click updates.")
    if not (os.access(app_path.parent, os.W_OK) and os.access(app_path, os.W_OK)):
        return (False, f"No write permission for {app_path.parent}; opening DMG instead.")
    return (True, "")


def download_and_verify(
    release: ReleaseInfo,
    dest_dir: Path,
    progress_cb=None,
    timeout: float = 180.0,
) -> Path:
    """Download the release DMG into dest_dir and verify size, SHA-256, and hdiutil."""
    if not is_allowed_url(release.dmg_url):
        raise UpdateError(f"Blocked untrusted download URL: {release.dmg_url}")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(release.dmg_name).name or "AyraPet-update.dmg"
    dmg_path = dest_dir / safe_name

    req = urllib.request.Request(
        release.dmg_url,
        headers={"User-Agent": f"AyraPet/{current_version()}"},
    )
    hasher = hashlib.sha256()
    downloaded = 0
    try:
        with _https_opener().open(req, timeout=timeout) as resp:
            total_hdr = resp.headers.get("Content-Length")
            total = int(total_hdr) if (total_hdr and total_hdr.isdigit()) else int(release.dmg_size or 0)
            with dmg_path.open("wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > MAX_DMG_BYTES:
                        raise UpdateError("Downloaded file exceeds maximum allowed DMG size.")
                    out.write(chunk)
                    hasher.update(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)
    except Exception as exc:
        dmg_path.unlink(missing_ok=True)
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError(f"Download failed: {exc}") from exc

    if release.dmg_size > 0 and downloaded != release.dmg_size:
        dmg_path.unlink(missing_ok=True)
        raise UpdateError(f"Download size mismatch ({downloaded} != {release.dmg_size} bytes).")

    digest = hasher.hexdigest().lower()
    if release.sha256 and digest != release.sha256.lower():
        dmg_path.unlink(missing_ok=True)
        raise UpdateError("SHA-256 verification failed for downloaded DMG.")

    verify = subprocess.run(
        ["hdiutil", "verify", str(dmg_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode != 0:
        dmg_path.unlink(missing_ok=True)
        err = (verify.stderr or verify.stdout or "hdiutil verify failed").strip()
        raise UpdateError(f"DMG integrity check failed: {err}")

    return dmg_path


def _detach_mount(mount_point: str) -> None:
    res = subprocess.run(
        ["hdiutil", "detach", mount_point, "-quiet"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        subprocess.run(
            ["hdiutil", "detach", mount_point, "-force", "-quiet"],
            capture_output=True,
            text=True,
            check=False,
        )


def stage_app_from_dmg(dmg_path: Path, stage_dir: Path) -> Path:
    """Mount verified DMG, validate Ayra Pet.app bundle ID & codesign, and stage it."""
    attach = subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-readonly", "-plist", str(dmg_path)],
        capture_output=True,
        check=False,
    )
    if attach.returncode != 0:
        err = attach.stderr.decode("utf-8", "replace").strip()
        raise UpdateError(f"Could not mount DMG: {err}")

    try:
        plist = plistlib.loads(attach.stdout)
    except Exception as exc:
        raise UpdateError(f"Could not parse hdiutil output: {exc}") from exc

    mount_point = None
    for entity in plist.get("system-entities", []):
        mp = entity.get("mount-point")
        if mp:
            mount_point = mp
            break
    if not mount_point:
        raise UpdateError("Mounted DMG reported no mount point.")

    stage_dir = Path(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged_app = stage_dir / APP_BUNDLE_NAME
    try:
        src_app = Path(mount_point) / APP_BUNDLE_NAME
        if src_app.is_symlink() or not src_app.is_dir():
            raise UpdateError(f"'{APP_BUNDLE_NAME}' missing inside DMG.")
        info_path = src_app / "Contents" / "Info.plist"
        if not info_path.is_file():
            raise UpdateError("Mounted app bundle is missing Contents/Info.plist.")
        with info_path.open("rb") as f:
            info = plistlib.load(f)
        if str(info.get("CFBundleIdentifier") or "") != BUNDLE_ID:
            raise UpdateError("App bundle identifier mismatch inside DMG.")
        if not (src_app / "Contents" / "MacOS" / "Ayra Pet").is_file():
            raise UpdateError("App bundle executable is missing inside DMG.")

        copy = subprocess.run(
            ["ditto", str(src_app), str(staged_app)],
            capture_output=True,
            text=True,
            check=False,
        )
        if copy.returncode != 0:
            raise UpdateError(f"Failed to stage app bundle: {copy.stderr.strip()}")
    finally:
        _detach_mount(mount_point)

    sign = subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", str(staged_app)],
        capture_output=True,
        text=True,
        check=False,
    )
    if sign.returncode != 0:
        raise UpdateError(f"Code signature verification failed: {sign.stderr.strip()}")

    subprocess.run(
        ["xattr", "-dr", "com.apple.quarantine", str(staged_app)],
        capture_output=True,
        check=False,
    )
    return staged_app


def spawn_replace_and_relaunch(
    target_app: Path,
    staged_app: Path,
    temp_dir: Path,
    pid: int | None = None,
    launch_after: bool = True,
) -> subprocess.Popen:
    """Spawn a detached helper that waits for exit, swaps target_app atomically, and relaunches."""
    target = Path(target_app).resolve()
    staged = Path(staged_app).resolve()
    tmp_root = Path(temp_dir).resolve()
    wait_pid = os.getpid() if pid is None else int(pid)
    backup_app = target.parent / f".{target.name}.old.{os.getpid()}"
    return subprocess.Popen(
        [
            "/bin/sh",
            "-c",
            _SWAP_SCRIPT,
            "ayra-updater",
            str(wait_pid),
            str(target),
            str(staged),
            str(backup_app),
            str(tmp_root),
            "1" if launch_after else "0",
        ],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
