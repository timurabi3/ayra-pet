#!/usr/bin/env bash
set -euo pipefail

APP_NAME="Ayra Pet"
BUNDLE_ID="xyz.ayrapet.app"
REPO="timurabi3/ayra-pet"
INSTALL_DIR="${INSTALL_DIR:-/Applications}"

fail() { printf 'Ayra Pet: %s\n' "$*" >&2; exit 1; }
[[ "$(uname -s)" == Darwin ]] || fail "This is a macOS application."
TMP="$(mktemp -d)"
MNT="$TMP/mnt"
WORK=""
MOUNTED=0
LOCKED=0
COMMITTED=0
ORIGINAL_ID=""

# macOS renamex_np(RENAME_EXCL) atomically fails if someone else filled the
# destination. Plain mv can silently nest the new app inside a foreign folder.
move_exclusively() {
  /usr/bin/osascript -l JavaScript - "$1" "$2" <<'JXA'
ObjC.import("Foundation");
ObjC.bindFunction("renamex_np", ["int", ["char *", "char *", "unsigned int"]]);
function run(args) {
  const RENAME_EXCL = 0x00000004;
  if ($.renamex_np(args[0], args[1], RENAME_EXCL) !== 0) {
    throw new Error("Cannot safely install the app at this destination.");
  }
}
JXA
}

cleanup() {
  local result=$?
  trap - EXIT
  trap '' HUP INT TERM
  if [[ -n "$WORK" ]]; then
    # The backup is the only copy of the previous app until the final rename.
    if [[ "$COMMITTED" == 0 && ( -e "$WORK/previous.app" || -L "$WORK/previous.app" ) ]]; then
      if ! move_exclusively "$WORK/previous.app" "$DEST"; then
        printf 'The previous app is safe at %s/previous.app\n' "$WORK" >&2
        WORK=""
        result=1
      fi
    fi
    if [[ -n "$WORK" ]]; then rm -rf "$WORK"; fi
  fi
  if [[ "$LOCKED" == 1 ]]; then rmdir "$LOCK" || true; fi
  if [[ "$MOUNTED" == 1 ]] && ! hdiutil detach "$MNT" -quiet; then
    printf 'Eject the disk image at %s before removing %s.\n' "$MNT" "$TMP" >&2
  else
    rm -rf "$TMP"
  fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# Resolve one immutable release URL and its digest together, even across a
# release change. No application is opened to read the saved JSON.
fetch_release_file() {
  # Allow a slow image download while bounding metadata and stalled transfers.
  curl -q -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 15 \
    --speed-limit 1024 --speed-time 60 --max-time "$3" --retry 2 "$1" -o "$2"
}
echo "Checking the latest $APP_NAME release..."
fetch_release_file "https://api.github.com/repos/$REPO/releases/latest" "$TMP/release.json" 30
RELEASE="$(/usr/bin/osascript -l JavaScript - "$TMP/release.json" <<'JXA'
ObjC.import("Foundation");
function run(args) {
  const data = JSON.parse(ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(
    args[0], $.NSUTF8StringEncoding, null)));
  const tag = data.tag_name;
  if (data.draft || data.prerelease || !/^v\d+\.\d+\.\d+$/.test(tag)) {
    throw new Error("No stable Ayra Pet release found.");
  }
  const asset = data.assets.find(a => a.name === "AyraPet-" + tag + "-macOS.dmg");
  if (!asset || !/^sha256:[a-f0-9]{64}$/.test(asset.digest)) {
    throw new Error("The release has no verified macOS download.");
  }
  return tag + " " + asset.digest.slice(7);
}
JXA
)"
read -r TAG EXPECTED <<< "$RELEASE"
echo "Downloading $APP_NAME $TAG..."
fetch_release_file "https://github.com/$REPO/releases/download/$TAG/AyraPet-$TAG-macOS.dmg" "$TMP/app.dmg" 1800
ACTUAL="$(shasum -a 256 < "$TMP/app.dmg")"
[[ "${ACTUAL%% *}" == "$EXPECTED" ]] || fail "Download checksum mismatch."
hdiutil verify "$TMP/app.dmg" -quiet

mkdir -p "$MNT" "$INSTALL_DIR"
INSTALL_DIR="$(cd "$INSTALL_DIR" && pwd -P)"
DEST="$INSTALL_DIR/$APP_NAME.app"
LOCK="$INSTALL_DIR/.ayra-pet-install.lock"
mkdir "$LOCK" || fail "Another installer may be running. Check $LOCK."
LOCKED=1
WORK="$(mktemp -d "$INSTALL_DIR/.ayra-pet-install.XXXXXXXX")"
bundle_id() {
  /usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$1/Contents/Info.plist"
}
# Compare stable versions as fixed-width decimal fields. Reject unknown
# versions without changing an installed application.
version_key() {
  local major minor patch
  [[ "$1" =~ ^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}$ ]] || return 1
  IFS=. read -r major minor patch <<< "$1"
  printf '%09d%09d%09d' "$((10#$major))" "$((10#$minor))" "$((10#$patch))"
}

if [[ -e "$DEST" || -L "$DEST" ]]; then
  ORIGINAL_ID="$(stat -f "%d:%i" "$DEST")"
  [[ -d "$DEST" && ! -L "$DEST" && "$(bundle_id "$DEST")" == "$BUNDLE_ID" ]] \
    || fail "An unrelated item already exists at $DEST."
  CURRENT="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$DEST/Contents/Info.plist")" \
    || fail "Could not read the installed app version."
  INSTALLED_KEY="$(version_key "$CURRENT")" || fail "Unknown installed version. Kept the existing app."
  RELEASE_KEY="$(version_key "${TAG#v}")" || fail "Invalid release version."
  if [[ "$INSTALLED_KEY" > "$RELEASE_KEY" ]]; then
    fail "Installed Ayra Pet $CURRENT is newer than $TAG. Kept the existing app."
  fi
fi

hdiutil attach "$TMP/app.dmg" -readonly -nobrowse -quiet -mountpoint "$MNT"
MOUNTED=1
SOURCE="$MNT/$APP_NAME.app"
STAGED="$WORK/$APP_NAME.app"
[[ -d "$SOURCE" && ! -L "$SOURCE" ]] || fail "Expected app missing from the disk image."
ditto "$SOURCE" "$STAGED"
[[ "$(bundle_id "$STAGED")" == "$BUNDLE_ID" ]] || fail "Unexpected app identifier."
VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$STAGED/Contents/Info.plist")"
[[ "v$VERSION" == "$TAG" ]] || fail "The app version does not match the release."
[[ -x "$STAGED/Contents/MacOS/$APP_NAME" ]] || fail "Missing app executable."
codesign --verify --deep --strict "$STAGED"
hdiutil detach "$MNT" -quiet
MOUNTED=0

# Both renames stay on the destination volume. EXIT restores the old app if
# committing the fully verified copy fails, even when the script is interrupted.
if [[ -n "$ORIGINAL_ID" ]]; then
  [[ "$(stat -f "%d:%i" "$DEST")" == "$ORIGINAL_ID" ]] || fail "Installation destination changed."
  mv "$DEST" "$WORK/previous.app"
  [[ "$(stat -f "%d:%i" "$WORK/previous.app")" == "$ORIGINAL_ID" &&
     "$(bundle_id "$WORK/previous.app")" == "$BUNDLE_ID" ]] || fail "Installed app changed."
fi
move_exclusively "$STAGED" "$DEST"
COMMITTED=1
echo "Installed $APP_NAME $TAG -> $DEST"
if [[ "${NO_OPEN:-0}" != "1" ]]; then
  open "$DEST" || true
fi
