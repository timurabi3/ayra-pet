#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-/Library/Frameworks/Python.framework/Versions/3.13/bin/python3}"
VERSION="${VERSION:-$("$PYTHON_BIN" -c 'import updater; print(updater.APP_VERSION)')}"
APP_NAME="Ayra Pet"
DMG_NAME="AyraPet-v${VERSION}-macOS.dmg"

"$PYTHON_BIN" packaging/make_icon.py

rm -rf build dist "${APP_NAME}.spec"
"$PYTHON_BIN" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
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
  --hidden-import Speech \
  --hidden-import AVFoundation \
  --hidden-import ApplicationServices \
  --hidden-import HIServices \
  --hidden-import CoreAudio \
  --hidden-import certifi \
  ayra_pet_mac.py

PLIST="dist/${APP_NAME}.app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString ${VERSION}" "$PLIST" || \
  /usr/libexec/PlistBuddy -c "Add :CFBundleShortVersionString string ${VERSION}" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion ${VERSION}" "$PLIST" || \
  /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string ${VERSION}" "$PLIST"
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
rm -rf "$STAGE" "${APP_NAME}.spec"
ls -lh "dist/${DMG_NAME}"
