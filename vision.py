#!/usr/bin/env python3
"""Images, ready for a model that can see.

`deepseek-flash` reads images sent inline as base64 data URLs (measured
2026-10-11: a test invoice read exactly, ~190 tokens). A Retina window capture
is megabytes and every request of a turn re-sends the whole conversation, so
each image is converted once — JPEG, at most 1568 px on its longest side — and
cached. `sips` ships with macOS and reads PNG, JPEG, HEIC, TIFF, GIF and WebP,
so this module needs no AppKit.
"""
import base64
import hashlib
import os
import subprocess

MAX_SIDE = 1568
JPEG_QUALITY = 80
KEEP_FILES = 200
SIPS = "/usr/bin/sips"
SIPS_TIMEOUT_SEC = 20
CACHE_DIR = os.path.expanduser(
    os.environ.get("AYRA_PET_VISION_CACHE") or "~/.ayra/pet-vision-cache")
# Where screenshots are written. Shared by the tool that writes them and the
# transcript, which attaches a screenshot only if its marker points in here.
SCREENS_DIR = os.path.expanduser(os.environ.get("AYRA_PET_SCREENS") or "~/.ayra/pet-screens")


class VisionError(Exception):
    """An image could not be prepared for the model."""


def prepare(path, directory=None, run=None):
    """JPEG bytes of the image at `path`, at most MAX_SIDE px on its longest side."""
    run = run or subprocess.run
    directory = directory or CACHE_DIR
    path = os.path.expanduser(str(path))
    try:
        stat = os.stat(path)
    except OSError:
        raise VisionError(f"not a file: {path}")
    key = f"{os.path.realpath(path)}|{stat.st_size}|{stat.st_mtime_ns}"
    os.makedirs(directory, exist_ok=True)
    target = os.path.join(directory, hashlib.sha1(key.encode()).hexdigest() + ".jpg")
    if not os.path.isfile(target):
        _convert(path, target, run)
        _prune(directory)
    with open(target, "rb") as handle:
        return handle.read()


def image_part(path, detail="high", directory=None):
    """The OpenAI-style content part DeepSeek takes for one image."""
    data = prepare(path, directory=directory)
    return {"type": "image_url", "image_url": {
        "url": "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"),
        "detail": detail}}


def _sips(run, arguments):
    try:
        return run([SIPS] + arguments, capture_output=True, text=True,
                   timeout=SIPS_TIMEOUT_SEC)
    except (OSError, subprocess.SubprocessError) as exc:
        raise VisionError(f"sips failed: {exc}")


def _convert(path, target, run):
    probe = _sips(run, ["-g", "pixelWidth", "-g", "pixelHeight", path])
    sizes = [int(word) for word in (probe.stdout or "").split() if word.isdigit()]
    if probe.returncode != 0 or len(sizes) < 2:
        raise VisionError(f"not an image sips can read: {path}")
    arguments = ["-s", "format", "jpeg", "-s", "formatOptions", str(JPEG_QUALITY)]
    if max(sizes[-2:]) > MAX_SIDE:
        # Only ever shrink: sips -Z enlarges a smaller image to the limit too.
        arguments = ["-Z", str(MAX_SIDE)] + arguments
    temporary = target[:-4] + ".part.jpg"
    result = _sips(run, arguments + [path, "--out", temporary])
    if (result.returncode != 0 or not os.path.isfile(temporary)
            or not os.path.getsize(temporary)):
        _remove(temporary)
        detail = (result.stderr or result.stdout or "").strip()[:200]
        raise VisionError(f"sips could not convert {path}: {detail}")
    os.replace(temporary, target)


def _remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def _prune(directory):
    saved = sorted((os.path.join(directory, name) for name in os.listdir(directory)
                    if name.endswith(".jpg") and not name.endswith(".part.jpg")),
                   key=os.path.getmtime)
    for old in saved[:-KEEP_FILES]:
        _remove(old)
