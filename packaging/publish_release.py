#!/usr/bin/env python3
"""Create or update a GitHub Release for Ayra Pet and upload Universal DMG assets.

Uses git's credential helper for authentication and honors SSL_CERT_FILE / certifi
so uploads work behind local HTTPS proxies where Go-based CLIs fail TLS trust.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

REPO = os.environ.get("AYRA_GITHUB_REPO", "timurabi3/ayra-pet")
ROOT = Path(__file__).resolve().parent.parent


def read_app_version() -> str:
    text = (ROOT / "updater.py").read_text(encoding="utf-8")
    match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not match:
        raise RuntimeError("Could not find APP_VERSION in updater.py")
    return match.group(1)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_bin() -> str:
    for candidate in ("/opt/homebrew/bin/git", "/usr/local/bin/git", "git"):
        if candidate == "git" or Path(candidate).exists():
            return candidate
    return "git"


def github_token() -> str:
    env_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if env_token:
        return env_token.strip()
    proc = subprocess.run(
        [git_bin(), "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        check=True,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("No GitHub password/token returned by git credential fill")


def ssl_context() -> ssl.SSLContext:
    cafile = os.environ.get("SSL_CERT_FILE")
    if cafile and Path(cafile).is_file():
        return ssl.create_default_context(cafile=cafile)
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def api_request(
    url: str,
    token: str,
    ctx: ssl.SSLContext,
    method: str = "GET",
    payload: dict | None = None,
    raw_bytes: bytes | None = None,
    content_type: str = "application/json",
) -> dict | None:
    data: bytes | None = raw_bytes
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ayra-pet-release-publisher/1.0",
            **({"Content-Type": content_type} if data is not None else {}),
        },
    )
    with urllib.request.urlopen(req, context=ctx, timeout=180) as resp:
        body = resp.read()
        if not body:
            return None
        return json.loads(body.decode("utf-8"))


def get_or_create_release(
    tag: str, name: str, body: str, token: str, ctx: ssl.SSLContext
) -> dict:
    base = f"https://api.github.com/repos/{REPO}/releases"
    try:
        existing = api_request(f"{base}/tags/{urllib.parse.quote(tag)}", token, ctx)
        assert existing is not None
        updated = api_request(
            f"{base}/{existing['id']}",
            token,
            ctx,
            method="PATCH",
            payload={"tag_name": tag, "name": name, "body": body, "draft": False, "prerelease": False},
        )
        assert updated is not None
        return updated
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    created = api_request(
        base,
        token,
        ctx,
        method="POST",
        payload={"tag_name": tag, "name": name, "body": body, "draft": False, "prerelease": False},
    )
    assert created is not None
    return created


def upload_asset(release: dict, asset_path: Path, token: str, ctx: ssl.SSLContext) -> dict:
    for existing in release.get("assets", []):
        if existing.get("name") == asset_path.name:
            api_request(
                f"https://api.github.com/repos/{REPO}/releases/assets/{existing['id']}",
                token,
                ctx,
                method="DELETE",
            )
    upload_tmpl = release["upload_url"].split("{", 1)[0]
    upload_url = f"{upload_tmpl}?name={urllib.parse.quote(asset_path.name)}"
    raw = asset_path.read_bytes()
    uploaded = api_request(
        upload_url,
        token,
        ctx,
        method="POST",
        raw_bytes=raw,
        content_type="application/octet-stream",
    )
    assert uploaded is not None
    return uploaded


def main() -> int:
    version = read_app_version()
    tag = f"v{version}"
    versioned_dmg = ROOT / "dist" / f"AyraPet-{tag}-macOS.dmg"
    latest_dmg = ROOT / "dist" / "AyraPet-macOS.dmg"
    for path in (versioned_dmg, latest_dmg):
        if not path.is_file():
            raise FileNotFoundError(f"Missing build artifact: {path}")

    checksum = sha256_file(versioned_dmg)
    size_mb = versioned_dmg.stat().st_size / (1000 * 1000)
    body = "\n".join(
        [
            f"## Ayra Pet {tag} — Universal macOS (Intel x86_64 & Apple Silicon arm64)",
            "",
            "- **Hide Pet & Instant Restore:** New `Hide pet` action in the right-click menu (directly below `Snooze 30 min` and inside text context menus). Adds a compact temporary menu-bar icon (`Show pet`) while hidden or snoozed, stops active voice capture, closes chat cleanly, and restores on reopening Ayra Pet from Spotlight or Applications.",
            "- **28+ Language Voice + Auto Mode:** On-device multilingual voice mode with automatic reply-language matching.",
            "- **Universal2 Binary (`arm64` + `x86_64`):** Runs natively on both Apple Silicon and Intel Macs (`macOS 11+`).",
            "- **Low Idle CPU (`~0.4%`):** Adaptive idle tick rate (`8 Hz`), repaint/window-move deduplication, cursor evade throttling, and lightweight pure-stdlib MCP stdio bridge.",
            "",
            f"Size: `{size_mb:.1f} MB` ({versioned_dmg.stat().st_size} bytes)",
            "",
            f"SHA-256 ({versioned_dmg.name}): `{checksum}`",
        ]
    )

    token = github_token()
    ctx = ssl_context()
    release = get_or_create_release(
        tag=tag,
        name=f"Ayra Pet {tag} (Universal macOS)",
        body=body,
        token=token,
        ctx=ctx,
    )
    # Upload versioned DMG first so updater.py picks the versioned asset name first.
    for path in (versioned_dmg, latest_dmg):
        uploaded = upload_asset(release, path, token, ctx)
        print(f"Uploaded {uploaded['name']} -> {uploaded['browser_download_url']} ({uploaded['size']} bytes)")
    print(f"Release ready: {release['html_url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
