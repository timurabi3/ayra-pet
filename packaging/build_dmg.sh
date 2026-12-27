#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-/Library/Frameworks/Python.framework/Versions/3.13/bin/python3}"
VERSION="${VERSION:-$("$PYTHON_BIN" -c 'import updater; print(updater.APP_VERSION)')}"
APP_NAME="Ayra Pet"
DMG_NAME="AyraPet-v${VERSION}-macOS.dmg"
LATEST_DMG_NAME="AyraPet-macOS.dmg"

"$PYTHON_BIN" -c "import UserNotifications"
"$PYTHON_BIN" packaging/make_icon.py

rm -rf build dist "${APP_NAME}.spec"
"$PYTHON_BIN" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --target-arch universal2 \
  --name "$APP_NAME" \
  --osx-bundle-identifier xyz.ayrapet.app \
  --icon packaging/AyraPet.icns \
  --add-data "assets:assets" \
  --add-data "face-contract.json:." \
  --add-data "pet-behaviour.json:." \
  --hidden-import objc \
  --hidden-import AppKit \
  --hidden-import Foundation \
  --hidden-import Quartz \
  --hidden-import CoreFoundation \
  --hidden-import UserNotifications \
  --hidden-import Speech \
  --hidden-import AVFoundation \
  --hidden-import ApplicationServices \
  --hidden-import HIServices \
  --hidden-import CoreAudio \
  --hidden-import certifi \
  --exclude-module mcp \
  --exclude-module pydantic \
  --exclude-module pydantic_core \
  --exclude-module cryptography \
  --exclude-module cffi \
  --exclude-module brotli \
  --exclude-module watchdog \
  --exclude-module pygments \
  --exclude-module anyio \
  --exclude-module httpx \
  --exclude-module httpcore \
  --exclude-module setuptools \
  --exclude-module pkg_resources \
  --exclude-module pytest \
  --exclude-module numpy \
  --exclude-module PIL \
  --exclude-module tkinter \
  ayra_pet_mac.py

PLIST="dist/${APP_NAME}.app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString ${VERSION}" "$PLIST" || \
  /usr/libexec/PlistBuddy -c "Add :CFBundleShortVersionString string ${VERSION}" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion ${VERSION}" "$PLIST" || \
  /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string ${VERSION}" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :LSMinimumSystemVersion 11.0" "$PLIST" 2>/dev/null || \
  /usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string 11.0" "$PLIST"
/usr/libexec/PlistBuddy -c "Delete :LSUIElement" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :LSUIElement bool true" "$PLIST"
/usr/libexec/PlistBuddy -c "Delete :NSMicrophoneUsageDescription" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSMicrophoneUsageDescription string 'Ayra Pet uses your microphone only when voice mode is enabled by you.'" "$PLIST"
/usr/libexec/PlistBuddy -c "Delete :NSSpeechRecognitionUsageDescription" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSSpeechRecognitionUsageDescription string 'Ayra Pet uses on-device speech recognition when voice mode is active.'" "$PLIST"
/usr/libexec/PlistBuddy -c "Delete :NSScreenCaptureUsageDescription" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSScreenCaptureUsageDescription string 'Ayra Pet captures screenshots only when you ask or grant screen access.'" "$PLIST"
/usr/libexec/PlistBuddy -c "Delete :NSAppleEventsUsageDescription" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSAppleEventsUsageDescription string 'Ayra Pet opens applications and automates controls you request.'" "$PLIST"

codesign --force --deep --sign - "dist/${APP_NAME}.app"
codesign --verify --deep --strict "dist/${APP_NAME}.app"

# Enforce universal2 (x86_64 + arm64) on every Mach-O binary inside the bundle.
"$PYTHON_BIN" -c '
import os, subprocess, sys
root = "dist/Ayra Pet.app"
bad = []
checked = 0
for dp, _, files in os.walk(root):
    for f in files:
        p = os.path.join(dp, f)
        if os.path.islink(p):
            continue
        if f.endswith((".so", ".dylib")) or "/MacOS/" in p or f == "Python":
            res = subprocess.run(["lipo", "-archs", p], capture_output=True, text=True)
            if res.returncode != 0:
                continue
            checked += 1
            archs = set(res.stdout.split())
            if not {"x86_64", "arm64"} <= archs:
                bad.append((os.path.relpath(p, root), sorted(archs)))
print(f"universal2 check: {checked} Mach-O binaries verified, non-universal: {len(bad)}")
if bad:
    for rel, archs in bad[:20]:
        print("  ERROR non-universal:", rel, archs, file=sys.stderr)
    sys.exit(1)
'

STAGE="dist/dmg-stage"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "dist/${APP_NAME}.app" "${STAGE}/${APP_NAME}.app"
ln -s /Applications "${STAGE}/Applications"

hdiutil create \
  -volname "$APP_NAME" \
  -srcfolder "$STAGE" \
  -ov \
  -format UDZO \
  "dist/${DMG_NAME}"

hdiutil verify "dist/${DMG_NAME}"
cp "dist/${DMG_NAME}" "dist/${LATEST_DMG_NAME}"
rm -rf "$STAGE" "${APP_NAME}.spec"
ls -lh "dist/${DMG_NAME}" "dist/${LATEST_DMG_NAME}"
