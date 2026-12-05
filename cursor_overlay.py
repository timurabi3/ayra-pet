#!/usr/bin/env python3
"""Ayra's virtual cursors, drawn on screen (2026-12-04).

One small click-through panel per cursor: an arrow in the cursor's colour with
its name ("Ayra", "Helper 1" …), gliding to where the cursor acts and pulsing
on a click — a filled dot for left, a ring for right, a dashed ring for middle.
In background mode it is the only thing that moves: Timur's own pointer stays
where he left it, so several cursors can be seen working at once.

ui_control calls show()/hide() from agent threads; everything AppKit happens on
the main thread through AppHelper.callAfter. The panels ignore the mouse, never
activate, ride along on every Space, and are excluded from screenshots
(NSWindowSharingNone) so the model never sees its own cursors.
"""
import objc
from AppKit import (NSAnimationContext, NSBackingStoreBuffered, NSBezierPath, NSColor,
                    NSFont, NSFontAttributeName, NSForegroundColorAttributeName, NSMakeRect,
                    NSPanel, NSScreen, NSString, NSView)
from PyObjCTools import AppHelper

PANEL_W, PANEL_H = 164.0, 56.0
TIP_X, TIP_Y = 12.0, PANEL_H - 12.0         # the arrow's tip inside the panel (bottom-left origin);
                                            # the margin keeps a click ring (r 9) unclipped
GLIDE_SEC = 0.12
PULSE_SEC = 0.45
IDLE_HIDE_SEC = 8.0
LEVEL = 1000                                # NSScreenSaverWindowLevel: above ordinary windows
SHARING_NONE = 0                            # NSWindowSharingNone
STYLE = 0 | (1 << 7)                        # borderless | NSWindowStyleMaskNonactivatingPanel
BEHAVIOUR = (1 << 0) | (1 << 4) | (1 << 6) | (1 << 8)   # all Spaces, stationary, no cycle, fullscreen aux
ARROW = ((0, 0), (0, -18), (4.6, -13.8), (8.2, -21.2), (11.0, -20.0), (7.4, -12.8), (13.2, -12.8))


def color_from_hex(value, alpha=1.0):
    text = str(value or "#ffb02e").lstrip("#")
    try:
        red, green, blue = (int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        red, green, blue = 1.0, 0.69, 0.18
    return NSColor.colorWithSRGBRed_green_blue_alpha_(red, green, blue, alpha)


def panel_origin(x, y, primary_height):
    """Bottom-left origin (Cocoa) of a panel whose arrow tip sits on the global
    CoreGraphics point (x, y) — top-left origin, y growing downwards."""
    return x - TIP_X, (primary_height - y) - TIP_Y


class AyraVirtualCursorView(NSView):
    def initWithFrame_(self, frame):
        self = objc.super(AyraVirtualCursorView, self).initWithFrame_(frame)
        if self is None:
            return None
        self.label = "Ayra"
        self.tint = color_from_hex("#ffb02e")
        self.pulse = None
        self._hex = "#ffb02e"
        return self

    def isOpaque(self):
        return False

    def drawRect_(self, rect):
        NSColor.clearColor().set()
        NSBezierPath.fillRect_(self.bounds())
        if self.pulse:
            self._draw_pulse()
        path = NSBezierPath.bezierPath()
        first = True
        for dx, dy in ARROW:
            point = (TIP_X + dx, TIP_Y + dy)
            if first:
                path.moveToPoint_(point)
                first = False
            else:
                path.lineToPoint_(point)
        path.closePath()
        self.tint.set()
        path.fill()
        path.setLineWidth_(1.4)
        NSColor.whiteColor().set()
        path.stroke()
        self._draw_label()

    def _draw_pulse(self):
        center = (TIP_X, TIP_Y)
        if self.pulse == "left":
            dot = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(center[0] - 7, center[1] - 7,
                                                                    14, 14))
            color_from_hex(self._hex, 0.45).set()
            dot.fill()
        else:
            ring = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(center[0] - 9, center[1] - 9,
                                                                     18, 18))
            if self.pulse == "middle":
                ring.setLineDash_count_phase_([3.0, 2.0], 2, 0.0)
            ring.setLineWidth_(3.6)                 # a light halo: readable on dark and light
            NSColor.colorWithSRGBRed_green_blue_alpha_(1, 1, 1, 0.85).set()
            ring.stroke()
            ring.setLineWidth_(2.0)
            self.tint.set()
            ring.stroke()

    def _draw_label(self):
        font = NSFont.boldSystemFontOfSize_(11.0)
        text = NSString.stringWithString_(self.label)
        attributes = {NSFontAttributeName: font,
                      NSForegroundColorAttributeName: NSColor.colorWithSRGBRed_green_blue_alpha_(
                          0.07, 0.07, 0.07, 1.0)}
        size = text.sizeWithAttributes_(attributes)
        width = min(size.width + 12, PANEL_W - TIP_X - 16)
        pill = NSMakeRect(TIP_X + 12, TIP_Y - 36, width, size.height + 4)
        shape = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(pill, 7.0, 7.0)
        color_from_hex(self._hex, 0.92).set()
        shape.fill()
        text.drawAtPoint_withAttributes_((pill.origin.x + 6, pill.origin.y + 2), attributes)


class CursorOverlay:
    """One panel per cursor id; safe to call from any thread."""

    def __init__(self):
        self._panels = {}               # cursor id -> (panel, view)
        self._generation = {}

    # -- called from agent threads --

    def show(self, cursor_id, label, color, x, y, kind=None):
        AppHelper.callAfter(self._show_main, cursor_id, label, color, float(x), float(y), kind)

    def hide(self, cursor_id):
        AppHelper.callAfter(self._hide_main, cursor_id)

    # -- main thread --

    def _primary_height(self):
        screens = NSScreen.screens()
        return float(screens[0].frame().size.height) if screens else 0.0

    def _panel(self, cursor_id):
        known = self._panels.get(cursor_id)
        if known is not None:
            return known, False
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, PANEL_W, PANEL_H), STYLE, NSBackingStoreBuffered, False)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setHasShadow_(False)
        panel.setIgnoresMouseEvents_(True)
        panel.setLevel_(LEVEL)
        panel.setCollectionBehavior_(BEHAVIOUR)
        panel.setHidesOnDeactivate_(False)
        panel.setReleasedWhenClosed_(False)
        try:
            panel.setSharingType_(SHARING_NONE)
        except Exception:
            pass
        view = AyraVirtualCursorView.alloc().initWithFrame_(NSMakeRect(0, 0, PANEL_W, PANEL_H))
        panel.setContentView_(view)
        self._panels[cursor_id] = (panel, view)
        return (panel, view), True

    def _show_main(self, cursor_id, label, color, x, y, kind):
        (panel, view), fresh = self._panel(cursor_id)
        view.label = str(label or cursor_id)
        view._hex = color
        view.tint = color_from_hex(color)
        origin = panel_origin(x, y, self._primary_height())
        if fresh or not panel.isVisible():
            panel.setFrameOrigin_(origin)
            panel.orderFrontRegardless()
        else:
            NSAnimationContext.beginGrouping()
            NSAnimationContext.currentContext().setDuration_(GLIDE_SEC)
            panel.animator().setFrameOrigin_(origin)
            NSAnimationContext.endGrouping()
        if kind in ("left", "right", "middle"):
            view.pulse = kind
            AppHelper.callLater(PULSE_SEC, self._end_pulse, cursor_id)
        view.setNeedsDisplay_(True)
        generation = self._generation.get(cursor_id, 0) + 1
        self._generation[cursor_id] = generation
        AppHelper.callLater(IDLE_HIDE_SEC, self._idle_hide, cursor_id, generation)

    def _end_pulse(self, cursor_id):
        known = self._panels.get(cursor_id)
        if known is not None:
            known[1].pulse = None
            known[1].setNeedsDisplay_(True)

    def _idle_hide(self, cursor_id, generation):
        if self._generation.get(cursor_id) == generation:
            self._hide_main(cursor_id)

    def _hide_main(self, cursor_id):
        known = self._panels.get(cursor_id)
        if known is not None:
            known[0].orderOut_(None)

