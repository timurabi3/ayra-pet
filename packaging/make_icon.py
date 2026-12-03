#!/usr/bin/env python3
"""Render Ayra Pet's dark phosphor squircle macOS app icon into packaging/AyraPet.icns."""
import os
import shutil
import subprocess
import sys

import AppKit

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SVG_PATH = os.path.join(ROOT, "assets", "cassette", "pet-idle.svg")
ICONSET_DIR = os.path.join(HERE, "AyraPet.iconset")
ICNS_PATH = os.path.join(HERE, "AyraPet.icns")


def render_tile(size):
    img = AppKit.NSImage.alloc().initWithSize_(AppKit.NSMakeSize(size, size))
    img.lockFocus()
    pad = size * 0.08
    rect = AppKit.NSMakeRect(pad, pad, size - 2 * pad, size - 2 * pad)
    r = size * 0.225
    tile = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, r, r)
    AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(0.086, 0.094, 0.078, 1.0).set()
    tile.fill()
    AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.69, 0.18, 0.42).set()
    tile.setLineWidth_(max(1.0, size * 0.018))
    tile.stroke()

    svg = AppKit.NSImage.alloc().initWithContentsOfFile_(SVG_PATH)
    if svg is not None:
        inset = size * 0.18
        svg.drawInRect_fromRect_operation_fraction_(
            AppKit.NSMakeRect(inset, inset, size - 2 * inset, size - 2 * inset),
            AppKit.NSZeroRect,
            AppKit.NSCompositingOperationSourceOver,
            1.0,
        )
    img.unlockFocus()

    tiff = img.TIFFRepresentation()
    rep = AppKit.NSBitmapImageRep.imageRepWithData_(tiff)
    return rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, None)


def main():
    AppKit.NSApplication.sharedApplication()
    if os.path.exists(ICONSET_DIR):
        shutil.rmtree(ICONSET_DIR)
    os.makedirs(ICONSET_DIR, exist_ok=True)
    specs = [
        ("icon_16x16.png", 16),
        ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32),
        ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128),
        ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256),
        ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512),
        ("icon_512x512@2x.png", 1024),
    ]
    for filename, px in specs:
        data = render_tile(px)
        with open(os.path.join(ICONSET_DIR, filename), "wb") as f:
            f.write(bytes(data))
    subprocess.run(["iconutil", "-c", "icns", ICONSET_DIR, "-o", ICNS_PATH], check=True)
    shutil.rmtree(ICONSET_DIR)
    print(f"wrote {ICNS_PATH}")


if __name__ == "__main__":
    main()
