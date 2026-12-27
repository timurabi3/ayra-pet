#!/usr/bin/env python3
"""Ayra Pet for macOS (AppKit / PyObjC).

Standalone transparent desktop companion with 9 vector skins, local macOS
voice mode, window-aware roaming, Liquid Glass chat cloud, multi-provider
streaming chat, and computer-use agent tools.
"""
import json
import math
import os
import random
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import objc
import Quartz
from AppKit import (
    NSAffineTransform, NSAlert, NSAlertFirstButtonReturn,
    NSAlertSecondButtonReturn, NSAlertThirdButtonReturn,
    NSAppearance, NSApplication, NSApplicationActivationPolicyAccessory,
    NSBackingStoreBuffered, NSBezierPath, NSColor, NSCompositingOperationSourceOver,
    NSEvent, NSEventMaskKeyDown, NSEventModifierFlagCommand,
    NSEventModifierFlagControl, NSEventModifierFlagOption, NSEventModifierFlagShift,
    NSEventTypeLeftMouseDown, NSEventTypeLeftMouseDragged, NSEventTypeLeftMouseUp,
    NSEventTypeScrollWheel, NSPointInRect,
    NSFont, NSFontWeightRegular, NSForegroundColorAttributeName,
    NSFontAttributeName, NSImage, NSLineBreakByTruncatingTail, NSMakeRect,
    NSMakeSize, NSMenu, NSMenuItem, NSModalResponseOK, NSMutableParagraphStyle, NSOpenPanel, NSPanel,
    NSParagraphStyleAttributeName, NSScreen, NSStatusBar, NSStatusWindowLevel,
    NSFloatingWindowLevel, NSNormalWindowLevel, NSScreenSaverWindowLevel,
    NSStringDrawingUsesLineFragmentOrigin, NSTextField, NSFocusRingTypeNone,
    NSMakePoint, NSNoBorder, NSScrollView,
    NSView, NSViewWidthSizable, NSViewHeightSizable, NSZeroRect,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary,
    NSWindowCollectionBehaviorIgnoresCycle,
    NSWindowCollectionBehaviorStationary,
    NSWindowStyleMaskBorderless, NSWindowStyleMaskNonactivatingPanel,
    NSWorkspace,
)
try:
    from AppKit import NSVariableStatusItemLength
except ImportError:
    NSVariableStatusItemLength = -1.0
from Foundation import (NSAttributedString, NSObject, NSRunLoop, NSRunLoopCommonModes,
                        NSTimer, NSProcessInfo, NSURL, NSUserNotification,
                        NSUserNotificationCenter, NSValue)
try:
    from Foundation import NSActivityUserInitiatedAllowingIdleSystemSleep
except ImportError:
    NSActivityUserInitiatedAllowingIdleSystemSleep = 0x00FF19F9

import model_ui
import agent_loop
import agent_runner
import attachments
import chat_bubble
import mac_reminders
import pet_reminders
import cloud_controls
import conversation_store
import glass
import permissions
import mcp_bridge
import providers
import settings_ui
from space_awareness import (
    AVOID_DEFAULTS as SPACE_AVOID_DEFAULTS, SpaceAwareness, intrusion as _intrusion)
import task_runner
import tasks
import tools
import thought_strip
from prompt_history import PromptHistory
import transcript as tx
import transcript_view
import desktop_actions
import mac_speech
import memory
import updater
import voice_controller
import voice_session
from settings_ui import plant
from skins import GLASS, PHOSPHOR
import skins

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def _default_config_path():
    if getattr(sys, "frozen", False):
        support_dir = os.path.expanduser("~/Library/Application Support/AyraPet")
        os.makedirs(support_dir, exist_ok=True)
        cfg_path = os.path.join(support_dir, "pet-behaviour.json")
        bundled = os.path.join(HERE, "pet-behaviour.json")
        if not os.path.exists(cfg_path) and os.path.exists(bundled):
            shutil.copyfile(bundled, cfg_path)
        return cfg_path
    return os.path.join(HERE, "pet-behaviour.json")


CONFIG_PATH = _default_config_path()
CONVERSATION_AUTOSAVE_SEC = 15.0
STATES = skins.STATES
_lifetime_activity = None

WINDOW_LEVELS = {"normal": NSNormalWindowLevel, "floating": NSFloatingWindowLevel,
                 "status": NSStatusWindowLevel, "screensaver": NSScreenSaverWindowLevel}
BEHAVIOUR = skins.BEHAVIOUR


def notify_user(title, text):
    """Show a macOS user notification without raising on headless environments."""
    try:
        notification = NSUserNotification.alloc().init()
        notification.setTitle_(title)
        notification.setInformativeText_(text)
        NSUserNotificationCenter.defaultUserNotificationCenter().deliverNotification_(notification)
    except Exception:
        pass


SNOOZE_SECONDS = 30 * 60


def snooze_remaining(now, until):
    return max(0.0, until - now)


class Config:
    """pet-behaviour.json, re-read whenever its mtime moves. Tuning the pet
    should never mean restarting it - this is the dev surface."""

    def __init__(self, path):
        self.path = path
        self._mtime = 0
        self.data = {}
        self.reload()

    def reload(self):
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            return False
        if mtime == self._mtime:
            return False
        try:
            with open(self.path) as handle:
                self.data = json.load(handle)
        except Exception as exc:                    # keep running on a typo
            print(f"[ayra-pet] config ignored ({exc})", flush=True)
            return False
        self._mtime = mtime
        return True

    def get(self, *keys, default=None):
        node = self.data
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    def pct(self, name):
        """An avoidance weight as 0..1; new sources have upgrade-safe defaults."""
        default = SPACE_AVOID_DEFAULTS.get(name, 0)
        return max(0.0, float(self.get("avoid", name, default=default) or 0)) / 100.0


class WindowSampler:
    """Other apps' window rectangles, in AppKit coordinates.

    Only bounds and owner names are read - never titles, never contents - so
    this needs no Screen Recording permission and nothing leaves the process.
    """

    def __init__(self):
        self.front = None
        self.others = []
        self.regions = []             # content-free occupied-space rectangles

    def sample(self, screen_h, own_pids=()):
        opts = (Quartz.kCGWindowListOptionOnScreenOnly
                | Quartz.kCGWindowListExcludeDesktopElements)
        try:
            infos = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
        except Exception:
            self.front, self.others = None, []
            return
        rects = []
        for info in infos:
            if info.get("kCGWindowLayer", 99) != 0:          # normal windows only
                continue
            if info.get("kCGWindowOwnerPID") in own_pids:    # never dodge ourselves
                continue
            bounds = info.get("kCGWindowBounds") or {}
            w, h = float(bounds.get("Width", 0)), float(bounds.get("Height", 0))
            if w < 40 or h < 40:
                continue
            x, cg_y = float(bounds.get("X", 0)), float(bounds.get("Y", 0))
            rects.append((x, screen_h - cg_y - h, w, h))     # CG top-left -> AppKit
        # CGWindowList returns front-to-back, so the first layer-0 window is the
        # one actually in front of you.
        self.front = rects[0] if rects else None
        self.others = rects[1:]


def _overlap_fraction(a, b):
    """How much of rect `a` is covered by rect `b` (0..1)."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ox = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    oy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    area = aw * ah
    return (ox * oy / area) if area > 0 else 0.0


class Roamer:
    """Position, target picking and the weighted-cost field.

    Nothing here is a hard constraint. Every source adds cost; the pet is free
    to sit anywhere, it simply prefers cheap places.
    """

    def __init__(self, cfg, sampler):
        self.cfg = cfg
        self.sampler = sampler
        self.x = self.y = 0.0
        self.target = (0.0, 0.0)
        self.pause = 1.5
        self.phase = 0.0
        self.facing = 1.0
        self.drag_origin = None            # (x, y, when) - "you shooed me from here"
        self._next_evade_at = 0.0

    @property
    def pet_size(self):
        return float(self.cfg.get("pet", "size_pt", default=96))

    def bubble_box(self):
        b = self.cfg.data.get("bubble", {})
        return (float(b.get("width_pt", 300)), float(b.get("max_height_pt", 130)),
                float(b.get("gap_pt", 10)))

    def note_drag_origin(self, x, y):
        self.drag_origin = (x, y, time.time())

    def mouse_location(self):
        try:
            loc = NSEvent.mouseLocation()
            return (float(loc.x), float(loc.y))
        except Exception:
            return None

    def cost(self, x, y, screen, visible):
        """Total avoidance cost of putting the pet at (x, y). Higher = worse."""
        size = self.pet_size
        rect = (x, y, size, size)
        total = 0.0

        w = self.cfg.pct("front_window")
        if w and self.sampler.front:
            total += w * _overlap_fraction(rect, self.sampler.front)

        # The reading / text content / chat bubbles region of the front window:
        # In chat & reading apps, content is centered horizontally with margins,
        # and has padding from header/composer.
        w = self.cfg.pct("reading_area")
        if w and self.sampler.front:
            fx, fy, fw, fh = self.sampler.front
            if fw > 80 and fh > 60:
                rw = fw * 0.70
                rx = fx + (fw - rw) / 2.0
                rh = max(40.0, fh - 60.0)
                ry = fy + 30.0
                reading_rect = (rx, ry, rw, rh)
                total += w * _overlap_fraction(rect, reading_rect)

        # Avoid where the user is actively pointing, clicking, or reading (mouse cursor).
        w = self.cfg.pct("cursor")
        if w:
            m = self.mouse_location()
            if m:
                mx, my = m
                dist = math.hypot(x + size / 2.0 - mx, y + size / 2.0 - my)
                radius = 240.0
                if dist < radius:
                    total += w * ((1.0 - dist / radius) ** 1.5)

        w = self.cfg.pct("other_windows")
        if w and self.sampler.others:
            # Mean, not sum: ten stacked background windows should not out-shout
            # the one window in front of you.
            total += w * (sum(_overlap_fraction(rect, r) for r in self.sampler.others)
                          / len(self.sampler.others))

        # The bubble sits above the pet. Penalise spots where it would be clipped
        # off the top of the screen cleanly.
        bw, bh, gap = self.bubble_box()
        bubble_rect = (x + size / 2.0 - bw / 2.0, y + size + gap, bw, bh)
        w = self.cfg.pct("bubble_clipped")
        if w:
            top = y + size + gap + bh
            limit = visible[1] + visible[3]
            if top > limit and bh > 0:
                total += w * min(1.0, (top - limit) / bh)

        # Avoid pet positioning that causes its caption bubble to obscure
        # the front window / active text.
        w_front = self.cfg.pct("front_window")
        if w_front and self.sampler.front:
            total += 0.4 * w_front * _overlap_fraction(bubble_rect, self.sampler.front)

        w = self.cfg.pct("menubar_notch")
        if w:
            menubar = (screen[0], visible[1] + visible[3],
                       screen[2], max(0.0, screen[3] - visible[3] - visible[1]))
            if menubar[3] > 0:
                total += w * _overlap_fraction(rect, menubar)
        w = self.cfg.pct("dock")
        if w and visible[1] > 0:
            total += w * _overlap_fraction(rect, (screen[0], screen[1], screen[2], visible[1]))

        # Actual AX text/input/control rectangles plus optional model additions.
        # Normalize by the smaller rectangle so hiding one whole text line is
        # expensive even when the active window itself is very large.
        total += self.occupied_cost(x, y)

        w = self.cfg.pct("drag_origin")
        if w and self.drag_origin:
            ox, oy, when = self.drag_origin
            decay_s = float(self.cfg.get("drag", "origin_decay_seconds", default=600))
            age = time.time() - when
            if age >= decay_s:
                self.drag_origin = None
            else:
                radius = (float(self.cfg.get("drag", "origin_radius_pct", default=15)) / 100.0) \
                         * math.hypot(screen[2], screen[3])
                dist = math.hypot(x + size / 2 - ox, y + size / 2 - oy)
                if radius > 0 and dist < radius:
                    total += w * (1.0 - dist / radius) * (1.0 - age / decay_s)
        return total

    def occupied_cost(self, x, y):
        """Content intrusion for the pet and its projected caption bubble."""
        size = self.pet_size
        rect = (x, y, size, size)
        bw, bh, gap = self.bubble_box()
        bubble_rect = (x + size / 2.0 - bw / 2.0, y + size + gap, bw, bh)
        total = 0.0
        # Normalize by the smaller rectangle: hiding one whole text line must
        # not look cheap merely because the active window itself is huge.
        for region in getattr(self.sampler, "regions", ()):
            weight = self._region_weight(region)
            if weight:
                total += weight * region.strength * (
                    _intrusion(rect, region.rect)
                    + 0.65 * _intrusion(bubble_rect, region.rect))
        return total

    def _region_weight(self, region):
        if region.source == "ai":
            return self.cfg.pct("ai_regions")
        key = {"text": "visible_text", "focused": "focused_control",
               "occupied": "occupied_space"}.get(region.kind, "controls")
        return self.cfg.pct(key)

    def path_cost(self, x, y):
        """Penalise crossing occupied content while travelling to a safe target."""
        weight = self.cfg.pct("path_crossing")
        regions = getattr(self.sampler, "regions", ())
        if not weight or not regions:
            return 0.0
        size = self.pet_size
        start_x, start_y = self.x + size / 2, self.y + size / 2
        end_x, end_y = x + size / 2, y + size / 2
        if math.hypot(end_x - start_x, end_y - start_y) < 1:
            return 0.0
        samples = []
        for index in range(1, 8):             # exclude an already-occupied start
            fraction = index / 7.0
            cx = start_x + (end_x - start_x) * fraction
            cy = start_y + (end_y - start_y) * fraction
            moving_rect = (cx - size / 2, cy - size / 2, size, size)
            samples.append(sum(
                self._region_weight(region) * region.strength
                * _intrusion(moving_rect, region.rect) for region in regions))
        return weight * sum(samples) / len(samples)

    def pick_target(self, screen, visible):
        """Sample candidates, score them, pick randomly among the cheapest.

        Stochastic on purpose: always taking the global minimum would park the
        pet in one mathematically perfect spot and it would stop feeling alive.
        Deterministic edge/corner candidates ensure a usable refuge is considered
        even when a large active window makes random interior samples expensive.
        """
        size = self.pet_size
        n = int(self.cfg.get("motion", "candidates", default=64))
        keep = max(1, int(self.cfg.get("motion", "pick_from_best", default=4)))
        max_x = max(1.0, screen[0] + screen[2] - size)
        max_y = max(1.0, screen[1] + screen[3] - size)
        candidates = []
        for _ in range(max(1, n)):
            candidates.append((random.uniform(screen[0], max_x),
                               random.uniform(screen[1], max_y)))
        vx, vy, vw, vh = visible
        if vw >= size + 24 and vh >= size + 24:
            left, right = vx + 12, vx + vw - size - 12
            bottom, top = vy + 12, vy + vh - size - 12
            middle_x, middle_y = vx + (vw - size) / 2, vy + (vh - size) / 2
            candidates.extend([
                (left, bottom), (left, top), (right, bottom), (right, top),
                (left, middle_y), (right, middle_y),
                (middle_x, bottom), (middle_x, top),
            ])
        # A clear destination is never traded against a shorter route or weaker
        # legacy window preference. If everything is occupied, all candidates
        # remain available and the ordinary cost field picks the least bad one.
        clear = [(cx, cy) for cx, cy in candidates
                 if self.occupied_cost(cx, cy) < 0.05]
        if clear:
            candidates = clear
        path_weight = self.cfg.pct("path_crossing")
        scored = [(self.cost(cx, cy, screen, visible)
                   + (self.path_cost(cx, cy) if path_weight else 0.0), cx, cy)
                  for cx, cy in candidates]
        scored.sort(key=lambda item: item[0])
        _, tx, ty = random.choice(scored[:keep])
        self.target = (tx, ty)
        self.pause = random.uniform(
            float(self.cfg.get("motion", "pause_min_s", default=2.0)),
            float(self.cfg.get("motion", "pause_max_s", default=5.0)))

    def step(self, dt, state, screen, visible):
        if not self.cfg.get("motion", "roam_enabled", default=True):
            return                          # "Stay put": stationary without wasting CPU
        roam = BEHAVIOUR[state]["roam"] or self.cfg.get("motion", "roam_always", default=False)
        if not roam:
            return

        # Proactively evade occupied space at up to 4 Hz rather than every 16 ms
        # frame, saving cursor/overlap math while idle on older CPUs.
        now = time.time()
        drag_cooldown = (self.drag_origin is not None and
                         (now - self.drag_origin[2]) < float(self.cfg.get("drag", "resume_seconds", default=15)))
        if not drag_cooldown and now >= getattr(self, "_next_evade_at", 0.0):
            self._next_evade_at = now + 0.25
            current_cost = self.cost(self.x, self.y, screen, visible)
            if current_cost >= 0.50:
                self.pause = 0.0
                target_cost = self.cost(self.target[0], self.target[1], screen, visible)
                if target_cost >= 0.50 or math.hypot(self.target[0] - self.x, self.target[1] - self.y) < 20:
                    self.pick_target(screen, visible)
                self.pause = 0.0       # evacuation is not a new rest stop

        if self.pause > 0:
            self.pause -= dt
            return
        self.phase += dt * 2.0
        tx, ty = self.target
        dx, dy = tx - self.x, ty - self.y
        distance = math.hypot(dx, dy)
        if distance < 4:
            self.pick_target(screen, visible)
            return
        speed = float(self.cfg.get("motion", "speed_pt_s", default=25))
        step = min(speed * dt, distance)
        self.x += dx / distance * step
        self.y += dy / distance * step
        if abs(dx) > 2:
            self.facing = 1.0 if dx > 0 else -1.0


class PetView(NSView):
    def drawRect_(self, rect):
        ctrl = getattr(self, "controller", None)
        if ctrl is None:
            return
        image = ctrl.images.get(ctrl.state)
        if image is None:
            return
        bounds = self.bounds()
        if ctrl.roamer.facing < 0:                            # mirror to face travel
            transform = NSAffineTransform.transform()
            transform.translateXBy_yBy_(bounds.size.width, 0)
            transform.scaleXBy_yBy_(-1, 1)
            transform.concat()
        image.drawInRect_fromRect_operation_fraction_(
            bounds, NSZeroRect, NSCompositingOperationSourceOver, 1.0)
        fx_state = getattr(ctrl, "_tardis_pet_fx", None)
        if fx_state is not None and chat_bubble.is_tardis_skin(ctrl._skin) and not ctrl._reduce_motion():
            intensity = chat_bubble.tardis_portal_intensity(
                time.time() - fx_state["started_at"],
                fx_state["duration"],
                opening=fx_state["opening"],
            )
            if intensity <= 0.0:
                ctrl._tardis_pet_fx = None
            else:
                w = bounds.size.width
                h = bounds.size.height
                s = w / 200.0
                # Doorway light seam (SVG y=65..165 -> AppKit bottom-up y=0.175..0.675)
                seam_y = 35.0 * s
                seam_h = 100.0 * s
                NSColor.colorWithSRGBRed_green_blue_alpha_(0.25, 0.88, 0.94, 0.52 * intensity).set()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect(w * 0.5 - 3.0 * s, seam_y, 6.0 * s, seam_h),
                    3.0 * s, 3.0 * s).fill()
                NSColor.colorWithSRGBRed_green_blue_alpha_(0.96, 0.99, 1.0, 0.88 * intensity).set()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect(w * 0.5 - 1.1 * s, seam_y + 2.0 * s, 2.2 * s, seam_h - 4.0 * s),
                    1.1 * s, 1.1 * s).fill()
                # Roof lantern beacon pulse (SVG cy=23.5 -> AppKit y=176.5)
                r_halo = 15.0 * s
                NSColor.colorWithSRGBRed_green_blue_alpha_(0.25, 0.88, 0.94, 0.42 * intensity).set()
                NSBezierPath.bezierPathWithOvalInRect_(
                    NSMakeRect(w * 0.5 - r_halo, 176.5 * s - r_halo, r_halo * 2.0, r_halo * 2.0)).fill()

    def mouseDown_(self, event):
        self.controller.drag_begin(event)

    def mouseDragged_(self, event):
        self.controller.drag_move(event)

    def mouseUp_(self, event):
        self.controller.drag_end(event)

    def rightMouseDown_(self, event):
        self.controller.show_menu(event, self)


class BubbleView(NSView):
    def isFlipped(self):
        return True

    @objc.python_method
    def _attributed(self, text, size, rgb, alpha):
        style = NSMutableParagraphStyle.alloc().init()
        style.setLineBreakMode_(NSLineBreakByTruncatingTail)
        font = NSFont.monospacedSystemFontOfSize_weight_(size, NSFontWeightRegular)
        colour = NSColor.colorWithSRGBRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], alpha)
        return NSAttributedString.alloc().initWithString_attributes_(
            text, {NSFontAttributeName: font,
                   NSForegroundColorAttributeName: colour,
                   NSParagraphStyleAttributeName: style})

    @objc.python_method
    def _measure(self, attributed, width, size):
        box = attributed.boundingRectWithSize_options_(
            NSMakeSize(width, 1e6), NSStringDrawingUsesLineFragmentOrigin)
        return min(box.size.height, size * 2.6)               # at most two lines

    @objc.python_method
    def _params(self):
        b = self.controller.cfg.data.get("bubble", {})
        return {
            "pad": float(b.get("pad_pt", 10)),
            "row_gap": float(b.get("row_gap_pt", 6)),
            "label_w": float(b.get("label_w_pt", 38)),
            "nub": glass.NUB,
            "font_pt": float(b.get("font_pt", 11)),
            "label_pt": float(b.get("label_font_pt", 8)),
            "max_h": float(b.get("max_height_pt", 130)),
            "width": float(b.get("width_pt", 300)),
        }

    @objc.python_method
    def _rows(self):
        rows = []
        if self.controller.heard:
            rows.append(("YOU", self.controller.heard, 0.60))
        if self.controller.reply:
            rows.append(("AYRA", self.controller.reply, 1.0))
        if not rows and time.time() < getattr(self.controller, "_bubble_confirm_until", 0.0):
            rows.append(("", "Captions on — they appear when Ayra talks", 0.55))
        return rows

    @objc.python_method
    def desired_size(self):
        """Full view (== window) size the caption needs for its current 1-2 rows,
        nub included. The controller sizes bubble_window to this so the vibrancy
        always fills the panel instead of a fixed 300x130 box with dead space."""
        p = self._params()
        rows = self._rows()
        if not rows:
            return (p["width"], 2 * p["pad"] + p["nub"])
        text_w = p["width"] - 2 * p["pad"] - p["label_w"]
        heights = [self._measure(self._attributed(t, p["font_pt"], PHOSPHOR["idle"], a),
                                 text_w, p["font_pt"]) for _, t, a in rows]
        inner = sum(heights) + p["row_gap"] * (len(rows) - 1)
        panel_h = min(inner + 2 * p["pad"], p["max_h"] - p["nub"])
        return (p["width"], panel_h + p["nub"])

    def drawRect_(self, rect):
        ctrl = getattr(self, "controller", None)
        if ctrl is None or not ctrl.bubble_visible():
            return
        p = self._params()
        pad, row_gap, label_w = p["pad"], p["row_gap"], p["label_w"]
        font_pt, label_pt = p["font_pt"], p["label_pt"]
        width = self.bounds().size.width
        height = self.bounds().size.height
        phos = PHOSPHOR.get(ctrl.state, PHOSPHOR["idle"])
        radius = getattr(ctrl, "bubble_radius", glass.RADII["transcript"])
        text_w = width - 2 * pad - label_w

        rows = self._rows()
        bodies = [self._attributed(t, font_pt, phos, a) for _, t, a in rows]
        heights = [self._measure(body, text_w, font_pt) for body in bodies]

        # The panel is the whole view minus the nub margin (the window is sized
        # to fit). The NSVisualEffectView behind this view is the glass; the
        # frame itself is neutral. State stays legible from the pet's own face
        # right below, plus the phosphor YOU/AYRA text below.
        body = glass.body_rect(width, height, "above")
        bx, by, bw, bh = body
        target = getattr(ctrl, "_bubble_nub_target", (0.0, 0.0))
        glass.paint_frame(width, height, "above", radius, target=target)   # neutral glass only, no colour

        y = by + pad
        for (label, _, _), body_att, text_h in zip(rows, bodies, heights):
            chip = self._attributed(label, label_pt, phos, 0.7)
            chip.drawWithRect_options_(NSMakeRect(bx + pad, y + 1, label_w, label_pt * 2),
                                       NSStringDrawingUsesLineFragmentOrigin)
            body_att.drawWithRect_options_(NSMakeRect(bx + pad + label_w, y, text_w, text_h),
                                           NSStringDrawingUsesLineFragmentOrigin)
            y += text_h + row_gap

    # The bubble is a drag handle for the pet, not just a caption: grabbing it
    # moves the pet underneath so the pair travels together. Without this the
    # bubble is unreachable — place() clamps it to the screen edge and the only
    # way to unstick it is to find and drag the pet itself.
    def mouseDown_(self, event):
        self.controller.bubble_drag_begin(event)

    def mouseDragged_(self, event):
        self.controller.bubble_drag_move(event)

    def mouseUp_(self, event):
        self.controller.bubble_drag_end(event)

    def rightMouseDown_(self, event):
        self.controller.show_menu(event, self)


class KeyablePanel(NSPanel):
    """A borderless panel that is still allowed to take keyboard focus.

    AppKit refuses key status to any BORDERLESS window — `canBecomeKeyWindow` is
    False no matter what style flags or `becomesKeyOnlyIfNeeded` say. That is why
    clicking the chat cloud did nothing and typing went to whatever app was in
    front: the NSTextField could never become first responder. Overriding it here
    is the standard fix (it is what Spotlight-style panels do). Still a
    NONACTIVATING panel, so taking key does NOT activate the app or steal focus
    from the user's real work — only the chat cloud uses this class; the pet and
    the transcript caption stay plain, unfocusable panels.
    """

    def canBecomeKeyWindow(self):
        return True

    def canBecomeMainWindow(self):
        return False

    def sendEvent_(self, event):
        """Route a resize press (the grip, any free edge) and Cmd-drag before
        the content views.

        It has to be caught at the window: the cloud is covered by the
        transcript NSTextView and the input NSTextField, which take the click
        first and start a text selection. Selectable text is deliberate (see
        transcript_view), so the modifier is what keeps the two apart. The
        resize zones leave every control its click (cloud_controls.resize_zones).
        """
        ctrl = getattr(self, "dragController", None)
        if ctrl is not None:
            kind = event.type()
            if kind == NSEventTypeScrollWheel:
                point = ctrl.chat_view.convertPoint_fromView_(
                    event.locationInWindow(), None)
                if NSPointInRect(point, ctrl.chat_scroll.frame()):
                    ctrl._note_transcript_scroll()
            if kind == NSEventTypeLeftMouseDown:
                handle = ctrl.chat_view.resize_handle_for_event(event)
                if handle is not None:
                    if (event.clickCount() >= 2
                            and handle == cloud_controls.grip_corner(ctrl.chat_side)):
                        ctrl.cloud_resize_reset()
                    else:
                        ctrl.cloud_resize_begin(event, handle)
                    return
                if event.modifierFlags() & NSEventModifierFlagCommand:
                    ctrl.cloud_drag_begin(event)
                    return
            elif ctrl._cloud_resizing:
                if kind == NSEventTypeLeftMouseDragged:
                    ctrl.cloud_resize_move(event)
                    return
                if kind == NSEventTypeLeftMouseUp:
                    ctrl.cloud_resize_end(event)
                    return
            elif ctrl.cloud_dragging():
                # Cmd may be let go mid-gesture; the drag owns the mouse until
                # the button comes back up.
                if kind == NSEventTypeLeftMouseDragged:
                    ctrl.cloud_drag_move(event)
                    return
                if kind == NSEventTypeLeftMouseUp:
                    ctrl.cloud_drag_end(event)
                    return
        objc.super(KeyablePanel, self).sendEvent_(event)


def _panel(rect, click_through, keyable=False):
    """A borderless, transparent, non-activating panel above normal windows across Spaces."""
    cls = KeyablePanel if keyable else NSPanel
    panel = cls.alloc().initWithContentRect_styleMask_backing_defer_(
        rect, NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
        NSBackingStoreBuffered, False)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    # Pin panels to Dark Aqua so vibrancy and phosphor colors stay legible on any window.
    dark = NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua")
    if dark is not None:
        panel.setAppearance_(dark)
    panel.setHasShadow_(False)
    panel.setLevel_(NSStatusWindowLevel)
    panel.setFloatingPanel_(True)
    # A keyable panel must take key on the click that lands in its text field;
    # "only if needed" defeats that on a borderless window.
    panel.setBecomesKeyOnlyIfNeeded_(not keyable)
    panel.setCollectionBehavior_(
        NSWindowCollectionBehaviorCanJoinAllSpaces
        | NSWindowCollectionBehaviorStationary
        | NSWindowCollectionBehaviorFullScreenAuxiliary
        | NSWindowCollectionBehaviorIgnoresCycle)
    panel.setIgnoresMouseEvents_(click_through)
    return panel


class PetController(NSObject):
    def initWithConfig_(self, cfg):
        self = objc.super(PetController, self).init()
        if self is None:
            return None
        self.cfg = cfg
        self.sampler = WindowSampler()
        self.space = SpaceAwareness(
            cfg, log=lambda message: print(f"[ayra-pet] {message}", flush=True))
        self.roamer = Roamer(cfg, self.sampler)
        self.state = "idle"
        self._base_state = "idle"
        self.snoozed_until = 0.0
        self.pet_hidden = False
        self._status_item = None
        self.heard = ""
        self.reply = ""
        self._bubble_confirm_until = 0.0
        self.images = {}
        self._grab = (0.0, 0.0)
        self._mouse_down_at = (0.0, 0.0)
        self._dragging = False
        self._cloud_dragging = False
        self._cloud_resizing = False
        self._resize_handle = None
        self._cloud_grab = (0.0, 0.0)
        self._cloud_down_at = (0.0, 0.0)
        self._size = 0.0
        self._skin = ""
        self._bubble_size = (0.0, 0.0)
        self.settings = None
        self.model_window = None
        self._available_update = None
        self._update_check_inflight = False
        self._update_install_inflight = False
        self._startup_update_checked = False
        self._notified_update_version = None
        self._auto_update_lock = threading.Lock()
        self._auto_update_result = None
        self._next_update_poll_at = time.time() + 12.0
        self._last = time.time()
        self._tick_marks = []
        self._last_pet_origin = None
        self._last_bubble_origin = None
        self._last_drawn_pet = None

        size = self.roamer.pet_size
        self.pet_window = _panel(NSMakeRect(0, 0, size, size), False)
        self.pet_view = PetView.alloc().initWithFrame_(NSMakeRect(0, 0, size, size))
        self.pet_view.controller = self
        self.pet_window.setContentView_(self.pet_view)

        self.bubble_radius = float(cfg.get("bubble", "radius_pt", default=glass.RADII["transcript"]))
        bw, bh, _ = self.roamer.bubble_box()
        self._bubble_h = bh
        self.bubble_window = _panel(NSMakeRect(0, 0, bw, bh), False)
        self.bubble_window.setHasShadow_(True)
        self.bubble_fx = glass.make_effect_view(bw, bh, shaped=True)
        self.bubble_view = BubbleView.alloc().initWithFrame_(NSMakeRect(0, 0, bw, bh))
        self.bubble_view.controller = self
        self.bubble_view.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        self.bubble_fx.addSubview_(self.bubble_view)
        self.bubble_window.setContentView_(self.bubble_fx)
        glass.apply_shape(self.bubble_fx, bw, bh, "above", self.bubble_radius)

        self.chat_state = chat_bubble.ChatState(
            hold_seconds=float(cfg.get("chat", "state_hold_seconds", default=5)))
        self.chat_open = False
        self.chat_side = "above"
        self._chat_nub_target = (0.0, 0.0)
        self._bubble_nub_target = (0.0, 0.0)
        self._toolbar_tween = None
        self._toolbar_h_current = 0.0
        self._log_recorder = tx.jsonl_recorder()
        self.transcript = tx.Transcript(recorder=self._log_recorder)
        self.expanded_rows = set()
        self._exchange_focus = False
        self.chat_settled = False
        self.chat_hovering = False
        self.chat_shows_settled = False
        self._chat_tween = None
        self._growth = None
        self._scroll_last_set = 0.0
        self._scroll_manual = False        # only real scroll gestures suspend tail-follow
        self._chat_follow_tail = False     # a freshly opened idle cloud starts at the newest row
        self._scroll_spring = None
        self._live_scroll_until = 0.0
        self._chat_pos_spring = None
        self._scroll_mask = None
        self._scroll_mask_sig = None
        self._chat_tween_mode = None
        self._chat_close_at = None
        self._tardis_portal_layer = None
        self._tardis_pet_fx = None
        self._conversation_turn_open = False
        self._conversation_saved_at = 0.0
        self.prompt_history = PromptHistory()
        self._setting_prompt_history = False
        self._restore_conversation()
        self.agent_mode = permissions.normalise_mode(
            cfg.get("agent", "mode", default=permissions.DEFAULT_MODE))
        self._answer_pending = False
        self._size_by_hand = False
        self._agent_thread = None
        self._chat_workspace = None
        self._chat_picker = None
        self._agent_cancel = threading.Event()
        self._stopping = False
        self._turn_source = "typed"
        self._turn_typed = True
        self._approval_gates = {}
        self._approval_result = {}
        self._reminders = pet_reminders.Reminders()
        self._reminder_notes = []
        self._task_notes = []
        self._task_notes_lock = threading.Lock()
        self.task_runner = task_runner.TaskRunner(
            cfg_data=lambda: self.cfg.data, deliver=self._queue_task_note,
            busy=self._agent_busy).start()
        try:
            scheduled = len(tasks.load())
        except tasks.TaskError as exc:
            scheduled = f"unreadable ({exc})"
        print(f"[ayra-pet] tasks: {scheduled} scheduled", flush=True)
        # Ayra's virtual cursors are drawn by this process: one click-through
        # arrow per cursor, created on first use.
        try:
            import cursor_overlay
            import ui_control
            ui_control.set_overlay(cursor_overlay.CursorOverlay())
        except Exception as exc:
            print(f"[ayra-pet] cursor overlay unavailable: {exc}", flush=True)
        self._transcript_dirty = False
        self.chat_radius = float(cfg.get("chat", "radius_pt", default=glass.RADII["chat"]))
        self.chat_max_h = float(cfg.get("chat", "max_height_pt", default=300))

        cw, ch, _ = self.chat_geometry()                     # ch is the *minimum* now
        self.chat_window = _panel(NSMakeRect(0, 0, cw, ch), False, keyable=True)
        self.chat_window.dragController = self      # Cmd-drag, see KeyablePanel
        self.chat_window.setHasShadow_(True)
        self.chat_fx = glass.make_effect_view(cw, ch)
        self.chat_view = chat_bubble.ChatBubbleView.alloc().initWithFrame_(
            NSMakeRect(0, 0, cw, ch))
        self.chat_view.setWantsLayer_(True)
        self.chat_view.controller = self
        self.chat_view.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        self.chat_fx.addSubview_(self.chat_view)
        self.chat_window.setContentView_(self.chat_fx)
        glass.apply_shape(self.chat_fx, cw, ch, self.chat_side, self.chat_radius)

        # The transcript is a real NSScrollView, which is what "clean auto
        # scrolling window" actually needs: trackpad, elastic bounce and the
        # scrollbar come from AppKit. The old hand-drawn rows silently dropped
        # everything that did not fit and clipped each row at 84 pt.
        self.chat_scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 0, cw, ch))
        self.chat_scroll.setWantsLayer_(True)
        self.chat_scroll.setDrawsBackground_(False)      # the vibrancy is the background
        self.chat_scroll.setBorderType_(NSNoBorder)
        self.chat_scroll.setHasVerticalScroller_(True)
        self.chat_scroll.setAutohidesScrollers_(True)
        if self.chat_scroll.layer() is not None:
            self._scroll_mask = Quartz.CAGradientLayer.layer()
            self.chat_scroll.layer().setMask_(self._scroll_mask)
        self.chat_doc = transcript_view.TranscriptView.alloc().initWithFrame_(
            NSMakeRect(0, 0, cw, 1))
        self.chat_doc.controller = self
        self.chat_scroll.setDocumentView_(self.chat_doc)
        self.chat_view.addSubview_(self.chat_scroll)
        self._waiting_dots = transcript_view.WaitingDots(self.chat_view)
        # Ayra's live thinking, docked under the transcript while a turn works
        # (2026-10-19). _layout_chat_field shares the body between the two; the
        # glide itself runs on Core Animation, not on this controller's tick.
        self.thought_strip = thought_strip.ThoughtStrip.alloc().initWithFrame_(
            NSMakeRect(0, 0, cw, 0))
        self.chat_view.addSubview_(self.thought_strip)
        self._docked_row = None            # the streaming row the strip prints
        # Unbezeled and transparent on purpose: a stock system text field (light
        # bezel, blue focus ring) sat on the panel like a dropped-in native
        # control. This one paints nothing of its own — the vibrancy behind it is
        # its background. _layout_chat_field() keeps it inside the body on resize.
        self.chat_field = NSTextField.alloc().initWithFrame_(NSMakeRect(10, 10, cw - 20, 24))
        self.chat_field.setBezeled_(False)
        self.chat_field.setDrawsBackground_(False)
        self.chat_field.setFocusRingType_(NSFocusRingTypeNone)
        self.chat_field.setFont_(NSFont.monospacedSystemFontOfSize_weight_(11, 0))
        # A wrapped prompt grows the field row by row (see _field_height) instead
        # of scrolling out of sight inside a one-row field. Past MAX_INPUT_ROWS
        # the field keeps its height and its own scroller takes over.
        self.chat_field.setUsesSingleLineMode_(False)
        self.chat_field.cell().setWraps_(True)
        text_colour = NSColor.colorWithSRGBRed_green_blue_alpha_(*transcript_view.PROMPT_BLUE, 1.0)
        self.chat_field.setTextColor_(text_colour)
        self._chat_placeholder_text = chat_bubble.CHAT_PLACEHOLDER
        self._set_chat_placeholder(chat_bubble.CHAT_PLACEHOLDER)
        self.chat_field.setToolTip_("↑ previous prompt · ↓ newer prompt or draft")
        self.chat_field.setTarget_(self)
        self.chat_field.setAction_(b"sendChat:")
        self.chat_field.setDelegate_(self)
        # The big cloud's symbol row — thinking power, model, Agent/Normal
        # (2026-11-18). Hidden until the cloud is at least 420 x 360 pt.
        self.cloud_controls = cloud_controls.CloudControls.alloc().initWithFrame_(
            NSMakeRect(0, 0, cw, cloud_controls.TOOLBAR_H))
        self.cloud_controls.bind(self)
        self.cloud_controls.setHidden_(True)
        self.chat_view.addSubview_(self.cloud_controls)
        self.chat_view.addSubview_(self.chat_field)
        self._layout_chat_field()
        # Pasted/dropped files wait here as chips until the message is sent.
        # pending_thumbs holds one NSImage per image path so the strip does not
        # reload the file on every paint.
        self.pending_attachments = []
        self.pending_thumbs = {}
        self._chat_field_editor = None
        # A drop anywhere on the glass becomes an attachment: only this view
        # registers for file drags, so AppKit walks up from the deepest hit
        # subview (scroll view, field) and lands here.
        self.chat_view.registerForDraggedTypes_(chat_bubble.FILE_DRAG_TYPES)
        # The window delegate supplies the paste-aware field editor.
        self.chat_window.setDelegate_(self)

        # Voice mode: microphone and speaker stack with local app commands. Built
        # switched off — voice.enabled is the switch, the mic control appears
        # with it, and nothing opens the microphone on launch. Workers hand
        # results back through _voice_calls, which tick_ drains on the main
        # thread. See voice_controller.py for the contract.
        self._voice_calls = []
        self._voice_calls_dirty = False
        self._voice_speech = None
        self._voice_speech_dirty = False
        self._voice_live_text = ""       # what voice_partial last put in the field
        self.voice = self._build_voice()
        if self.voice_settings().get("enabled"):
            # Read the installed apps' names now, off the main thread, so the
            # first spoken "open …" never waits for the catalog.
            self.voice.prewarm()

        self.load_images()
        self.apply_look()
        screen, visible = self.geometry()
        self.roamer.x = screen[0] + screen[2] / 2
        self.roamer.y = screen[1] + screen[3] / 2
        self.roamer.target = (self.roamer.x, self.roamer.y)
        self.pet_window.orderFrontRegardless()
        self.bubble_window.orderFrontRegardless()

        self._tick_timer = None
        self._tick_frame_ms = None
        self._schedule_tick_timer()
        slow_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1.0 / max(0.2, float(cfg.get("window_sample_hz", default=2))),
            self, b"slow:", None, True)
        NSRunLoop.currentRunLoop().addTimer_forMode_(slow_timer, NSRunLoopCommonModes)
        # Esc has to reach handle_escape() whatever holds focus inside the
        # cloud. The field delegate only hears it while the text field is first
        # responder — after a click on the transcript it is not, and Esc did
        # nothing at all (live, 2026-09-13). A local monitor sees every key
        # event this app receives before the responder chain does, and needs no
        # permission: it never sees keys meant for other apps.
        self._esc_monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            NSEventMaskKeyDown, self._on_key_down)
        return self

    @objc.python_method
    def _build_voice(self):
        """Assemble the voice stack. Never starts audio — the mic control does.

        A missing framework or an unavailable executor is not fatal: the
        controller is built with the parts it got, reports the gap when it is
        actually asked to act, and otherwise the pet behaves as before.
        """
        voice_cfg = self.voice_settings()
        locale = mac_speech.normalise_locale(
            voice_cfg.get("locale") or mac_speech.DEFAULT_LOCALE)
        speech_out = speech_in = None
        try:
            speech_out = mac_speech.MacSpeechOutput(locale=locale)
            speech_in = mac_speech.MacSpeechInput(locale=locale, output=speech_out)
        except Exception as exc:
            print(f"[ayra-pet] voice: speech adapters unavailable: {exc}", flush=True)
        desktop = None
        try:
            desktop = desktop_actions.DesktopActions.production()
        except Exception as exc:
            print(f"[ayra-pet] voice: desktop actions unavailable: {exc}", flush=True)
        return voice_controller.VoiceController(
            self, session=voice_session.VoiceSession(),
            speech_in=speech_in, speech_out=speech_out,
            desktop=desktop)

    # ---------- helpers ----------
    @objc.python_method
    def geometry(self):
        screen = NSScreen.mainScreen()
        f, vf = screen.frame(), screen.visibleFrame()
        return ((f.origin.x, f.origin.y, f.size.width, f.size.height),
                (vf.origin.x, vf.origin.y, vf.size.width, vf.size.height))

    @objc.python_method
    def load_images(self):
        size = self.roamer.pet_size
        skin = self.cfg.get("pet", "skin", default=skins.DEFAULT_SKIN)
        if size == self._size and skin == self._skin and self.images:
            return
        self._size = size
        self._skin = skin
        if not chat_bubble.is_tardis_skin(skin) and hasattr(self, "_clear_tardis_chat_layers"):
            self._clear_tardis_chat_layers()
        for state in STATES:
            path = skins.skin_path(skin, state)
            image = NSImage.alloc().initWithContentsOfFile_(path)
            if image is not None:
                image.setSize_(NSMakeSize(size, size))
            self.images[state] = image
        self.pet_view.setFrameSize_(NSMakeSize(size, size))
        self.pet_window.setContentSize_(NSMakeSize(size, size))
        self._last_drawn_pet = None
        self._last_pet_origin = None

    @objc.python_method
    def apply_look(self):
        """Push everything visual from the config onto the live windows. Called
        on startup, on every file reload, and on every settings-slider drag."""
        alpha = max(0.05, float(self.cfg.get("pet", "opacity_pct", default=100)) / 100.0)
        level = WINDOW_LEVELS.get(
            str(self.cfg.get("pet", "window_level", default="status")), NSStatusWindowLevel)
        for panel in (self.pet_window, self.bubble_window, self.chat_window):
            panel.setAlphaValue_(alpha)
            panel.setLevel_(level)
        self.load_images()
        self._apply_chat_skin_theme()
        # radii/heights are live-tunable from pet-behaviour.json (this is the
        # dev surface) — re-read them and re-fit both bubbles.
        self.bubble_radius = float(self.cfg.get("bubble", "radius_pt", default=glass.RADII["transcript"]))
        self.chat_radius = float(self.cfg.get("chat", "radius_pt", default=glass.RADII["chat"]))
        self.chat_max_h = float(self.cfg.get("chat", "max_height_pt", default=300))
        self._resize_transcript()
        if self.chat_open:
            self.resize_chat()
            self.mark_transcript_dirty()
        self._sync_voice_locale()
        self._last_pet_origin = None
        self._last_bubble_origin = None
        self._last_drawn_pet = None
        if getattr(self, "_tick_timer", None) is not None:
            self._schedule_tick_timer(idle=not self._needs_fast_tick())
        self.pet_view.setNeedsDisplay_(True)
        self.bubble_view.setNeedsDisplay_(True)

    @objc.python_method
    def _needs_fast_tick(self):
        """True only while a gesture, animation, turn, voice session, or active walk runs."""
        if getattr(self, "pet_hidden", False) or getattr(self, "snoozed_until", 0.0):
            return False
        if (getattr(self, "_dragging", False)
                or getattr(self, "_cloud_dragging", False)
                or getattr(self, "_cloud_resizing", False)
                or getattr(self, "_chat_tween", None) is not None
                or getattr(self, "_growth", None) is not None
                or getattr(self, "_toolbar_tween", None) is not None
                or getattr(self, "_scroll_spring", None) is not None
                or getattr(self, "_chat_pos_spring", None) is not None
                or getattr(self, "_chat_close_at", None) is not None
                or getattr(self, "_tardis_pet_fx", None) is not None
                or time.time() < getattr(self, "_live_scroll_until", 0.0)):
            return True
        strip = getattr(self, "thought_strip", None)
        if strip is not None and (strip.target_height() > 0.0 or strip.retiring()):
            return True
        if self._turn_running():
            return True
        voice = getattr(self, "voice", None)
        if voice is not None and voice.active():
            return True
        if not self.chat_open and self.cfg.get("motion", "roam_enabled", default=True):
            roam = BEHAVIOUR[self.state]["roam"] or self.cfg.get("motion", "roam_always", default=False)
            if roam and self.roamer.pause <= 0:
                return True
        return False

    @objc.python_method
    def _wake_tick(self):
        if getattr(self, "_tick_timer", None) is not None:
            self._schedule_tick_timer(idle=False)

    @objc.python_method
    def _schedule_tick_timer(self, idle=None):
        """Run tick_ at active frame rate during motion/UI, or 8 Hz while calm/idle."""
        if idle is None:
            idle = not self._needs_fast_tick()
        base_ms = max(8.0, float(self.cfg.get("motion", "frame_ms", default=16)))
        # A low roaming frame rate needn't slow a brief window transition.
        if getattr(self, "_growth", None) is not None and not idle:
            base_ms = min(base_ms, 1000 / 60)
        frame_ms = max(base_ms, 125.0) if idle else base_ms
        if (getattr(self, "_tick_timer", None) is not None
                and getattr(self, "_tick_frame_ms", None) == frame_ms):
            return
        old = getattr(self, "_tick_timer", None)
        if old is not None:
            old.invalidate()
        timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            frame_ms / 1000.0, self, b"tick:", None, True)
        NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)
        self._tick_timer = timer
        self._tick_frame_ms = frame_ms

    @objc.python_method
    def _sync_voice_locale(self):
        """Rebuild the voice stack when `voice.locale` changes."""
        voice = getattr(self, "voice", None)
        speech_in = getattr(voice, "speech_in", None)
        if voice is None or speech_in is None:
            return
        wanted = mac_speech.normalise_locale(
            self.voice_settings().get("locale") or mac_speech.DEFAULT_LOCALE)
        if mac_speech.normalise_locale(getattr(speech_in, "locale", "")) == wanted:
            return
        voice.close()
        self.voice = self._build_voice()
        if self.voice.enabled():
            self.voice.prewarm()
        print(f"[ayra-pet] voice language is now {wanted}", flush=True)

    @objc.python_method
    def bubble_visible(self):
        if getattr(self, "pet_hidden", False) or getattr(self, "snoozed_until", 0.0):
            return False
        if not self.cfg.get("bubble", "enabled", default=True):
            return False
        if self.chat_open:
            return False
        if time.time() < self._bubble_confirm_until:
            return True
        return bool(self.heard or self.reply)

    @objc.python_method
    def place(self):
        size = self.roamer.pet_size
        stationary = (
            self.chat_open
            or self._reduce_motion()
            or (self.state == "idle" and (
                not self.cfg.get("motion", "roam_enabled", default=True)
                or self.roamer.pause > 0
            ))
        )
        bob = 0.0 if stationary else math.sin(self.roamer.phase) * BEHAVIOUR[self.state]["bob"]
        ox = round(self.roamer.x * 2.0) / 2.0
        oy = round((self.roamer.y + bob) * 2.0) / 2.0
        origin = (ox, oy)
        pet_moved = origin != getattr(self, "_last_pet_origin", None)
        if pet_moved:
            self._last_pet_origin = origin
            self.pet_window.setFrameOrigin_(origin)
        if self.bubble_visible():
            screen, _ = self.geometry()
            bw, _, gap = self.roamer.bubble_box()
            bh = self._bubble_h                              # sized to fit its rows
            left = self.roamer.x + size / 2 - bw / 2
            left = max(screen[0], min(left, screen[0] + screen[2] - bw))
            bottom = self.roamer.y + size + gap
            if self.chat_open:               # stack above the cloud, don't overlap it
                bottom += self.chat_window.frame().size.height + gap
            bottom = max(screen[1], min(bottom, screen[1] + screen[3] - bh))
            target = (round((self.roamer.x + size / 2.0) - (left + bw / 2.0), 1),
                      round((self.roamer.y + size / 2.0) - (bottom + bh / 2.0), 1))
            if target != getattr(self, "_bubble_nub_target", (0.0, 0.0)):
                self._bubble_nub_target = target
                glass.apply_shape(self.bubble_fx, bw, bh, "above", self.bubble_radius,
                                  target=target)
                self.bubble_view.setNeedsDisplay_(True)
            b_origin = (round(left * 2.0) / 2.0, round(bottom * 2.0) / 2.0)
            if b_origin != getattr(self, "_last_bubble_origin", None):
                self._last_bubble_origin = b_origin
                self.bubble_window.setFrameOrigin_(b_origin)
            if not self.bubble_window.isVisible():
                self.bubble_window.orderFrontRegardless()
        elif self.bubble_window.isVisible():
            self.bubble_window.orderOut_(None)
            self._last_bubble_origin = None
        return pet_moved

    # ---------- timers ----------
    def tick_(self, timer):
        now = time.time()
        dt = min(0.25, now - self._last)
        self._last = now
        if os.environ.get("AYRA_PET_FPS_PROBE") == "1":
            self._tick_marks.append(now)
            if len(self._tick_marks) >= 250:
                marks = self._tick_marks
                self._tick_marks = []
                gaps = [b - a for a, b in zip(marks, marks[1:])]
                gaps.sort()
                p50 = gaps[len(gaps) // 2]
                p95 = gaps[int(len(gaps) * 0.95)]
                print(f"[ayra-pet] fps-probe: n={len(gaps)} p50={p50*1000:.0f}ms "
                      f"p95={p95*1000:.0f}ms max={gaps[-1]*1000:.0f}ms "
                      f"(target {float(self.cfg.get('motion', 'frame_ms', default=16)):.0f}ms)",
                      flush=True)
        if now >= self._reminders.next_due or (self._reminder_notes and not self._agent_busy()):
            self._deliver_reminders(now)
        if self.snoozed_until:
            if now >= self.snoozed_until:
                self.snoozed_until = 0.0
                self._sync_status_item()
                if not getattr(self, "pet_hidden", False):
                    self._last_pet_origin = None
                    self._last_drawn_pet = None
                    self.pet_window.orderFrontRegardless()
                    self.place()              # re-shows the bubble only if it has content
                    print("[ayra-pet] snooze over - back on screen", flush=True)
            else:
                return                   # hidden while snoozed; nothing to animate
        if getattr(self, "pet_hidden", False):
            return
        if not self._dragging and not self.chat_open:
            if os.environ.get("AYRA_PET_SKIP") != "move":
                screen, visible = self.geometry()
                self.roamer.step(dt, self.state, screen, visible)
        if self._transcript_dirty:
            self._transcript_dirty = False
            self.refresh_transcript()
        self._tick_thought_strip()
        self._tick_chat_tween(now)
        self._tick_chat_growth(now)
        self._tick_toolbar_tween(now)
        self._tick_chat_scroll(now)
        self._tick_chat_position(now)
        self._tick_chat_close(now)
        self._flush_task_notes()
        self._autosave_conversation(now)
        self._flush_voice_calls()
        self._poll_voice()
        self._flush_voice_speech()
        if self._stopping and not self._turn_running():
            self._stopping = False
            self._set_chat_placeholder(chat_bubble.CHAT_PLACEHOLDER)
        self._sync_face(now)
        pet_moved = False
        if os.environ.get("AYRA_PET_SKIP") != "place":
            pet_moved = bool(self.place())
        if self.chat_open:
            if (pet_moved
                    or self._chat_pos_spring is not None
                    or self._chat_tween is not None
                    or self._growth is not None
                    or self._toolbar_tween is not None):
                self.place_chat()
            if not self.cloud_controls.isHidden():
                self.cloud_controls.set_running(self._turn_running())
        if os.environ.get("AYRA_PET_SKIP") != "draw":
            draw_sig = (self.state, self.roamer.facing)
            if (draw_sig != getattr(self, "_last_drawn_pet", None)
                    or getattr(self, "_tardis_pet_fx", None) is not None):
                self._last_drawn_pet = draw_sig
                self.pet_view.setNeedsDisplay_(True)
        if getattr(self, "_tick_timer", None) is not None:
            self._schedule_tick_timer(idle=not self._needs_fast_tick())

    @objc.python_method
    def _sync_face(self, now):
        """Pick this frame's face state from active chat or voice state."""
        state = chat_bubble.resolve_state(
            self.chat_state, self._voice_face_state(), now)
        if state != self.state:
            self.state = state
            self.bubble_view.setNeedsDisplay_(True)

    def slow_(self, timer):
        if os.environ.get("AYRA_PET_SKIP") == "slow":
            return
        if self.cfg.reload():
            self.apply_look()
            if self.settings is not None:
                self.settings.refresh()
            print("[ayra-pet] behaviour reloaded", flush=True)
        if (not getattr(self, "pet_hidden", False)
                and not self.snoozed_until
                and not self.chat_open
                and self.cfg.get("motion", "roam_enabled", default=True)):
            screen, _ = self.geometry()
            self.sampler.sample(screen[3], own_pids=(os.getpid(),))
            self.space.tick(screen[3])
            self.sampler.regions = list(self.space.regions)
        self._maybe_auto_check_updates()

    @objc.python_method
    def _maybe_auto_check_updates(self):
        if os.environ.get("AYRA_PET_NO_AUTO_UPDATE") == "1":
            return
        if self._update_check_inflight or self._update_install_inflight:
            return
        now = time.time()
        if now < self._next_update_poll_at:
            return
        self._next_update_poll_at = now + 300.0
        is_startup = not self._startup_update_checked
        self._startup_update_checked = True
        if not updater.should_auto_check(
            self.cfg.data, updater.load_state(), now=now, is_startup=is_startup
        ):
            return
        self._update_check_inflight = True
        threading.Thread(target=self._run_auto_update_check, daemon=True).start()

    @objc.python_method
    def _run_auto_update_check(self):
        result = updater.check_for_update()
        with self._auto_update_lock:
            self._auto_update_result = result
        self.performSelectorOnMainThread_withObject_waitUntilDone_(
            b"onAutoUpdateCheck:", None, False)

    def onAutoUpdateCheck_(self, _ignored):
        self._update_check_inflight = False
        with self._auto_update_lock:
            result = self._auto_update_result
        if result is None or result.status != "update_available" or result.release is None:
            return
        release = result.release
        if str(updater.load_state().get("skipped_version") or "") == release.version:
            return
        self._available_update = release
        if self.settings is not None:
            self.settings.set_discovered_release(release)

        upd_cfg = updater.update_settings(self.cfg.data)
        can_replace, _ = updater.can_replace_bundle(updater.running_app_bundle_path())
        if upd_cfg["auto_install"] and can_replace:
            agent_busy = self._agent_thread is not None and self._agent_thread.is_alive()
            voice_busy = getattr(self, "voice", None) is not None and self.voice.active()
            if not agent_busy and not voice_busy:
                self._update_install_inflight = True
                print(f"[ayra-pet] auto-installing update v{release.version}", flush=True)
                threading.Thread(
                    target=self._run_background_install,
                    args=(release, updater.running_app_bundle_path()),
                    daemon=True,
                ).start()
            return

        if self._notified_update_version == release.version:
            return
        self._notified_update_version = release.version
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        alert = NSAlert.alloc().init()
        alert.setMessageText_(f"Ayra Pet v{release.version} is available")
        alert.setInformativeText_(
            f"You are running v{result.current_version}. "
            "Would you like to download and install the update now?"
        )
        alert.addButtonWithTitle_("Install & Relaunch")
        alert.addButtonWithTitle_("Later")
        alert.addButtonWithTitle_("Skip This Version")
        choice = alert.runModal()
        if choice == NSAlertFirstButtonReturn:
            self.openSettings_(None)
            self.settings.set_discovered_release(release)
            self.settings.checkUpdates_(None)
        elif choice == NSAlertThirdButtonReturn:
            try:
                st = updater.load_state()
                st["skipped_version"] = release.version
                updater.save_state(st)
            except OSError:
                pass

    @objc.python_method
    def _run_background_install(self, release, app_path):
        temp_dir = Path(tempfile.mkdtemp(prefix="ayra-auto-update-"))
        try:
            dmg_path = updater.download_and_verify(release, temp_dir)
            staged_app = updater.stage_app_from_dmg(dmg_path, temp_dir / "stage")
            updater.spawn_replace_and_relaunch(app_path, staged_app, temp_dir)
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"terminateForAutoUpdate:", None, False)
        except Exception as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"autoUpdateFailed:", str(exc), False)

    def terminateForAutoUpdate_(self, _ignored):
        NSApplication.sharedApplication().terminate_(None)

    def autoUpdateFailed_(self, message):
        self._update_install_inflight = False
        print(f"[ayra-pet] auto-update failed: {message}", flush=True)

    # ---------- chat cloud ----------
    @objc.python_method
    def chat_geometry(self):
        c = self.cfg.data.get("chat", {})
        return (float(c.get("width_pt", 320)),
                float(c.get("min_height_pt", 52)),          # collapsed = just the input
                float(c.get("gap_pt", 10)))

    @objc.python_method
    def _field_height(self):
        """Height the input field needs for the prompt in it right now: one row
        when it is empty, one row per wrapped line up to MAX_INPUT_ROWS."""
        width = max(40.0, float(self.chat_field.frame().size.width) - 4.0)
        return chat_bubble.field_height(
            chat_bubble.field_text_height(self.chat_field.stringValue(), width))

    @property
    def chat_field_height(self):
        """What the cloud view reads when it measures the chrome around the
        conversation — the live input-field height."""
        return self._field_height()

    @property
    def thought_strip_height(self):
        """What the cloud view reserves under the transcript for the docked
        thought strip — 0 when nothing is docked or the strip is on its way out."""
        strip = getattr(self, "thought_strip", None)
        return strip.target_height() if strip is not None else 0.0

    def controlTextDidChange_(self, notification):
        """Keep the cloud sized to the prompt and make a manual edit the draft."""
        if not self._setting_prompt_history:
            self.prompt_history.edited(str(self.chat_field.stringValue()))
        self._prompt_text_did_change()

    @objc.python_method
    def _prompt_text_did_change(self):
        """The prompt wrapped onto another line (or lost one): the cloud follows,
        animated — same motion the streamed reply uses."""
        if self.chat_open:
            self._wake_tick()
            self.resize_chat()
            self.chat_view.setNeedsDisplay_(True)

    @objc.python_method
    def _layout_chat_field(self):
        """Keep the input field and the transcript inside the panel body — their
        y depends on which side the nub landed on.

        The field sits in the strip at the top; the scroll view fills everything
        below the divider. The document view is sized to its content so the
        scroller knows how far there is to go.
        """
        f = self.chat_window.frame()
        bx, by, bw, bh = glass.body_rect(f.size.width, f.size.height, self.chat_side)
        field_h = self._field_height()
        toolbar_h = self.cloud_toolbar_height
        drawn_toolbar_h = self._place_cloud_controls(bx, by, bw, toolbar_h)
        reserve = chat_bubble.mic_reserved_width(self.voice_chip_visible)
        self.chat_field.setFrame_(NSMakeRect(bx + 10, by + 10 + drawn_toolbar_h,
                                             bw - 20 - reserve, field_h))

        strip = chat_bubble.strip_h(len(getattr(self, "pending_attachments", ()) or ()),
                                    field_h, drawn_toolbar_h)
        top = by + strip + chat_bubble.GAP + 1 + chat_bubble.GAP
        foot = by + bh - chat_bubble.PAD
        height = max(0.0, foot - top)
        content = self.chat_doc.content_height(bw)
        # The strip's window follows the body: a pinned or tall cloud fills
        # with the live thought instead of leaving an empty middle above a
        # fixed window.
        strip_view = getattr(self, "thought_strip", None)
        if strip_view is not None:
            strip_view.set_window(thought_strip.window_lines(height, content))
        # The docked thought strip shares the body with the transcript; while
        # the cloud grows toward both, the strip takes the shortfall so the
        # transcript above it is never clipped mid-motion (split_body).
        docked = self.thought_strip_height
        thought_h = 0.0
        if docked:
            _, mby, _, mbh = glass.body_rect(f.size.width, self.chat_max_h, self.chat_side)
            most = max(0.0, (mby + mbh - chat_bubble.PAD) - top)
            height, thought_h = thought_strip.split_body(height, content, docked, most)
        waiting = self._waiting_for_answer() and height >= transcript_view.WaitingDots.HEIGHT
        if waiting:
            height -= transcript_view.WaitingDots.HEIGHT
        self._waiting_dots.place(bx + transcript_view.PAD, top + min(height, content),
                                 waiting, waiting and self._reduce_motion())
        self.chat_scroll.setFrame_(NSMakeRect(bx, top, bw, height))
        self.chat_doc.setFrame_(NSMakeRect(0, 0, bw, max(content, height)))
        if strip_view is not None:
            if strip_view.retiring():
                # It reserves nothing any more; it fades where it was, pinned
                # to the foot, while the cloud already sizes for what follows.
                fading = float(strip_view.frame().size.height)
                strip_view.setFrame_(NSMakeRect(bx, max(top, foot - fading), bw, fading))
            else:
                strip_view.setFrame_(NSMakeRect(bx, top + height, bw, thought_h))
        # AppKit does NOT follow a resized control with its field editor: while
        # the prompt is being typed the editor keeps the old frame, so a field
        # that just grew a row would edit through a one-row-tall window. Park it
        # on the field's new rect.
        editor = getattr(self, "_chat_field_editor", None)
        if editor is not None:
            try:
                if self.chat_window.firstResponder() is editor:
                    editor.setFrame_(self.chat_view.convertRect_toView_(
                        self.chat_field.frame(), None))
            except Exception:
                pass                          # layout must never break the app
        self._update_scroll_fade()
        # The resize zones are cut around the field, the controls row and the
        # mic chip. During a drag AppKit already owns the cursor; rebuilding all
        # cursor rects on every frame only adds layout churn. Refresh on mouse-up.
        if not self._cloud_resizing:
            self.chat_window.invalidateCursorRectsForView_(self.chat_view)

    @objc.python_method
    def _set_chat_height(self, height):
        """Put the cloud — and everything inside it — at `height` right now."""
        f = self.chat_window.frame()
        self.chat_window.setContentSize_(NSMakeSize(f.size.width, height))
        glass.apply_shape(self.chat_fx, f.size.width, height,
                          self.chat_side, self.chat_radius,
                          target=getattr(self, "_chat_nub_target", (0.0, 0.0)))
        self._layout_chat_field()
        self.place_chat()
        self._anchor_transcript()
        self.chat_view.setNeedsDisplay_(True)
        self.chat_doc.setNeedsDisplay_(True)

    @objc.python_method
    def _chat_body_width(self):
        """The width the conversation is DRAWN at — inside the nub margins.

        `_layout_chat_field` lays the document out at this width, so measuring at
        the full window width under-measured wrapped text and could leave the
        last line clipped (review 2026-09-23).
        """
        f = self.chat_window.frame()
        return float(glass.body_rect(f.size.width, f.size.height, self.chat_side)[2])

    @objc.python_method
    def _prompt_clip_chars(self):
        """Characters of the user prompt kept in the folded cloud."""
        if getattr(self, "chat_window", None) is None:
            return tx.PROMPT_CLIP_CHARS
        text_w = (self._chat_body_width() - 2 * transcript_view.PAD
                  - transcript_view.LABEL_W)
        return tx.prompt_clip_chars(text_w)

    # ---------- resize grip ----------
    @property
    def cloud_toolbar_height(self):
        """What the cloud view reserves at its top for the controls row: its
        height while the cloud is big enough to carry it, 0 otherwise."""
        window = getattr(self, "chat_window", None)
        if window is None:
            return 0.0
        size = window.frame().size
        return (cloud_controls.TOOLBAR_H
                if cloud_controls.is_big(size.width, size.height) else 0.0)

    @property
    def drawn_toolbar_height(self):
        """The live visual height of the controls shelf: interpolated by
        _toolbar_tween while the drawer slides open/closed, or equal to
        cloud_toolbar_height otherwise."""
        tween = getattr(self, "_toolbar_tween", None)
        if tween is not None:
            value = float(tween.value(time.time()))
            self._toolbar_h_current = value
            return value
        return self.cloud_toolbar_height

    @objc.python_method
    def _tick_toolbar_tween(self, now):
        """Step the toolbar shelf's slide-in/out motion on the main thread."""
        tween = getattr(self, "_toolbar_tween", None)
        if tween is None:
            return
        controls = getattr(self, "cloud_controls", None)
        if not self.chat_open:
            self._toolbar_tween = None
            self._toolbar_h_current = tween.end
            if controls is not None and controls.concealing():
                controls.finish_conceal()
            return
        value = tween.value(now)
        self._toolbar_h_current = value
        if tween.finished(now):
            self._toolbar_h_current = tween.end
            self._toolbar_tween = None
            if tween.end == 0.0 and controls is not None and controls.concealing():
                controls.finish_conceal()
        self._layout_chat_field()
        self.chat_view.setNeedsDisplay_(True)

    @objc.python_method
    def _place_cloud_controls(self, bx, by, bw, toolbar_h):
        """Lay the controls row along the body's top, clear of the grip; hide
        it while the cloud is smaller than cloud_controls.is_big wants. Returns
        the drawn toolbar height for this frame."""
        controls = getattr(self, "cloud_controls", None)
        if controls is None:
            return 0.0
        if not toolbar_h and controls.isHidden() and self._toolbar_tween is None:
            for view in (self.chat_field, self.chat_scroll):
                if view is not None and view.layer() is not None:
                    view.layer().removeAnimationForKey_(cloud_controls.REVEAL_KEY)
                    view.layer().removeAnimationForKey_(cloud_controls.CONCEAL_KEY)
            return 0.0

        corner = cloud_controls.grip_corner(self.chat_side)
        room = cloud_controls.GRIP_PT + 6.0 if corner.startswith("top") else 0.0
        left = bx + 10.0 + (room if corner.endswith("left") else 0.0)
        row_w = max(0.0, bw - 20.0 - room)

        if not toolbar_h:
            motion = not self._reduce_motion() and bool(getattr(self, "chat_open", False))
            if not motion:
                self._toolbar_tween = None
                self._toolbar_h_current = 0.0
                controls.conceal(motion=False)
                for view in (self.chat_field, self.chat_scroll):
                    if view is not None and view.layer() is not None:
                        view.layer().removeAnimationForKey_(cloud_controls.REVEAL_KEY)
                        view.layer().removeAnimationForKey_(cloud_controls.CONCEAL_KEY)
                return 0.0
            dur = cloud_controls.conceal_total_seconds(len(controls._ordered_buttons()))
            if not controls.concealing():
                now = time.time()
                start_h = (self._toolbar_tween.value(now)
                           if self._toolbar_tween is not None else cloud_controls.TOOLBAR_H)
                controls.conceal(motion=True)
                if getattr(self, "_cloud_resizing", False) or self._toolbar_tween is not None:
                    self._toolbar_tween = cloud_controls.ToolbarTween(
                        start_h, 0.0, duration=dur, now=now)
                    self._toolbar_h_current = start_h
                else:
                    self._toolbar_tween = cloud_controls.ToolbarTween(
                        0.0, 0.0, duration=dur, now=now)
                    self._toolbar_h_current = 0.0
                    self._glide_below_toolbar(-start_h, duration=dur,
                                              key=cloud_controls.CONCEAL_KEY)
            drawn_toolbar_h = self.drawn_toolbar_height
            if self._toolbar_tween is not None and self._toolbar_tween.start > 0.0:
                slide_offset = drawn_toolbar_h - cloud_controls.TOOLBAR_H
            else:
                slide_offset = 0.0
            controls.setFrame_(NSMakeRect(left, by + 5.0 + slide_offset,
                                          row_w, cloud_controls.TOOLBAR_H - 2.0))
            controls.layout_buttons()
            return drawn_toolbar_h

        drawn_toolbar_h = self.drawn_toolbar_height
        slide_offset = drawn_toolbar_h - cloud_controls.TOOLBAR_H
        controls.setFrame_(NSMakeRect(left, by + 5.0 + slide_offset,
                                      row_w, cloud_controls.TOOLBAR_H - 2.0))
        state = self._cloud_controls_state()
        reveal = controls.isHidden() or controls.concealing()
        if reveal or state != getattr(self, "_cloud_controls_last", None):
            controls.refresh(state)          # symbols are rebuilt only on a change
            self._cloud_controls_last = state
        else:
            controls.layout_buttons()
        if reveal:
            motion = not self._reduce_motion()
            controls.reveal(motion=motion)
            if motion:
                now = time.time()
                if getattr(self, "_cloud_resizing", False):
                    start_h = (self._toolbar_tween.value(now)
                               if self._toolbar_tween is not None else 0.0)
                    self._toolbar_h_current = start_h
                    self._toolbar_tween = cloud_controls.ToolbarTween(
                        start_h, toolbar_h, duration=cloud_controls.REVEAL_SECONDS, now=now)
                    drawn_toolbar_h = start_h
                    controls.setFrame_(NSMakeRect(
                        left, by + 5.0 + drawn_toolbar_h - cloud_controls.TOOLBAR_H,
                        row_w, cloud_controls.TOOLBAR_H - 2.0))
                else:
                    self._toolbar_tween = None
                    self._toolbar_h_current = toolbar_h
                    drawn_toolbar_h = toolbar_h
                    self._glide_below_toolbar(toolbar_h)
        elif self._toolbar_tween is not None and self._toolbar_tween.end == 0.0:
            now = time.time()
            self._toolbar_tween.retarget(toolbar_h, duration=cloud_controls.REVEAL_SECONDS, now=now)
            self._toolbar_h_current = self._toolbar_tween.value(now)
            drawn_toolbar_h = self._toolbar_h_current
            controls.setFrame_(NSMakeRect(
                left, by + 5.0 + drawn_toolbar_h - cloud_controls.TOOLBAR_H,
                row_w, cloud_controls.TOOLBAR_H - 2.0))
        return drawn_toolbar_h

    @objc.python_method
    def _glide_below_toolbar(self, toolbar_h, duration=None, key=None):
        """Smoothly glide the input field and transcript as the controls shelf
        slides in or out, using an additive Core Animation offset so AppKit
        frames stay at their final resting targets immediately."""
        timing = cloud_controls.CAMediaTimingFunction.functionWithControlPoints____(
            *cloud_controls.REVEAL_CURVE)
        dur = float(cloud_controls.REVEAL_SECONDS if duration is None else duration)
        anim_key = cloud_controls.REVEAL_KEY if key is None else key
        for view in (self.chat_field, self.chat_scroll):
            if view is None:
                continue
            view.setWantsLayer_(True)
            layer = view.layer()
            if layer is None:
                continue
            superview = view.superview()
            flipped = bool(superview is not None and superview.isFlipped())
            glide = cloud_controls.CABasicAnimation.animationWithKeyPath_("position.y")
            glide.setFromValue_(-float(toolbar_h) if flipped else float(toolbar_h))
            glide.setToValue_(0.0)
            glide.setAdditive_(True)
            glide.setDuration_(dur)
            glide.setTimingFunction_(timing)
            layer.addAnimation_forKey_(glide, anim_key)

    @objc.python_method
    def _cloud_controls_state(self):
        model = self.cfg.data.get("model") or {}
        agent = self.cfg.data.get("agent") or {}
        provider = str(model.get("provider") or "")
        text_rgb = skins.chat_text_rgb_override(getattr(self, "_skin", None))
        return {"phosphor": text_rgb if text_rgb is not None else PHOSPHOR.get(self.state, PHOSPHOR["idle"]),
                "effort": cloud_controls.current_effort(
                    provider, str(agent.get("reasoning_effort") or "")),
                "model_label": str(model.get("model_name") or provider or "?"),
                "chat_only": bool(agent.get("chat_only", False)),
                "workspace": self._chat_workspace,
                "permission": self.agent_mode,
                "running": self._turn_running()}

    @objc.python_method
    def _refresh_cloud_controls(self):
        controls = getattr(self, "cloud_controls", None)
        if controls is None:
            return
        state = self._cloud_controls_state()
        controls.refresh(state)
        self._cloud_controls_last = state

    @objc.python_method
    def _has_key(self, provider):
        """Whether the chat backend can resolve a credential, cached briefly."""
        cache = getattr(self, "_key_cache_store", None)
        if cache is None:
            cache = {}
            self._key_cache_store = cache
        now = time.time()
        hit = cache.get(provider)
        if hit is not None and now - hit[0] < 60.0:
            return hit[1]
        try:
            present = bool(providers.resolve_key(provider, providers.load_key(provider)))
        except Exception:
            present = False
        cache[provider] = (now, present)
        return present

    @objc.python_method
    def _pop_menu(self, menu, sender):
        """Open `menu` under the button that asked for it."""
        if sender is None or not hasattr(sender, "bounds"):
            return
        y = sender.bounds().size.height + 2.0 if sender.isFlipped() else -2.0
        menu.popUpMenuPositioningItem_atLocation_inView_(None, NSMakePoint(0.0, y), sender)

    def cloudEffortMenu_(self, sender):
        model = self.cfg.data.get("model") or {}
        provider = str(model.get("provider") or "")
        current = cloud_controls.current_effort(
            provider, str((self.cfg.data.get("agent") or {}).get("reasoning_effort") or ""))
        menu = NSMenu.alloc().init()
        levels = cloud_controls.effort_levels(provider)
        if not levels:
            menu.addItem_(NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "No thinking control for this model", None, ""))
        for level in levels:
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                cloud_controls.EFFORT_TITLES[level], b"pickEffort:", "")
            item.setTarget_(self)
            item.setRepresentedObject_(level)
            item.setState_(1 if level == current else 0)
            menu.addItem_(item)
        self._pop_menu(menu, sender)

    def pickEffort_(self, sender):
        level = str(sender.representedObject())
        plant(self.cfg.data, ("agent", "reasoning_effort"), level)
        self._persist_config()
        self._refresh_cloud_controls()
        print(f"[ayra-pet] thinking power: {level}", flush=True)

    def cloudModelMenu_(self, sender):
        menu = NSMenu.alloc().init()
        for provider, model, label, checked in cloud_controls.model_choices(
                self.cfg.data.get("model") or {}, self._has_key):
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                label, b"pickModel:", "")
            item.setTarget_(self)
            item.setRepresentedObject_([provider, model])
            item.setState_(1 if checked else 0)
            menu.addItem_(item)
        setup_rows = cloud_controls.setup_provider_choices(self._has_key)
        if setup_rows:
            menu.addItem_(NSMenuItem.separatorItem())
            header = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Configure Provider / Add API Key", None, "")
            header.setEnabled_(False)
            menu.addItem_(header)
            for provider, model, label in setup_rows:
                item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                    label, b"pickProviderSetup:", "")
                item.setTarget_(self)
                item.setRepresentedObject_([provider, model])
                menu.addItem_(item)
        menu.addItem_(NSMenuItem.separatorItem())
        cfg_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "AI Model & API Keys…", b"openModel:", "")
        cfg_item.setTarget_(self)
        menu.addItem_(cfg_item)
        settings_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Settings…", b"openSettings:", "")
        settings_item.setTarget_(self)
        menu.addItem_(settings_item)
        self._pop_menu(menu, sender)

    def pickModel_(self, sender):
        provider, model = (str(value) for value in list(sender.representedObject()))
        plant(self.cfg.data, ("model", "provider"), provider)
        plant(self.cfg.data, ("model", "model_name"), model)
        self._persist_config()
        self._refresh_cloud_controls()
        print(f"[ayra-pet] model: {provider} / {model}", flush=True)

    def pickProviderSetup_(self, sender):
        provider, model = (str(value) for value in list(sender.representedObject()))
        plant(self.cfg.data, ("model", "provider"), provider)
        if model:
            plant(self.cfg.data, ("model", "model_name"), model)
        self._persist_config()
        self._on_model_changed()
        self.openModel_(None)

    def cloudSettingsMenu_(self, sender):
        menu = NSMenu.alloc().init()
        model_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "AI Model & API Keys…", b"openModel:", "")
        model_item.setTarget_(self)
        menu.addItem_(model_item)
        settings_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Settings…", b"openSettings:", "")
        settings_item.setTarget_(self)
        menu.addItem_(settings_item)
        memory_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Open memory", b"openMemory:", "")
        memory_item.setTarget_(self)
        menu.addItem_(memory_item)
        upd_title = (
            f"Update Available (v{self._available_update.version})…"
            if getattr(self, "_available_update", None) is not None
            else "Check for Updates…"
        )
        update_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            upd_title, b"checkUpdatesMenu:", "")
        update_item.setTarget_(self)
        menu.addItem_(update_item)
        self._pop_menu(menu, sender)

    def cloudToggleMode_(self, sender):
        self._set_chat_only(not bool((self.cfg.data.get("agent") or {}).get("chat_only")))

    def cloudAttach_(self, sender):
        self._pick_chat_paths(False, self.attach_file_urls)

    def cloudWorkspaceMenu_(self, sender):
        menu = NSMenu.alloc().init()
        if self._chat_workspace:
            header = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                f"Workspace: {cloud_controls.workspace_label(self._chat_workspace)}", None, "")
            header.setEnabled_(False)
            menu.addItem_(header)
            menu.addItem_(NSMenuItem.separatorItem())
        choose = menu.addItemWithTitle_action_keyEquivalent_("Choose folder…", b"cloudChooseWorkspace:", "")
        choose.setTarget_(self)
        if self._chat_workspace:
            clear = menu.addItemWithTitle_action_keyEquivalent_("Clear workspace", b"cloudClearWorkspace:", "")
            clear.setTarget_(self)
        self._pop_menu(menu, sender)

    def cloudChooseWorkspace_(self, sender):
        if not self._turn_running():
            self._pick_chat_paths(True, self._choose_chat_workspace)

    def cloudClearWorkspace_(self, sender):
        if not self._turn_running():
            self._chat_workspace = None
            self._refresh_cloud_controls()

    @objc.python_method
    def _choose_chat_workspace(self, paths):
        if not paths or self._turn_running():
            return
        path = os.path.realpath(paths[0])
        if not os.path.isdir(path) or permissions.path_denied_reason(path, write=True):
            self.transcript.add_error("Choose an accessible coding workspace.")
            self.refresh_transcript()
            return
        self._chat_workspace = path
        self._refresh_cloud_controls()

    @objc.python_method
    def _pick_chat_paths(self, folders, accept):
        if self._chat_picker is not None:
            return
        panel = NSOpenPanel.openPanel()
        self._chat_picker = panel
        panel.setCanChooseFiles_(not folders)
        panel.setCanChooseDirectories_(folders)
        panel.setAllowsMultipleSelection_(not folders)
        panel.setPrompt_("Choose" if folders else "Attach")
        panel.setTitle_("Coding workspace" if folders else "Attach files to Ayra")
        panel.setLevel_(self.chat_window.level() + 1)

        def finished(response):
            self._chat_picker = None
            if response == NSModalResponseOK:
                accept([str(url.path()) for url in panel.URLs()])
            if self.chat_open:
                self.chat_window.makeKeyAndOrderFront_(None)
                self.chat_window.makeFirstResponder_(self.chat_field)

        panel.beginWithCompletionHandler_(finished)

    def cloudPermissionMenu_(self, sender):
        menu = NSMenu.alloc().init()
        for mode, label in self._agent_permission_choices():
            item = menu.addItemWithTitle_action_keyEquivalent_(label, b"selectAgentMode:", "")
            item.setTarget_(self)
            item.setRepresentedObject_(mode)
            item.setState_(1 if mode == self.agent_mode else 0)
        self._pop_menu(menu, sender)

    @objc.python_method
    def _agent_permission_choices(self):
        return (("auto", "Auto — run tools without asking"),
                ("ask", "Ask before writes and commands"),
                ("readonly", "Read-only — block file edits and commands"))

    def cloudStop_(self, sender):
        if self._turn_running():
            self.handle_escape()

    def toggleNormalMode_(self, sender):
        self._set_chat_only(not bool((self.cfg.data.get("agent") or {}).get("chat_only")))

    @objc.python_method
    def _set_chat_only(self, value):
        """Normal mode on or off — plain chat with memory, or the full agent."""
        plant(self.cfg.data, ("agent", "chat_only"), bool(value))
        self._persist_config()
        self._refresh_cloud_controls()
        print(f"[ayra-pet] {'normal' if value else 'agent'} mode", flush=True)

    @objc.python_method
    def _pinned_chat_height(self):
        """Pinned cloud height (chat.height_pt), or None for auto-sizing."""
        value = (self.cfg.data.get("chat") or {}).get("height_pt")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return None
        return float(value)

    @objc.python_method
    def _chat_target_height(self, events=None):
        """The height the cloud should have now: the pinned one, kept on the
        screen — or what `events` (default: what is shown) need."""
        pinned = self._pinned_chat_height()
        if pinned is not None:
            _, visible = self.geometry()
            return max(cloud_controls.MIN_H,
                       min(pinned, cloud_controls.max_size(visible)[1]))
        cw = self._chat_body_width()
        if events is None:
            return self.chat_view.desired_height(cw, self.chat_max_h)
        return self.chat_view.desired_height_for(events, cw, self.chat_max_h)

    @objc.python_method
    def _set_chat_size(self, width, height):
        """Put the cloud at `width` x `height` right now — the grip's motion."""
        self.chat_window.setContentSize_(NSMakeSize(width, height))
        glass.apply_shape(self.chat_fx, width, height, self.chat_side, self.chat_radius,
                          target=getattr(self, "_chat_nub_target", (0.0, 0.0)))
        self._layout_chat_field()
        self.place_chat()
        self._anchor_transcript()
        if not self._cloud_resizing:
            self.chat_window.invalidateCursorRectsForView_(self.chat_view)
        self.chat_view.setNeedsDisplay_(True)
        self.chat_doc.setNeedsDisplay_(True)

    @objc.python_method
    def _resize_start(self, location, handle=None):
        """A resize handle was pressed at `location` (screen points): `handle`
        is an edge or corner from cloud_controls.handle_at, the grip's corner
        by default."""
        try:
            clip = self.chat_scroll.contentView().bounds()
            reading_offset = float(clip.origin.y)
            previous_last_set = float(getattr(self, "_scroll_last_set", reading_offset))
        except Exception:
            reading_offset = previous_last_set = 0.0
        self._resize_reading_offset = reading_offset
        self._resize_previous_last_set = previous_last_set
        self._resize_follow_tail = chat_bubble.resize_follows_tail(
            reading_offset, previous_last_set,
            getattr(self, "_chat_follow_tail", False),
            manually_scrolled=getattr(self, "_scroll_manual", False))
        self._scroll_spring = None             # direct manipulation, not a second animation
        self._cloud_resizing = True
        self._size_by_hand = True
        self._wake_tick()
        self._resize_handle = handle or cloud_controls.grip_corner(self.chat_side)
        self._growth = None                  # the hand owns the size now
        self._chat_tween = None
        self._chat_tween_mode = None
        size = self.chat_window.frame().size
        self._resize_from = (float(size.width), float(size.height))
        self._resize_origin = (float(location[0]), float(location[1]))

    @objc.python_method
    def _resize_to(self, location):
        if not self._cloud_resizing:
            return
        _, visible = self.geometry()
        delta = (float(location[0]) - self._resize_origin[0],
                 float(location[1]) - self._resize_origin[1])
        width, height = cloud_controls.resized_by(
            self._resize_from, delta, self.chat_side, self._resize_handle,
            maximum=cloud_controls.max_size(visible))
        self._set_chat_size(width, height)

    @objc.python_method
    def _resize_finish(self):
        """Let go of a resize handle: a changed size is pinned and saved, once.

        A press that never moved pins nothing (2026-11-23): with whole edges as
        handles, a plain click near the rim must not freeze the cloud at its
        size. It counts as a click on the glass instead."""
        if not self._cloud_resizing:
            return
        follow_tail = getattr(self, "_resize_follow_tail", True)
        previous_last_set = getattr(self, "_resize_previous_last_set", self._scroll_last_set)
        self._cloud_resizing = False
        if not follow_tail:
            # Preserve the manual-scroll marker: making last_set equal to the
            # restored offset here would re-engage tail-follow on the next tick.
            self._scroll_last_set = previous_last_set
        self._resize_follow_tail = None
        self._resize_reading_offset = None
        self._resize_previous_last_set = None
        self.chat_window.invalidateCursorRectsForView_(self.chat_view)
        size = self.chat_window.frame().size
        moved = (abs(float(size.width) - self._resize_from[0]) >= 0.5
                 or abs(float(size.height) - self._resize_from[1]) >= 0.5)
        if moved:
            chat = self.cfg.data.setdefault("chat", {})
            chat["width_pt"] = int(round(size.width))
            chat["height_pt"] = int(round(size.height))
            self._persist_config()
        elif self.chat_window.isVisible():
            self.chat_window.makeKeyAndOrderFront_(None)
            self.chat_window.makeFirstResponder_(self.chat_field)
        self.place_chat()                    # the side may re-choose now

    @objc.python_method
    def cloud_resize_begin(self, event, handle=None):
        location = self.chat_window.convertPointToScreen_(event.locationInWindow())
        self._resize_start((location.x, location.y), handle)

    @objc.python_method
    def cloud_resize_move(self, event):
        location = self.chat_window.convertPointToScreen_(event.locationInWindow())
        self._resize_to((location.x, location.y))

    @objc.python_method
    def cloud_resize_end(self, event):
        self._resize_finish()

    @objc.python_method
    def cloud_resize_reset(self):
        """A double-click on the grip: the default width again, and the cloud
        grows with its content as before."""
        self._cloud_resizing = False
        self._size_by_hand = False
        chat = self.cfg.data.setdefault("chat", {})
        chat.pop("height_pt", None)
        chat["width_pt"] = int(cloud_controls.DEFAULT_W)
        self._persist_config()
        self._growth = None
        self._set_chat_size(cloud_controls.DEFAULT_W, self.chat_window.frame().size.height)
        self.resize_chat()

    @objc.python_method
    def _waiting_for_answer(self):
        return (self._answer_pending and not self._approval_gates
                and not self._shows_process() and self._turn_typed)

    @objc.python_method
    def _reading_size(self):
        """Measure only the question and its answer. The saved grip size is
        untouched. Try a wider column only if vertical space runs out."""
        if (not self._exchange_focus or not self._turn_typed or self._size_by_hand
                or self._voice_session_open() or getattr(self, "_pi_progress_opened", False)
                or self._shows_process() and self._answer_pending):
            return None
        events = self.chat_visible_events
        if not events:
            return None
        max_w, max_h = cloud_controls.max_size(self.geometry()[1])
        width = min(max_w, max(cloud_controls.MIN_W, self.chat_geometry()[0]))
        widest = min(max_w, max(width, 860))
        extra = transcript_view.WaitingDots.HEIGHT if self._waiting_for_answer() else 0
        # The tail may move from the bottom to a side while growing. Reserve
        # its width in either position so the last line still fits after a flip.
        while True:
            body = width - glass.NUB - 1
            needed = self.chat_view.desired_height_for(events, body, max_h + 1)
            height = math.ceil(needed + extra + 2)
            if height <= max_h or width >= widest:
                return width, min(max_h, max(cloud_controls.MIN_H, height))
            width = min(widest, round(width * 1.32))

    @objc.python_method
    def resize_chat(self):
        """Animate measured changes from the current frame, including reversals."""
        if self._chat_tween is not None or self._cloud_resizing:
            return
        f = self.chat_window.frame().size
        target = self._reading_size()
        width, height = target if target else (f.width, self._chat_target_height())
        if abs(f.height - height) < 0.5 and abs(f.width - width) < 0.5:
            self._growth = None
            self._layout_chat_field()
            return
        if self._reduce_motion():
            self._growth = None
            self._set_chat_size(width, height)
            return
        if self._growth is None:
            self._growth = chat_bubble.SizeTween(f.width, f.height, width, height)
        else:
            self._growth.retarget_size(width, height)
        self._layout_chat_field()

    @objc.python_method
    def _tick_chat_growth(self, now):
        growth = self._growth
        if growth is None:
            return
        if not self.chat_open:
            self._growth = None
            return
        width, height = growth.step_size(now)
        if growth.finished():
            self._growth = None
        f = self.chat_window.frame().size
        if self._growth is None or abs(f.width - width) >= 0.25 or abs(f.height - height) >= 0.25:
            self._set_chat_size(width, height)

    @objc.python_method
    def _resize_transcript(self):
        """Fit the caption window to its 1-2 rows."""
        w, h = self.bubble_view.desired_size()
        self._bubble_h = h
        f = self.bubble_window.frame()
        if abs(f.size.width - w) >= 0.5 or abs(f.size.height - h) >= 0.5:
            self.bubble_window.setContentSize_(NSMakeSize(w, h))
            glass.apply_shape(self.bubble_fx, w, h, "above", self.bubble_radius,
                              target=getattr(self, "_bubble_nub_target", (0.0, 0.0)))

    @objc.python_method
    def _apply_chat_origin(self, ox, oy, *, cw=None, ch=None):
        f = self.chat_window.frame()
        cw = float(f.size.width if cw is None else cw)
        ch = float(f.size.height if ch is None else ch)
        size = self.roamer.pet_size
        target = (round((self.roamer.x + size / 2.0) - (ox + cw / 2.0), 1),
                  round((self.roamer.y + size / 2.0) - (oy + ch / 2.0), 1))
        if target != getattr(self, "_chat_nub_target", (0.0, 0.0)):
            self._chat_nub_target = target
            glass.apply_shape(self.chat_fx, cw, ch, self.chat_side, self.chat_radius, target=target)
            self.chat_view.setNeedsDisplay_(True)
        self.chat_window.setFrameOrigin_((ox, oy))

    @objc.python_method
    def _tick_chat_position(self, now):
        spring = getattr(self, "_chat_pos_spring", None)
        if spring is None:
            return
        if not self.chat_open or self._dragging or self._cloud_dragging or self._cloud_resizing:
            self._chat_pos_spring = None
            return
        ox, oy = spring.step(now)
        self._apply_chat_origin(ox, oy)
        if spring.finished():
            self._chat_pos_spring = None

    @objc.python_method
    def place_chat(self, *, snap=False):
        screen, visible = self.geometry()
        size = self.roamer.pet_size
        pet_rect = (self.roamer.x, self.roamer.y, size, size)
        f = self.chat_window.frame()
        cw, ch = f.size.width, f.size.height                 # live size, not a constant
        _, _, gap = self.chat_geometry()
        side, (ox, oy) = chat_bubble.choose_bubble_side(pet_rect, (cw, ch), visible, gap)
        if self._cloud_dragging or self._cloud_resizing:
            # Hold the side still for the length of the gesture: letting
            # choose_bubble_side flip it mid-drag snaps the cloud out from
            # under the cursor. It is free to re-choose on mouse-up.
            side = self.chat_side
            ox, oy = chat_bubble._clamp_origin(
                chat_bubble.cloud_origin(pet_rect, (cw, ch), side, gap),
                (cw, ch), visible)
        side_changed = side != self.chat_side
        if side_changed:
            self.chat_side = side

        cur_ox, cur_oy = float(f.origin.x), float(f.origin.y)
        immediate = (snap or self._dragging or self._cloud_dragging or self._cloud_resizing
                     or self._reduce_motion() or not self.chat_window.isVisible())
        if immediate:
            self._chat_pos_spring = None
            if side_changed:
                self._chat_nub_target = None
            self._apply_chat_origin(ox, oy, cw=cw, ch=ch)
            if side_changed:
                self._layout_chat_field()
                self.chat_view.setNeedsDisplay_(True)
            return

        dist = math.hypot(ox - cur_ox, oy - cur_oy)
        spring = getattr(self, "_chat_pos_spring", None)
        if side_changed or spring is not None or dist > 4.0:
            if spring is None:
                self._chat_pos_spring = chat_bubble.PositionSpring(cur_ox, cur_oy, ox, oy)
            else:
                spring.retarget(ox, oy)
            if side_changed:
                self._chat_nub_target = None
                self._apply_chat_origin(cur_ox, cur_oy, cw=cw, ch=ch)
                self._layout_chat_field()
                self.chat_view.setNeedsDisplay_(True)
        else:
            self._apply_chat_origin(ox, oy, cw=cw, ch=ch)

    @objc.python_method
    def _build_tardis_transform(self, px, py, frame):
        t = Quartz.CATransform3DMakeTranslation(float(px), float(py), 0.0)
        t.m34 = chat_bubble.TARDIS_PERSPECTIVE_M34
        tx, ty = float(frame.get("tx", 0.0)), float(frame.get("ty", 0.0))
        if tx or ty:
            t = Quartz.CATransform3DTranslate(t, tx, ty, 0.0)
        deg = float(frame.get("deg", 0.0))
        if deg:
            rad = math.radians(deg)
            if frame.get("axis") == "y":
                t = Quartz.CATransform3DRotate(t, rad, 0.0, 1.0, 0.0)
            else:
                t = Quartz.CATransform3DRotate(t, rad, 1.0, 0.0, 0.0)
        t = Quartz.CATransform3DScale(t, float(frame["sx"]), float(frame["sy"]), 1.0)
        return Quartz.CATransform3DTranslate(t, -float(px), -float(py), 0.0)

    @objc.python_method
    def _ensure_tardis_portal_layer(self, width, height):
        view = getattr(self, "chat_view", None)
        if view is None or view.layer() is None:
            return None
        portal = getattr(self, "_tardis_portal_layer", None)
        if portal is None:
            portal = Quartz.CAGradientLayer.layer()
            portal.setZPosition_(50.0)
            portal.setOpacity_(0.0)
            portal.setHidden_(True)
            portal.setColors_([
                Quartz.CGColorCreateGenericRGB(0.25, 0.88, 0.94, 0.45),
                Quartz.CGColorCreateGenericRGB(0.08, 0.42, 0.84, 0.20),
                Quartz.CGColorCreateGenericRGB(0.04, 0.22, 0.52, 0.0),
            ])
            portal.setLocations_([0.0, 0.38, 1.0])
            view.layer().addSublayer_(portal)
            self._tardis_portal_layer = portal
        bx, by, bw, bh = glass.body_rect(width, height, self.chat_side)
        portal.setFrame_(Quartz.CGRectMake(bx, by, max(0.0, bw), max(0.0, bh)))
        portal.setCornerRadius_(float(getattr(self, "chat_radius", 16.0)))
        portal.setMasksToBounds_(True)
        # chat_view is flipped (y=0 top, y=1 bottom). Anchor glow at the doorway nub edge.
        if self.chat_side == "below":
            portal.setStartPoint_((0.5, 0.0))
            portal.setEndPoint_((0.5, 0.72))
        elif self.chat_side == "right":
            portal.setStartPoint_((0.0, 0.5))
            portal.setEndPoint_((0.72, 0.5))
        elif self.chat_side == "left":
            portal.setStartPoint_((1.0, 0.5))
            portal.setEndPoint_((0.28, 0.5))
        else:  # "above"
            portal.setStartPoint_((0.5, 1.0))
            portal.setEndPoint_((0.5, 0.28))
        return portal

    @objc.python_method
    def _clear_tardis_chat_layers(self):
        self._tardis_pet_fx = None
        view = getattr(self, "chat_view", None)
        if view is not None and view.layer() is not None:
            vlayer = view.layer()
            vlayer.removeAnimationForKey_(chat_bubble.TARDIS_CONTENT_OPEN_KEY)
            vlayer.removeAnimationForKey_(chat_bubble.TARDIS_CONTENT_CLOSE_KEY)
            vlayer.setOpacity_(1.0)
            vlayer.setTransform_(Quartz.CATransform3DIdentity)
        portal = getattr(self, "_tardis_portal_layer", None)
        if portal is not None:
            portal.removeAnimationForKey_(chat_bubble.TARDIS_PORTAL_KEY)
            portal.setOpacity_(0.0)
            portal.setHidden_(True)

    @objc.python_method
    def _animate_tardis_chat_layer(self, *, opening):
        """TARDIS-only 'bigger on the inside' doorway unfold & fold-back seal."""
        fx = getattr(self, "chat_fx", None)
        if fx is None or fx.layer() is None:
            return
        layer = fx.layer()
        size = fx.bounds().size
        pivot = chat_bubble.bubble_pivot(
            size.width, size.height, self.chat_side,
            target=getattr(self, "_chat_nub_target", (0.0, 0.0)))
        px, py = pivot

        frames = (chat_bubble.tardis_open_keyframes(self.chat_side)
                  if opening else chat_bubble.tardis_close_keyframes(self.chat_side))
        dur = chat_bubble.TARDIS_OPEN_S if opening else chat_bubble.TARDIS_CLOSE_S
        key = chat_bubble.CHAT_OPEN_KEY if opening else chat_bubble.CHAT_CLOSE_KEY
        curve_pts = (chat_bubble.TARDIS_OPEN_CURVE
                     if opening else chat_bubble.TARDIS_CLOSE_CURVE)
        seg_timing = cloud_controls.CAMediaTimingFunction.functionWithControlPoints____(*curve_pts)

        xforms = [NSValue.valueWithCATransform3D_(self._build_tardis_transform(px, py, f))
                  for f in frames]
        opacities = [f["opacity"] for f in frames]
        key_times = [f["t"] for f in frames]
        seg_timings = [seg_timing] * (len(frames) - 1)

        kf_xform = Quartz.CAKeyframeAnimation.animationWithKeyPath_("transform")
        kf_xform.setValues_(xforms)
        kf_xform.setKeyTimes_(key_times)
        kf_xform.setTimingFunctions_(seg_timings)
        kf_xform.setDuration_(dur)

        kf_fade = Quartz.CAKeyframeAnimation.animationWithKeyPath_("opacity")
        kf_fade.setValues_(opacities)
        kf_fade.setKeyTimes_(key_times)
        kf_fade.setTimingFunctions_(seg_timings)
        kf_fade.setDuration_(dur)

        group = cloud_controls.CAAnimationGroup.animation()
        group.setAnimations_([kf_fade, kf_xform])
        group.setDuration_(dur)
        if not opening:
            group.setFillMode_(cloud_controls.kCAFillModeForwards)
            group.setRemovedOnCompletion_(False)
        layer.addAnimation_forKey_(group, key)

        # Inner room reveal/recede stagger inside chat_view
        view = getattr(self, "chat_view", None)
        if view is not None and view.layer() is not None:
            vlayer = view.layer()
            vsize = view.bounds().size
            vcx, vcy = vsize.width * 0.5, vsize.height * 0.5
            inner_scale = 0.94 if opening else 0.93
            small_t = Quartz.CATransform3DMakeTranslation(vcx, vcy, 0.0)
            small_t = Quartz.CATransform3DScale(small_t, inner_scale, inner_scale, 1.0)
            small_t = Quartz.CATransform3DTranslate(small_t, -vcx, -vcy, 0.0)

            c_fade = cloud_controls.CABasicAnimation.animationWithKeyPath_("opacity")
            c_fade.setFromValue_(0.0 if opening else 1.0)
            c_fade.setToValue_(1.0 if opening else 0.12)
            c_xform = cloud_controls.CABasicAnimation.animationWithKeyPath_("transform")
            c_xform.setFromValue_(NSValue.valueWithCATransform3D_(
                small_t if opening else Quartz.CATransform3DIdentity))
            c_xform.setToValue_(NSValue.valueWithCATransform3D_(
                Quartz.CATransform3DIdentity if opening else small_t))

            c_group = cloud_controls.CAAnimationGroup.animation()
            c_group.setAnimations_([c_fade, c_xform])
            c_group.setTimingFunction_(seg_timing)
            if opening:
                c_group.setBeginTime_(cloud_controls.CACurrentMediaTime() + 0.045)
                c_group.setDuration_(max(0.10, dur - 0.045))
                c_group.setFillMode_(Quartz.kCAFillModeBackwards)
                vlayer.addAnimation_forKey_(c_group, chat_bubble.TARDIS_CONTENT_OPEN_KEY)
            else:
                c_group.setDuration_(dur * 0.72)
                c_group.setFillMode_(cloud_controls.kCAFillModeForwards)
                c_group.setRemovedOnCompletion_(False)
                vlayer.addAnimation_forKey_(c_group, chat_bubble.TARDIS_CONTENT_CLOSE_KEY)

        # Doorway dimensional light bloom across the threshold edge
        portal = self._ensure_tardis_portal_layer(size.width, size.height)
        if portal is not None:
            portal.setHidden_(False)
            p_anim = Quartz.CAKeyframeAnimation.animationWithKeyPath_("opacity")
            if opening:
                p_anim.setValues_([0.0, 0.55, 0.22, 0.0])
                p_anim.setKeyTimes_([0.0, 0.24, 0.62, 1.0])
            else:
                p_anim.setValues_([0.0, 0.48, 0.62, 0.0])
                p_anim.setKeyTimes_([0.0, 0.30, 0.74, 1.0])
            p_anim.setDuration_(dur)
            p_anim.setTimingFunction_(seg_timing)
            portal.addAnimation_forKey_(p_anim, chat_bubble.TARDIS_PORTAL_KEY)

        self._tardis_pet_fx = {
            "opening": bool(opening),
            "started_at": time.time(),
            "duration": dur,
        }
        if hasattr(self, "pet_view") and self.pet_view is not None:
            self.pet_view.setNeedsDisplay_(True)

    @objc.python_method
    def _animate_chat_layer(self, *, opening):
        """Origin-aware scale + opacity materialization anchored at Ayra's pointer."""
        fx = getattr(self, "chat_fx", None)
        if fx is None or fx.layer() is None:
            return
        layer = fx.layer()
        layer.removeAnimationForKey_(chat_bubble.CHAT_OPEN_KEY)
        layer.removeAnimationForKey_(chat_bubble.CHAT_CLOSE_KEY)
        self._clear_tardis_chat_layers()
        timing = cloud_controls.CAMediaTimingFunction.functionWithControlPoints____(
            *chat_bubble.EASE_OUT)
        dur = chat_bubble.BUBBLE_OPEN_S if opening else chat_bubble.BUBBLE_CLOSE_S
        key = chat_bubble.CHAT_OPEN_KEY if opening else chat_bubble.CHAT_CLOSE_KEY
        layer.setOpacity_(1.0)
        layer.setTransform_(Quartz.CATransform3DIdentity)

        if not self._reduce_motion() and chat_bubble.is_tardis_skin(getattr(self, "_skin", "")):
            self._animate_tardis_chat_layer(opening=opening)
            return

        fade = cloud_controls.CABasicAnimation.animationWithKeyPath_("opacity")
        fade.setFromValue_(0.0 if opening else 1.0)
        fade.setToValue_(1.0 if opening else 0.0)
        fade.setDuration_(dur)

        if self._reduce_motion():
            fade.setTimingFunction_(timing)
            if not opening:
                fade.setFillMode_(cloud_controls.kCAFillModeForwards)
                fade.setRemovedOnCompletion_(False)
            layer.addAnimation_forKey_(fade, key)
            return

        size = fx.bounds().size
        pivot = chat_bubble.bubble_pivot(
            size.width, size.height, self.chat_side,
            target=getattr(self, "_chat_nub_target", (0.0, 0.0)))
        scale_val = (chat_bubble.BUBBLE_OPEN_SCALE
                     if opening else chat_bubble.BUBBLE_CLOSE_SCALE)
        px, py = pivot
        anchored = Quartz.CATransform3DMakeTranslation(px, py, 0.0)
        anchored = Quartz.CATransform3DScale(anchored, scale_val, scale_val, 1.0)
        anchored = Quartz.CATransform3DTranslate(anchored, -px, -py, 0.0)

        scale_anim = cloud_controls.CABasicAnimation.animationWithKeyPath_("transform")
        scale_anim.setFromValue_(NSValue.valueWithCATransform3D_(
            anchored if opening else Quartz.CATransform3DIdentity))
        scale_anim.setToValue_(NSValue.valueWithCATransform3D_(
            Quartz.CATransform3DIdentity if opening else anchored))
        scale_anim.setDuration_(dur)

        group = cloud_controls.CAAnimationGroup.animation()
        group.setAnimations_([fade, scale_anim])
        group.setDuration_(dur)
        group.setTimingFunction_(timing)
        if not opening:
            group.setFillMode_(cloud_controls.kCAFillModeForwards)
            group.setRemovedOnCompletion_(False)
        layer.addAnimation_forKey_(group, key)

    @objc.python_method
    def _finish_close_chat(self):
        self._chat_close_at = None
        self._clear_tardis_chat_layers()
        fx = getattr(self, "chat_fx", None)
        if fx is not None and fx.layer() is not None:
            layer = fx.layer()
            layer.removeAnimationForKey_(chat_bubble.CHAT_OPEN_KEY)
            layer.removeAnimationForKey_(chat_bubble.CHAT_CLOSE_KEY)
            layer.setOpacity_(1.0)
            layer.setTransform_(Quartz.CATransform3DIdentity)
        self.chat_window.orderOut_(None)

    @objc.python_method
    def _tick_chat_close(self, now):
        deadline = getattr(self, "_chat_close_at", None)
        if deadline is not None and not self.chat_open and now >= deadline:
            self._finish_close_chat()

    @objc.python_method
    def open_chat(self, *, focus=True):
        if getattr(self, "pet_hidden", False) or getattr(self, "snoozed_until", 0.0):
            return
        # A settled turn reopens already folded — the fold is where it belongs
        # after being answered; hovering is what brings the process back.
        if self.chat_settled:
            self.chat_shows_settled = True
        self._chat_close_at = None
        self.chat_open = True
        self._chat_follow_tail = True
        self._scroll_manual = False
        self._wake_tick()
        try:
            self._scroll_last_set = float(self.chat_scroll.contentView().bounds().origin.y)
        except Exception:
            self._scroll_last_set = 0.0
        self._sync_thought_strip(motion=False)   # opened mid-thought: show it as it is
        self.resize_chat()
        self.place_chat(snap=True)
        self._anchor_transcript()
        self.chat_window.orderFrontRegardless()
        if focus:
            self.chat_window.makeKeyAndOrderFront_(None)
            self.chat_window.makeFirstResponder_(self.chat_field)
        self._animate_chat_layer(opening=True)
        self.chat_view.setNeedsDisplay_(True)
        voice = getattr(self, "voice", None)
        if focus and voice is not None and voice.enabled():
            # The cloud opens a moment before the mic is clicked: enough for the
            # recognizer to load, so the first word is not the slow one.
            voice.prewarm()

    @objc.python_method
    def close_chat(self, *, immediate=False):
        self.chat_open = False
        self._chat_follow_tail = False
        self.chat_state.closed()
        self._chat_tween = None
        self._chat_tween_mode = None
        self._growth = None
        self._scroll_spring = None
        self._live_scroll_until = 0.0
        self._chat_pos_spring = None
        if immediate or not self.chat_window.isVisible():
            self._finish_close_chat()
            return
        self._chat_close_at = time.time() + chat_bubble.bubble_close_duration(
            getattr(self, "_skin", ""), reduce_motion=self._reduce_motion())
        self._wake_tick()
        self._animate_chat_layer(opening=False)

    @objc.python_method
    def toggle_chat(self):
        if self.chat_open:
            self.close_chat()
        else:
            self.open_chat()

    # Esc and prompt-history arrows arrive here from the chat field editor.
    # Everything else remains AppKit's own text navigation.
    def control_textView_doCommandBySelector_(self, control, text_view, selector):
        selector = selector.decode() if isinstance(selector, bytes) else str(selector)
        if selector == "cancelOperation:":
            return self.handle_escape()
        if selector not in ("moveUp:", "moveDown:") or not self._plain_arrow_key():
            return False
        navigating = self.prompt_history.navigating
        current = str(self.chat_field.stringValue())
        if selector == "moveUp:":
            # Up in a freely edited multiline prompt still moves the caret.
            if "\n" in current and not navigating:
                return False
            return self._recall_prompt(text_view, self.prompt_history.previous(current))
        if not navigating:
            return False
        return self._recall_prompt(text_view, self.prompt_history.next())

    @objc.python_method
    def _plain_arrow_key(self):
        """Shift/Option/Command/Ctrl arrows keep their standard macOS meaning."""
        event = NSApplication.sharedApplication().currentEvent()
        if event is None:
            return True
        modified = (NSEventModifierFlagShift | NSEventModifierFlagOption
                    | NSEventModifierFlagCommand | NSEventModifierFlagControl)
        return not (event.modifierFlags() & modified)

    @objc.python_method
    def _recall_prompt(self, text_view, text):
        if text is None:
            return False
        self._setting_prompt_history = True
        try:
            self.chat_field.setStringValue_(text)
            if text_view is not None:
                text_view.setString_(text)
                # NSString uses UTF-16: Python's len() splits an emoji's surrogate pair.
                end = text_view.string().length()
                text_view.setSelectedRange_((end, 0))
                text_view.scrollRangeToVisible_((end, 0))
        finally:
            self._setting_prompt_history = False
        # setStringValue_ does not reliably emit the delegate notification.
        self._prompt_text_did_change()
        return True

    @objc.python_method
    def handle_escape(self):
        """Esc in the chat cloud: stop a running voice exchange or agent turn,
        otherwise close the cloud. True when Esc was used, so nothing else acts
        on it as well."""
        voice = getattr(self, "voice", None)
        if voice is not None and voice.active():
            # Esc is Stop for the whole voice exchange: capture, playback, and
            # the agent turn a spoken prompt may have started. The session dies
            # with it, so a late transcript cannot send anything afterwards.
            voice.stop("stopped with Esc")
            self.stopAgent_(None)
            if self._turn_running():
                self._stopping = True
                self._set_chat_placeholder(chat_bubble.STOPPING_PLACEHOLDER)
            elif self.chat_open:
                self._set_chat_placeholder(chat_bubble.CHAT_PLACEHOLDER)
            return True
        action = chat_bubble.escape_action(self._turn_running(), self.chat_open)
        if action == "stop":
            self.stopAgent_(None)
            # The transcript belongs to the agent thread until the turn ends,
            # so the instant acknowledgement goes into the field's hint instead.
            self._stopping = True
            self._set_chat_placeholder(chat_bubble.STOPPING_PLACEHOLDER)
            return True
        if action == "close":
            self.close_chat()
            return True
        return False

    @objc.python_method
    def _on_key_down(self, event):
        """The local key monitor. Returning None swallows the event."""
        try:
            if (event.keyCode() == chat_bubble.ESC_KEY_CODE
                    and event.window() == self.chat_window and self.handle_escape()):
                return None
        except Exception as exc:          # never let a key handler take the app down
            print(f"[ayra-pet] Esc handler failed: {exc}", flush=True)
        return event

    @objc.python_method
    def _turn_running(self):
        return self._agent_thread is not None and self._agent_thread.is_alive()

    @objc.python_method
    def _apply_chat_skin_theme(self):
        """Sync chat input, placeholder, transcript, thought strip, mic chip, and
        toolbar controls with skin-specific overrides (e.g. Hello Kitty white/pink)."""
        text_rgb = skins.chat_text_rgb_override(getattr(self, "_skin", None))
        input_rgb = text_rgb if text_rgb is not None else transcript_view.PROMPT_BLUE
        input_colour = NSColor.colorWithSRGBRed_green_blue_alpha_(*input_rgb, 1.0)
        if getattr(self, "chat_field", None) is not None:
            self.chat_field.setTextColor_(input_colour)
            editor = self.chat_field.currentEditor()
            if editor is not None:
                editor.setTextColor_(input_colour)
                editor.setInsertionPointColor_(input_colour)
            self._set_chat_placeholder(
                getattr(self, "_chat_placeholder_text", chat_bubble.CHAT_PLACEHOLDER))
        if getattr(self, "thought_strip", None) is not None:
            self.thought_strip.set_text_rgb(text_rgb)
        if getattr(self, "chat_doc", None) is not None:
            self.chat_doc.apply_selection_theme()
            self.chat_doc.refresh()
            self.chat_doc.setNeedsDisplay_(True)
        if getattr(self, "chat_view", None) is not None:
            self.chat_view.setNeedsDisplay_(True)
        self._refresh_cloud_controls()

    @objc.python_method
    def _set_chat_placeholder(self, text):
        self._chat_placeholder_text = text
        text_rgb = skins.chat_text_rgb_override(getattr(self, "_skin", None))
        if text_rgb is not None:
            colour = NSColor.colorWithSRGBRed_green_blue_alpha_(*text_rgb, 0.62)
        else:
            colour = NSColor.colorWithSRGBRed_green_blue_alpha_(0.94, 0.90, 0.82, 0.4)
        self.chat_field.setPlaceholderAttributedString_(
            NSAttributedString.alloc().initWithString_attributes_(
                text,
                {NSForegroundColorAttributeName: colour,
                 NSFontAttributeName: NSFont.monospacedSystemFontOfSize_weight_(11, 0)}))

    # ---------- transcript plumbing ----------
    @objc.python_method
    def mark_transcript_dirty(self):
        """Called from the agent thread on every streamed token and every tool
        state change. Deliberately just a flag — tick_ does the repaint."""
        self._transcript_dirty = True

    @objc.python_method
    def _shows_process(self):
        return bool(self.cfg.get("chat", "show_process", default=False))

    @property
    def chat_visible_events(self):
        """Events currently shown by the transcript view."""
        local = self.transcript.events
        if not self._shows_process():
            local = tx.answers(local, running=self._answer_pending)
        local = tx.visible_when_settled(local,
                                        collapsed=self.chat_shows_settled,
                                        hovering=(self.chat_hovering
                                                  or self._voice_session_open()),
                                        prompt_chars=self._prompt_clip_chars())
        docked = getattr(self, "_docked_row", None)
        if docked is not None:
            local = [event for event in local if event is not docked]
        if getattr(self, "_exchange_focus", False) and not self._voice_session_open():
            local = tx.current_exchange(local)
        return local

    @objc.python_method
    def refresh_transcript(self):
        """Re-measure, re-lay-out and repaint the cloud. Main thread only."""
        if not self.chat_open:
            return
        self._sync_thought_strip()
        if (self._exchange_focus and self._turn_typed and not self._shows_process()
                and not getattr(self, "_pi_progress_opened", False)):
            # The answer filter already removed the process rows. A second
            # hover fold would animate to an obsolete, clipped measurement.
            self.chat_shows_settled = False
            self._chat_tween = self._chat_tween_mode = None
            self.resize_chat()
            self.place_chat()
            self.chat_doc.setNeedsDisplay_(True)
            self.chat_view.setNeedsDisplay_(True)
            self._anchor_transcript()
            return
        if self._chat_tween is not None:
            decision = tx.settle_transition(
                self.transcript.events,
                settled=self.chat_settled,
                hovering=(self.chat_hovering or self._voice_session_open()),
                shows_settled=self.chat_shows_settled,
                prompt_chars=self._prompt_clip_chars())
            if decision is not None and decision[0] != self._chat_tween_mode:
                mode, filtered = decision
                if mode == "expand":
                    self.chat_shows_settled = False
                    target = self._chat_target_height()
                else:
                    target = self._chat_target_height(filtered)
                self._chat_tween.retarget(target, mode=mode)
                self._chat_tween_mode = mode
            self.chat_doc.setNeedsDisplay_(True)
            self.chat_view.setNeedsDisplay_(True)
            return
        decision = tx.settle_transition(self.transcript.events,
                                        settled=self.chat_settled,
                                        hovering=(self.chat_hovering
                                                  or self._voice_session_open()),
                                        shows_settled=self.chat_shows_settled,
                                        prompt_chars=self._prompt_clip_chars())
        if decision is not None:
            mode, filtered = decision
            if mode == "collapse":
                target = self._chat_target_height(filtered)
                self._start_tween(target, "collapse")
            else:
                self.chat_shows_settled = False
                target = self._chat_target_height()
                self._start_tween(target, "expand")
            self.chat_doc.setNeedsDisplay_(True)
            self.chat_view.setNeedsDisplay_(True)
            return
        self.resize_chat()
        self.place_chat()
        self.chat_doc.setNeedsDisplay_(True)
        self.chat_view.setNeedsDisplay_(True)
        self._anchor_transcript()

    @objc.python_method
    def _sync_thought_strip(self, motion=True):
        """Sync the docked reasoning strip from the transcript."""
        strip = getattr(self, "thought_strip", None)
        if strip is None:
            return
        motion = motion and not self._reduce_motion()
        shown = (thought_strip.stream(self.transcript.events, self._turn_running())
                 if self._shows_process() else None)
        if shown is None:
            self._docked_row = None
            strip.retire(motion)
            return
        self._docked_row = shown.row if shown.live else None
        strip.show(shown.text, shown.live, self._chat_body_width(), motion)

    @objc.python_method
    def _tick_thought_strip(self):
        strip = getattr(self, "thought_strip", None)
        if strip is not None and strip.docked() and not self._turn_running():
            self._sync_thought_strip(motion=self.chat_open)
            self.mark_transcript_dirty()

    @objc.python_method
    def _reduce_motion(self):
        return NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion()

    @objc.python_method
    def _start_tween(self, target, mode):
        """Begin the fold/open motion from the current height to `target`.

        Reduce Motion or a zero-distance target lands instantly instead. The
        endpoint state is applied here for the instant paths; the tween path
        applies it in _tick_chat_tween when the motion finishes."""
        self._growth = None                  # the fold owns the layout while it runs
        if mode == "collapse" and (self._reduce_motion()
                                   or abs(self.chat_window.frame().size.height
                                          - target) < 0.5):
            self.chat_shows_settled = True
            self.resize_chat()
            self.place_chat()
            self._anchor_transcript()
            return
        if mode == "expand" and self._reduce_motion():
            self.resize_chat()
            self.place_chat()
            self._anchor_transcript()
            return
        f = self.chat_window.frame()
        start = f.size.height
        if abs(start - target) < 0.5:
            if mode == "collapse":
                self.chat_shows_settled = True
            self.resize_chat()
            self.place_chat()
            return
        self._chat_tween = chat_bubble.HeightTween(start, target, mode=mode)
        self._chat_tween_mode = mode

    @objc.python_method
    def _tick_chat_tween(self, now):
        """One frame of the fold/open motion, driven by tick_ on the main
        thread. Bottom-pinned throughout so the final reply stays anchored
        while the glass moves: collapsing slides the top edge down over the
        process rows, expanding reveals them above the reply."""
        if self._chat_tween is None:
            return
        if not self.chat_open:
            self._chat_tween = None
            self._chat_tween_mode = None
            return
        tween = self._chat_tween
        f = self.chat_window.frame()
        value = tween.value(now)
        if abs(f.size.height - value) >= 0.25:
            self.chat_window.setContentSize_(NSMakeSize(f.size.width, value))
            glass.apply_shape(self.chat_fx, f.size.width, value,
                              self.chat_side, self.chat_radius,
                              target=getattr(self, "_chat_nub_target", (0.0, 0.0)))
            self._layout_chat_field()
            self.place_chat()
            self._anchor_transcript()
            self.chat_view.setNeedsDisplay_(True)
            self.chat_doc.setNeedsDisplay_(True)
        if tween.finished(now):
            self._chat_tween = None
            if self._chat_tween_mode == "collapse":
                self.chat_shows_settled = True
            self._chat_tween_mode = None
            self.resize_chat()               # land exactly on the measured target
            self.place_chat()
            self._anchor_transcript()
            self.chat_view.setNeedsDisplay_(True)
            self.chat_doc.setNeedsDisplay_(True)

    @objc.python_method
    def finish_chat_turn(self):
        """The agent thread says the turn is over. If it ended in a real reply,
        mark the bubble settled — the fold itself happens on the main thread in
        refresh_transcript once it notices."""
        self._answer_pending = False
        events = self.transcript.events
        self._live_scroll_until = time.time() + 3.5
        if tx.visible_when_settled(events, collapsed=True, hovering=False,
                                   prompt_chars=self._prompt_clip_chars()) != events:
            self.chat_settled = True
        self.mark_transcript_dirty()

    @objc.python_method
    def _restore_conversation(self):
        """The last run's conversation, back in the cloud and in the model's view
        (2026-10-14). What a restart interrupted is closed first."""
        events = conversation_store.settle(conversation_store.load())
        self.prompt_history = PromptHistory.from_events(events)
        if events:
            self.transcript.restore(events)
            self.finish_chat_turn()           # fold it the way a finished turn folds
            print(f"[ayra-pet] conversation restored: {len(events)} rows", flush=True)
        self._conversation_signature = conversation_store.signature(self.transcript.events)

    @objc.python_method
    def _autosave_conversation(self, now, force=False):
        """Keep the conversation on disk for the next start: at once when a turn
        has ended, otherwise at most every CONVERSATION_AUTOSAVE_SEC and only when
        something changed — never mid-turn. There is no SIGTERM handler, so a
        restart saves nothing on its way out."""
        thread = self._agent_thread
        if thread is not None and thread.is_alive():
            self._conversation_turn_open = True
            return False
        ended, self._conversation_turn_open = self._conversation_turn_open, False
        signature = conversation_store.signature(self.transcript.events)
        if not force:
            if signature == self._conversation_signature:
                return False
            if not ended and now - self._conversation_saved_at < CONVERSATION_AUTOSAVE_SEC:
                return False
        try:
            conversation_store.save(self.transcript.events)
        except Exception as exc:
            print(f"[ayra-pet] conversation not saved: {exc}", flush=True)
            return False
        self._conversation_signature = signature
        self._conversation_saved_at = now
        return True

    # ---------- hover ----------
    # ChatBubbleView's tracking area routes these here.
    def mouseEntered_(self, event):
        if self.chat_settled:
            self.chat_hovering = True
            self.mark_transcript_dirty()

    def mouseExited_(self, event):
        if self.chat_settled:
            self.chat_hovering = False
            self.mark_transcript_dirty()

    @objc.python_method
    def _transcript_pinned(self):
        """Whether the view is following the tail.

        Kept for the readers that still ask, but the anchor policy no longer
        switches on it: since 2026-09-23 the cloud holds the TOP of a long
        answer and only a manual scroll moves it (see _anchor_transcript).
        """
        try:
            bounds = self.chat_scroll.contentView().bounds()
            doc_h = self.chat_doc.frame().size.height
        except Exception:
            return True
        return (bounds.origin.y + bounds.size.height) >= doc_h - 12

    @objc.python_method
    def _update_scroll_fade(self):
        """Feather the top and bottom edges of the transcript when overflowing."""
        mask = getattr(self, "_scroll_mask", None)
        scroll = getattr(self, "chat_scroll", None)
        if mask is None or scroll is None:
            return
        try:
            bounds = scroll.bounds().size
            w, h = float(bounds.width), float(bounds.height)
            if w <= 0.0 or h <= 0.0:
                return
            clip = scroll.contentView().bounds()
            doc_h = float(self.chat_doc.frame().size.height)
            cur_y = float(clip.origin.y)
            vis_h = float(clip.size.height)
        except Exception:
            return
        top_overflow = cur_y > 2.0
        bottom_overflow = (cur_y + vis_h) < (doc_h - 2.0)
        sig = (round(w, 1), round(h, 1), top_overflow, bottom_overflow)
        if sig == getattr(self, "_scroll_mask_sig", None):
            return
        self._scroll_mask_sig = sig
        stops = chat_bubble.scroll_fade_stops(h, top_overflow, bottom_overflow)
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        mask.setFrame_(((0.0, 0.0), (w, h)))
        mask.setColors_([NSColor.colorWithWhite_alpha_(0.0, alpha).CGColor()
                         for alpha, _ in stops])
        mask.setLocations_([loc for _, loc in stops])
        mask.setStartPoint_((0.5, 0.0))
        mask.setEndPoint_((0.5, 1.0))
        Quartz.CATransaction.commit()

    @objc.python_method
    def _is_live_scrolling(self, now=None):
        now = time.time() if now is None else float(now)
        return bool(self._turn_running() or self._voice_session_open()
                    or now < getattr(self, "_live_scroll_until", 0.0))

    @objc.python_method
    def _desired_scroll_offset(self):
        doc_h = float(self.chat_doc.frame().size.height)
        vis_h = float(self.chat_scroll.contentView().bounds().size.height)
        tail = max(0.0, doc_h - vis_h)
        if (getattr(self, "_exchange_focus", False) and self._turn_typed
                and not self._answer_pending and not self._shows_process()):
            return self._newest_exchange_top()
        if self._turn_running() or time.time() < getattr(self, "_live_scroll_until", 0.0):
            return max(self._newest_exchange_top(), tail) if self._voice_session_open() else tail
        if self._voice_session_open():
            return self._newest_exchange_top()
        if getattr(self, "_chat_follow_tail", False):
            return tail
        return 0.0

    @objc.python_method
    def _note_transcript_scroll(self):
        """A real scroll gesture over the transcript owns the reading position."""
        self._scroll_manual = True
        self._scroll_spring = None

    @objc.python_method
    def _tick_chat_scroll(self, now):
        """Advance the live transcript scroll spring at 60+ fps."""
        spring = getattr(self, "_scroll_spring", None)
        if spring is None:
            return
        if not self.chat_open:
            self._scroll_spring = None
            return
        try:
            clip = self.chat_scroll.contentView().bounds()
            current = float(clip.origin.y)
            vis_h = float(clip.size.height)
            doc_h = float(self.chat_doc.frame().size.height)
        except Exception:
            self._scroll_spring = None
            return
        if getattr(self, "_scroll_manual", False):
            # A real scroll gesture owns the position; AppKit layout drift does not.
            self._scroll_spring = None
            self._update_scroll_fade()
            return
        y = max(0.0, min(spring.step(now), max(0.0, doc_h - vis_h)))
        self.chat_doc.scrollPoint_(NSMakePoint(0.0, y))
        self._scroll_last_set = y
        if spring.finished():
            self._scroll_spring = None
        self._update_scroll_fade()

    @objc.python_method
    def _anchor_transcript(self):
        """Track the live stream smoothly at 60fps while thinking/talking, open
        an idle cloud at its newest row, and never fight manual scrolling."""
        try:
            current = float(self.chat_scroll.contentView().bounds().origin.y)
        except Exception:
            return
        if self._cloud_resizing:
            # AppKit relays out the clip and document while the width changes;
            # its automatic bounds adjustment is not a manual scroll. Restore
            # the intent captured on mouse-down against the NEW document height.
            try:
                doc_h = float(self.chat_doc.frame().size.height)
                vis_h = float(self.chat_scroll.contentView().bounds().size.height)
            except Exception:
                return
            wanted = chat_bubble.resize_scroll_offset(
                getattr(self, "_resize_reading_offset", current),
                getattr(self, "_resize_follow_tail", True), doc_h, vis_h)
            self._scroll_spring = None
            if abs(wanted - current) >= 0.25:
                self.chat_doc.scrollPoint_(NSMakePoint(0.0, wanted))
            self._scroll_last_set = wanted
            self._update_scroll_fade()
            return
        desired = self._desired_scroll_offset()
        if getattr(self, "_scroll_manual", False):
            if abs(current - desired) <= 8.0:
                # The reader returned to the live tail: resume following it.
                self._scroll_manual = False
                self._scroll_last_set = current
            else:
                # Only a real scroll gesture suspends automatic anchoring.
                self._scroll_spring = None
                self._update_scroll_fade()
                return
        wanted = desired
        if abs(wanted - current) < 0.5:
            if self._scroll_spring is not None:
                self._scroll_spring.retarget(wanted)
            self._update_scroll_fade()
            return
        if self._is_live_scrolling() and not self._reduce_motion():
            spring = getattr(self, "_scroll_spring", None)
            if spring is None:
                self._scroll_spring = chat_bubble.ScrollSpring(current, wanted)
            else:
                spring.retarget(wanted)
        else:
            self._scroll_spring = None
            self.chat_doc.scrollPoint_(NSMakePoint(0.0, wanted))
            self._scroll_last_set = wanted
        self._update_scroll_fade()

    @objc.python_method
    def _newest_exchange_top(self):
        """Hold the start of the newest exchange in view while talking."""
        events = list(self.chat_visible_events)
        users = [index for index, event in enumerate(events) if event.get("kind") == "user"]
        if not users or users[-1] == 0:
            return 0.0
        try:
            width = float(self.chat_doc.frame().size.width)
            newest = events[users[-1]]
            key = (users[-1], newest.get("ts"), newest.get("text"),
                   round(width), tuple(sorted(self.expanded_rows)))
            cached = getattr(self, "_exchange_top_cache", None)
            if cached is not None and cached[0] == key:
                top = cached[1]
            else:
                top = (self.chat_doc.content_height_for(events[:users[-1]], width)
                       - transcript_view.PAD)
                self._exchange_top_cache = (key, top)
            return chat_bubble.exchange_anchor(
                top, self.chat_doc.frame().size.height,
                self.chat_scroll.contentView().bounds().size.height)
        except Exception:
            return 0.0

    @objc.python_method
    def toggle_row(self, index):
        self.expanded_rows.symmetric_difference_update({index})
        self.refresh_transcript()

    @objc.python_method
    def answer_tool_approval(self, call_id, approved):
        """Run / Skip clicked in the bubble — releases the waiting agent thread."""
        self._approval_result[call_id] = bool(approved)
        gate = self._approval_gates.pop(call_id, None)
        if gate is not None:
            gate.set()
        voice = getattr(self, "voice", None)
        if voice is not None:
            voice.approval_resolved()

    @objc.python_method
    def _ask_approval(self, event):
        """Block the agent thread until Run / Skip is answered."""
        call_id = event["call_id"]
        gate = threading.Event()
        self._approval_gates[call_id] = gate
        self.mark_transcript_dirty()
        if not gate.wait(timeout=300):
            self._approval_gates.pop(call_id, None)
            return False
        return self._approval_result.pop(call_id, False)

    @objc.python_method
    def _ask_approval_window(self, event, seconds):
        """Let a spoken action proceed unless Skip lands inside `seconds`.

        `auto` mode's gate for speech-recognised writes: the row shows the
        exact text, and the answer defaults to *proceed* on timeout — the
        opposite of _ask_approval, where an unanswered row means no.
        """
        call_id = event["call_id"]
        gate = threading.Event()
        self._approval_gates[call_id] = gate
        self.mark_transcript_dirty()
        if not gate.wait(timeout=max(0.0, float(seconds))):
            self._approval_gates.pop(call_id, None)
            self._approval_result.pop(call_id, None)
            return True                       # nobody objected in time
        return self._approval_result.pop(call_id, False)

    # ---------- attachments ----------
    # The paste-and-drop half of the bubble: files land in ~/.ayra/pet-attachments,
    # show as chips under the input, and go out with the next message.

    def windowWillReturnFieldEditor_toObject_(self, window, client):
        """Give the chat window a paste-aware field editor, so Cmd+V with a file
        or an image in the pasteboard attaches it instead of pasting text.
        Every other window keeps AppKit's default editor untouched."""
        editor = getattr(self, "_chat_field_editor", None)
        if editor is None:
            editor = chat_bubble.PasteFieldEditor.alloc().init()
            editor.setFieldEditor_(True)
            editor.setRichText_(False)
            editor.setHorizontallyResizable_(False)
            editor.setVerticallyResizable_(False)
            editor.setDrawsBackground_(False)
            editor.chat_controller = self
            self._chat_field_editor = editor
        return editor

    @objc.python_method
    def paste_attachments_if_any(self):
        """Consume a paste that carries files or an image; a text paste is left
        to the field editor. Returns True when the paste was consumed."""
        paths, image = chat_bubble.read_pasteboard_attachments()
        if not paths and image is None:
            return False
        self._ingest(paths, image)
        return True

    @objc.python_method
    def attach_file_urls(self, paths):
        """The drag-and-drop entry point: copy every dropped file into the
        attachment directory and show it as a chip."""
        self._ingest([str(p) for p in paths], None)

    @objc.python_method
    def _ingest(self, paths, image):
        """paths/`image` -> attachment dicts, copied into the attachment
        directory. Failures become error rows rather than silent drops."""
        for path in paths or ():
            try:
                self._add_pending(attachments.import_file(path))
            except Exception as exc:
                self.transcript.add_error(f"Could not attach {path}: {exc}")
        if image is not None:
            try:
                self._add_pending(attachments.save_image_bytes(image[1], image[0]))
            except Exception as exc:
                self.transcript.add_error(f"Could not attach pasted image: {exc}")
        self.refresh_transcript()
        self.chat_view.setNeedsDisplay_(True)

    @objc.python_method
    def _add_pending(self, att):
        self.pending_attachments.append(att)
        if att["kind"] == "image":
            image = NSImage.alloc().initWithContentsOfFile_(att["path"])
            if image is not None:
                self.pending_thumbs[att["path"]] = image

    @objc.python_method
    def remove_pending_attachment(self, index):
        """Right-click on a chip drops that attachment again."""
        if 0 <= index < len(self.pending_attachments):
            att = self.pending_attachments.pop(index)
            self.pending_thumbs.pop(att["path"], None)
        self.refresh_transcript()
        self.chat_view.setNeedsDisplay_(True)

    # ---------- chat send ----------
    def sendChat_(self, sender):
        text = str(self.chat_field.stringValue()).strip()
        pending = list(self.pending_attachments)
        if not text and not pending:
            return
        if self._agent_thread is not None and self._agent_thread.is_alive():
            return
        self._turn_typed = self._turn_source != "voice"
        if self._turn_typed:
            self.prompt_history.record(text)
        else:
            self.prompt_history.reset()
        self.pending_attachments = []
        self.pending_thumbs = {}
        self.chat_field.setStringValue_("")
        user_event = self.transcript.add_user(text, attachments=pending)
        user_event["source"] = self._turn_source
        self._exchange_focus = True
        self._answer_pending = True
        self._size_by_hand = False
        self.chat_settled = False
        self.chat_shows_settled = False
        self._chat_tween = None
        self._chat_tween_mode = None
        self._live_scroll_until = time.time() + 3.5
        self._scroll_manual = False
        try:
            self._scroll_last_set = float(self.chat_scroll.contentView().bounds().origin.y)
        except Exception:
            self._scroll_last_set = 0.0
        # Only the actual field submission is a command. Tool output, generated
        # messages, scheduled prompts and attachments cannot create reminders.
        self._reminder_request = text if not pending else ""
        self.chat_state.sent()
        self.refresh_transcript()
        self._anchor_transcript()
        self._agent_cancel.clear()
        self._wake_tick()
        self._agent_thread = threading.Thread(target=self._run_agent, daemon=True)
        self._agent_thread.start()

    @objc.python_method
    def _run_agent(self):
        try:
            direct = self._reminders.handle(getattr(self, "_reminder_request", ""))
            if direct is None:
                self._run_local()
            else:
                self.transcript.append_delta("reply", direct)
                self.transcript.finish("reply")
        finally:
            self.chat_state.replied()
            self.finish_chat_turn()
            self._voice_turn_finished()

    @objc.python_method
    def _run_local(self):
        agent_runner.run_local_turn(
            self.transcript, self.cfg.data,
            workspace=self._chat_workspace if self._turn_typed else None,
            mode=self.agent_mode, ask=self._ask_approval,
            on_change=self.mark_transcript_dirty,
            is_cancelled=self._agent_cancel.is_set)

    @objc.python_method
    def _agent_busy(self):
        thread = self._agent_thread
        return thread is not None and thread.is_alive()

    @objc.python_method
    def _deliver_reminders(self, now):
        """Alert on time even while busy, snoozed or hidden. Only appending
        to the conversation has to wait for the end of a streaming turn."""
        if now >= self._reminders.next_due:
            try:
                due = self._reminders.due(now)
            except Exception as error:
                self._reminders.next_due = now + 5
                print(f"[ayra-pet] reminder retry ({type(error).__name__})", flush=True)
                return
            fallback = [item for item in due if not item.native]
            self._reminder_notes.extend(due)
            if fallback:
                mac_reminders.chime()
                for item in fallback:
                    notify_user(item.title, item.body)
        if not self._reminder_notes or self._agent_busy():
            return
        notes, self._reminder_notes = self._reminder_notes, []
        for item in notes:
            label = "Erinnerung" if item.german else "Reminder"
            self.transcript.add_note(f"{label} · {item.body}")
        self.mark_transcript_dirty()
        self.chat_state.replied()
        if not self.chat_open and any(not item.native for item in notes):
            self.open_chat(focus=False)

    @objc.python_method
    def _queue_task_note(self, title, status, report):
        with self._task_notes_lock:
            self._task_notes.append((title, status, report))

    @objc.python_method
    def _flush_task_notes(self):
        if not self._task_notes or self._agent_busy():
            return False
        with self._task_notes_lock:
            notes, self._task_notes = self._task_notes, []
        for title, status, report in notes:
            self.transcript.add_note(task_runner.note_text(title, status, report))
            notify_user(f"Ayra — {title}", report or "(no report)")
        self.mark_transcript_dirty()
        self.chat_state.replied()
        return True

    # ---------- voice mode ----------
    # The voice controller owns the session; these are the seams it uses — the
    # existing chat send path, the transcript, the Run/Skip row, and a queue
    # that carries worker results onto the main thread.
    @objc.python_method
    def voice_settings(self):
        """The `voice` block, with the shipped defaults merged underneath."""
        voice = dict(settings_ui.DEFAULTS.get("voice", {}))
        current = self.cfg.data.get("voice")
        if isinstance(current, dict):
            voice.update(current)
        return voice

    @property
    def voice_chip_visible(self):
        """The mic control exists exactly while voice mode is switched on."""
        return bool(self.voice_settings().get("enabled"))

    @property
    def voice_chip_state(self):
        voice = getattr(self, "voice", None)
        return voice.state if voice is not None else "off"

    @objc.python_method
    def voice_chip_click(self):
        """A click on the mic control: start listening, or stop everything."""
        voice = getattr(self, "voice", None)
        if voice is not None:
            cancelling_turn = voice.active() and voice.state == voice_session.THINKING
            voice.toggle()
            if cancelling_turn:
                self.stopAgent_(None)
        self.chat_view.setNeedsDisplay_(True)

    @objc.python_method
    def voice_chip_right_click(self):
        """Right-click on the control is Stop — capture, playback and all."""
        voice = getattr(self, "voice", None)
        if voice is not None:
            cancelling_turn = voice.state == voice_session.THINKING
            voice.stop("stopped from the mic control")
            if cancelling_turn:
                self.stopAgent_(None)
        self.chat_view.setNeedsDisplay_(True)

    @objc.python_method
    def voice_repaint(self):
        """A phase changed: the chip's label and the face follow on the next tick."""
        self.mark_transcript_dirty()

    @objc.python_method
    def voice_deliver(self, text):
        """A spoken turn enters through the field, exactly like a typed one.

        Returns whether a turn is now running. The voice controller keeps its
        "thinking" phase only for a turn that really started and goes back to
        listening when the send path refused (a pending reconciliation, say) —
        the refusal's own error row is on screen either way.
        """
        text = str(text or "")
        if not text.strip():
            return False
        self.chat_field.setStringValue_(text)
        # The field now holds a request, not live words: if the send is refused
        # below, the next utterance must not overwrite it (review 2026-09-26).
        self._voice_live_text = ""
        if self._turn_running():
            # sendChat_ would drop it without a word; say so, and leave the text
            # in the field — which is what a typed prompt does in that situation.
            self.transcript.add_error(
                "Ayra is still answering the previous turn; the spoken text is "
                "in the input field.")
            self.mark_transcript_dirty()
            return False
        self._turn_source = "voice"
        try:
            self.sendChat_(None)
        finally:
            self._turn_source = "typed"
        return self._turn_running()

    @objc.python_method
    def voice_partial(self, text):
        """The words being heard, live in the input field ("" clears them).

        Only text the voice session put there is ever replaced: a draft the
        reader typed stays exactly as it was.
        """
        text = str(text or "")
        current = str(self.chat_field.stringValue())
        if current and current != self._voice_live_text:
            return
        self._voice_live_text = text
        self.chat_field.setStringValue_(text)
        if self.chat_open:
            self.resize_chat()
            self.chat_view.setNeedsDisplay_(True)

    @objc.python_method
    def voice_heard(self, text, done=True):
        """An utterance handled on the Mac ("open my chrome") gets its own row,
        exactly like a typed message — shown, never replayed to a model.

        ``done=False`` opens the row while the sentence is still being spoken
        (its app opened mid-sentence); voice_heard_final settles it."""
        event = self.transcript.add_user(str(text or ""), done=done)
        event["owner"] = "voice"
        self.chat_settled = False               # a new exchange reopens the fold
        self._live_scroll_until = time.time() + 3.5
        self._scroll_manual = False
        try:
            self._scroll_last_set = float(self.chat_scroll.contentView().bounds().origin.y)
        except Exception:
            self._scroll_last_set = 0.0
        self.mark_transcript_dirty()
        return event

    @objc.python_method
    def voice_heard_final(self, event, text):
        """The sentence is over: its row gets the final words and joins the log."""
        self.transcript.finish_event(event, text=str(text or ""))
        self.mark_transcript_dirty()

    @objc.python_method
    def _poll_voice(self):
        voice = getattr(self, "voice", None)
        if voice is None:
            return
        try:
            voice.poll()
        except Exception as exc:                # a clock tick never takes the pet down
            print(f"[ayra-pet] voice poll failed: {exc}", flush=True)

    @objc.python_method
    def _voice_session_open(self):
        """A voice session is running: the whole transcript stays on screen."""
        voice = getattr(self, "voice", None)
        try:
            return bool(voice is not None and voice.enabled() and voice.active())
        except Exception:
            return False

    @objc.python_method
    def voice_queue_call(self, fn):
        """From a voice worker: run `fn` on the main thread on the next tick."""
        self._voice_calls.append(fn)
        self._voice_calls_dirty = True

    @objc.python_method
    def _flush_voice_calls(self):
        if not self._voice_calls_dirty:
            return False
        self._voice_calls_dirty = False
        calls, self._voice_calls = self._voice_calls, []
        for fn in calls:
            try:
                fn()
            except Exception as exc:
                print(f"[ayra-pet] voice main-thread call failed: {exc}", flush=True)
        return True

    @objc.python_method
    def voice_notice(self, text):
        """A refusal or a failure the user must see; never a silent drop."""
        self.transcript.add_error(str(text))
        self.mark_transcript_dirty()

    @objc.python_method
    def voice_action_open(self, call_id, name, args):
        """A local voice action's row — its result is the whole receipt.

        Owned by "voice": a row like `voice.open_app` is shown, never replayed
        as a tool call — a dotted name is not even a legal OpenAI-style
        function name, so replaying it would break the next legacy turn.
        """
        event = self.transcript.add_tool(call_id, name, args)
        event["owner"] = "voice"
        self.mark_transcript_dirty()
        return event

    @objc.python_method
    def voice_action_update(self, call_id, **fields):
        event = self.transcript.update_tool(call_id, **fields)
        self.mark_transcript_dirty()
        return event

    @objc.python_method
    def voice_approve(self, event, mode):
        """The agent mode's gate for a spoken write: Run/Skip, or the preview.

        `auto` deliberately does not mean "no preview": speech recognition can
        mishear, so a spoken note still shows its exact text for a moment and
        proceeds unless Skip lands in that window.
        """
        if str(mode) == "ask":
            return bool(self._ask_approval(event))
        return bool(self._ask_approval_window(event, voice_controller.PREVIEW_SECONDS))

    @objc.python_method
    def voice_reply_pending_approval(self):
        """A Run/Skip row is still open: hold the reply's speech back."""
        return any(event.get("status") == "awaiting"
                   for event in self.transcript.events if event.get("kind") == "tool")

    @objc.python_method
    def voice_agent_mode(self):
        return self.agent_mode

    @objc.python_method
    def _voice_turn_finished(self):
        """From the agent thread: a turn ended, so queue its reply for speaking."""
        try:
            self._voice_speech = self._settled_reply_text()
            self._voice_speech_dirty = True
        except Exception as exc:                 # never take the turn down with it
            print(f"[ayra-pet] voice turn finish failed: {exc}", flush=True)

    @objc.python_method
    def _settled_reply_text(self):
        """The reply THIS turn settled, or "" — an error is never spoken as one."""
        for event in reversed(self.transcript.events):
            kind = event.get("kind")
            if kind == "reply":
                return str(event.get("text") or "").strip()
            if kind in ("user", "error"):
                return ""            # the turn ended without a reply of its own
        return ""

    @objc.python_method
    def _flush_voice_speech(self):
        """Speak a finished turn's reply, on the main thread, exactly once."""
        if not self._voice_speech_dirty:
            return False
        self._voice_speech_dirty = False
        text, self._voice_speech = self._voice_speech, None
        voice = getattr(self, "voice", None)
        if voice is None:
            return True
        try:
            voice.turn_finished(text or "")
        except Exception as exc:
            print(f"[ayra-pet] voice reply playback failed: {exc}", flush=True)
        return True

    @objc.python_method
    def _voice_face_state(self):
        """The active voice session's face state, or base state."""
        voice = getattr(self, "voice", None)
        try:
            return (voice.face_state() if voice is not None else None) or self._base_state
        except Exception:
            return self._base_state

    # ---------- drag ----------
    @objc.python_method
    def drag_begin(self, event):
        location = NSEvent.mouseLocation()
        self._dragging = True
        self._wake_tick()
        self._mouse_down_at = (location.x, location.y)
        self._grab = (location.x - self.roamer.x, location.y - self.roamer.y)

    @objc.python_method
    def drag_move(self, event):
        if not self._dragging:
            return
        screen, _ = self.geometry()
        size = self.roamer.pet_size
        location = NSEvent.mouseLocation()
        self.roamer.x = min(max(screen[0], location.x - self._grab[0]),
                            screen[0] + screen[2] - size)
        self.roamer.y = min(max(screen[1], location.y - self._grab[1]),
                            screen[1] + screen[3] - size)
        self.place()
        if self.chat_open:
            self.place_chat()

    @objc.python_method
    def drag_end(self, event):
        self._dragging = False
        location = NSEvent.mouseLocation()
        if chat_bubble.is_click(self._mouse_down_at, (location.x, location.y)):
            self.toggle_chat()
            return
        # A real drag reads as "get out of here": remember where it ended, so the
        # scorer keeps the pet away from that spot once it resumes roaming.
        size = self.roamer.pet_size
        self.roamer.note_drag_origin(self.roamer.x + size / 2, self.roamer.y + size / 2)
        self.roamer.target = (self.roamer.x, self.roamer.y)
        self.roamer.pause = float(self.cfg.get("drag", "resume_seconds", default=15))
        if self.chat_open:
            self.place_chat()

    # ---------- cloud drag: Cmd-drag the chat cloud, the pet comes along ----------

    @objc.python_method
    def cloud_dragging(self):
        return self._cloud_dragging

    @objc.python_method
    def cloud_drag_begin(self, event):
        location = NSEvent.mouseLocation()
        self._cloud_dragging = True
        self._wake_tick()
        self._cloud_down_at = (location.x, location.y)
        # Anchored on the real frame, same reason as the transcript bubble:
        # while the cloud is clamped against a screen edge the derived origin
        # differs, and the first stretch of the drag would do nothing.
        origin = self.chat_window.frame().origin
        self._cloud_grab = (location.x - origin.x, location.y - origin.y)

    @objc.python_method
    def cloud_drag_move(self, event):
        if not self._cloud_dragging:
            return
        screen, _ = self.geometry()
        size = self.roamer.pet_size
        f = self.chat_window.frame()
        _, _, gap = self.chat_geometry()
        location = NSEvent.mouseLocation()
        px, py = chat_bubble.pet_origin_for_cloud(
            (location.x - self._cloud_grab[0], location.y - self._cloud_grab[1]),
            (f.size.width, f.size.height), self.chat_side, size, gap)
        self.roamer.x = min(max(screen[0], px), screen[0] + screen[2] - size)
        self.roamer.y = min(max(screen[1], py), screen[1] + screen[3] - size)
        self.place()
        self.place_chat()

    @objc.python_method
    def cloud_drag_end(self, event):
        self._cloud_dragging = False
        location = NSEvent.mouseLocation()
        if chat_bubble.is_click(self._cloud_down_at, (location.x, location.y)):
            # A click, not a drag. The glass still focuses the input field on
            # mouseDown; parking the pet and pausing the roam for 15s on every
            # stray click would be a surprise.
            self.place_chat()
            return
        # Deliberate move: park the pet and keep the roamer off that spot.
        # No click-to-toggle here — a Cmd-click should not close the chat.
        size = self.roamer.pet_size
        self.roamer.note_drag_origin(self.roamer.x + size / 2, self.roamer.y + size / 2)
        self.roamer.target = (self.roamer.x, self.roamer.y)
        self.roamer.pause = float(self.cfg.get("drag", "resume_seconds", default=15))
        self.place_chat()                 # the side may re-choose now

    # ---------- bubble drag: the bubble carries the pet ----------

    @objc.python_method
    def _bubble_lift(self):
        """How far place() is currently lifting the bubble past its normal spot.
        Non-zero only while the chat cloud is open and stacked underneath it."""
        if not self.chat_open:
            return 0.0
        _, _, gap = self.roamer.bubble_box()
        return self.chat_window.frame().size.height + gap

    @objc.python_method
    def bubble_drag_begin(self, event):
        location = NSEvent.mouseLocation()
        self._dragging = True
        self._wake_tick()
        self._mouse_down_at = (location.x, location.y)
        # Grab against the bubble's real frame, not its derived one. When the
        # bubble is clamped against a screen edge the two differ, and anchoring
        # on the derived spot would make the first N points of the drag do
        # nothing — the exact "it is stuck in the corner" symptom.
        origin = self.bubble_window.frame().origin
        self._grab = (location.x - origin.x, location.y - origin.y)

    @objc.python_method
    def bubble_drag_move(self, event):
        if not self._dragging:
            return
        screen, _ = self.geometry()
        size = self.roamer.pet_size
        bw, _, gap = self.roamer.bubble_box()
        location = NSEvent.mouseLocation()
        px, py = chat_bubble.pet_origin_for_bubble(
            (location.x - self._grab[0], location.y - self._grab[1]),
            size, bw, gap, extra_below=self._bubble_lift())
        self.roamer.x = min(max(screen[0], px), screen[0] + screen[2] - size)
        self.roamer.y = min(max(screen[1], py), screen[1] + screen[3] - size)
        self.place()

    @objc.python_method
    def bubble_drag_end(self, event):
        # Same release semantics as the pet: a click opens the chat, a real drag
        # parks the pet there and keeps the roamer away from the old spot.
        self.drag_end(event)

    # ---------- menu ----------
    @objc.python_method
    def _persist_config(self):
        try:
            settings_ui.write_config_file(self.cfg.path, self.cfg.data)
            self.cfg._mtime = 0
            self.cfg.reload()
        except Exception as exc:
            print(f"[ayra-pet] save failed: {exc}", flush=True)

    @objc.python_method
    def _populate_pets_menu(self, menu):
        pets_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Pets", None, "")
        pets_menu = NSMenu.alloc().init()
        current_skin = self.cfg.get("pet", "skin", default=skins.DEFAULT_SKIN)
        for skin in skins.SKINS:
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                skin["label"], b"selectSkin:", "")
            item.setTarget_(self)
            item.setRepresentedObject_(skin["id"])
            item.setState_(1 if skin["id"] == current_skin else 0)
            pets_menu.addItem_(item)
        pets_item.setSubmenu_(pets_menu)
        menu.addItem_(pets_item)

    @objc.python_method
    def _populate_agent_menu(self, menu):
        # How much the pet may do on its own. `auto` is the default and runs
        # everything the denylist in permissions.py does not refuse.
        agent_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Agent mode", None, "")
        agent_menu = NSMenu.alloc().init()
        for mode, label in self._agent_permission_choices():
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                label, b"selectAgentMode:", "")
            item.setTarget_(self)
            item.setRepresentedObject_(mode)
            item.setState_(1 if mode == self.agent_mode else 0)
            agent_menu.addItem_(item)
        agent_menu.addItem_(NSMenuItem.separatorItem())
        normal_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Normal mode — chat and memory only", b"toggleNormalMode:", "")
        normal_item.setTarget_(self)
        normal_item.setState_(1 if (self.cfg.data.get("agent") or {}).get("chat_only") else 0)
        agent_menu.addItem_(normal_item)
        agent_item.setSubmenu_(agent_menu)
        menu.addItem_(agent_item)

    @objc.python_method
    def augment_text_context_menu(self, menu):
        """Append Ayra Pet's configuration and mode items to a text context menu."""
        if menu is None:
            menu = NSMenu.alloc().init()
        if menu.numberOfItems() > 0:
            menu.addItem_(NSMenuItem.separatorItem())
        model_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "AI Model & API Keys…", b"openModel:", "m")
        model_item.setTarget_(self)
        menu.addItem_(model_item)
        settings_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Settings…", b"openSettings:", ",")
        settings_item.setTarget_(self)
        menu.addItem_(settings_item)
        self._populate_pets_menu(menu)
        self._populate_agent_menu(menu)
        hide_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Hide pet", b"hidePet:", "")
        hide_item.setTarget_(self)
        menu.addItem_(hide_item)
        if self._agent_thread is None or not self._agent_thread.is_alive():
            new_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "New conversation", b"newConversation:", "")
            new_item.setTarget_(self)
            menu.addItem_(new_item)
        return menu

    @objc.python_method
    def show_menu(self, event, view):
        menu = NSMenu.alloc().init()

        stay_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Stay put", b"toggleStay:", "")
        stay_item.setTarget_(self)
        stay_item.setState_(0 if self.cfg.get("motion", "roam_enabled", default=True) else 1)
        menu.addItem_(stay_item)

        bubble_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Transcript captions", b"toggleBubble:", "")
        bubble_item.setTarget_(self)
        bubble_item.setState_(1 if self.cfg.get("bubble", "enabled", default=True) else 0)
        menu.addItem_(bubble_item)

        voice_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Voice mode", b"toggleVoiceMode:", "")
        voice_item.setTarget_(self)
        voice_item.setState_(1 if self.cfg.get("voice", "enabled", default=False) else 0)
        menu.addItem_(voice_item)

        snooze_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            f"Snooze {SNOOZE_SECONDS // 60} min", b"snoozeNow:", "")
        snooze_item.setTarget_(self)
        menu.addItem_(snooze_item)

        hide_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Hide pet", b"hidePet:", "")
        hide_item.setTarget_(self)
        menu.addItem_(hide_item)
        menu.addItem_(NSMenuItem.separatorItem())

        self._populate_pets_menu(menu)
        self._populate_agent_menu(menu)

        if self._agent_thread is not None and self._agent_thread.is_alive():
            stop_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Stop what Ayra is doing", b"stopAgent:", "")
            stop_item.setTarget_(self)
            menu.addItem_(stop_item)
        if self._agent_thread is None or not self._agent_thread.is_alive():
            new_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "New conversation", b"newConversation:", "")
            new_item.setTarget_(self)
            menu.addItem_(new_item)
        memory_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Open memory", b"openMemory:", "")
        memory_item.setTarget_(self)
        menu.addItem_(memory_item)

        model_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "AI Model & API Keys…", b"openModel:", "m")
        model_item.setTarget_(self)
        menu.addItem_(model_item)

        settings_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Settings…", b"openSettings:", ",")
        settings_item.setTarget_(self)
        menu.addItem_(settings_item)

        upd_title = (
            f"Update Available (v{self._available_update.version})…"
            if getattr(self, "_available_update", None) is not None
            else "Check for Updates…"
        )
        update_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            upd_title, b"checkUpdatesMenu:", "")
        update_item.setTarget_(self)
        menu.addItem_(update_item)
        menu.addItem_(NSMenuItem.separatorItem())
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Reload behaviour", b"reloadNow:", "")
        item.setTarget_(self)
        menu.addItem_(item)
        menu.addItem_(NSMenuItem.separatorItem())
        quit_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Quit Ayra pet", b"quitNow:", "q")
        quit_item.setTarget_(self)
        menu.addItem_(quit_item)
        NSMenu.popUpContextMenu_withEvent_forView_(menu, event, view)

    def selectSkin_(self, sender):
        plant(self.cfg.data, ("pet", "skin"), sender.representedObject())
        self._persist_config()
        self.apply_look()

    def selectAgentMode_(self, sender):
        self.agent_mode = permissions.normalise_mode(sender.representedObject())
        plant(self.cfg.data, ("agent", "mode"), self.agent_mode)
        self._persist_config()
        self._refresh_cloud_controls()
        print(f"[ayra-pet] agent mode: {self.agent_mode}", flush=True)

    def stopAgent_(self, sender):
        """Cancel the in-flight turn. Also releases anything blocked on an
        approval gate, so a forgotten Run/Skip cannot wedge the thread."""
        self._agent_cancel.set()
        for call_id, gate in list(self._approval_gates.items()):
            self._approval_result[call_id] = False
            gate.set()
        self._approval_gates.clear()
        print("[ayra-pet] agent turn cancelled", flush=True)

    def newConversation_(self, sender):
        """Start over: the rows and this conversation's grants go; what Ayra
        remembered stays (memory.py)."""
        if self._agent_thread is not None and self._agent_thread.is_alive():
            return
        self.transcript.clear()
        self.prompt_history.clear()
        self.expanded_rows = set()
        self.chat_settled = False
        self.chat_shows_settled = False
        self._autosave_conversation(time.time(), force=True)
        self.mark_transcript_dirty()
        print("[ayra-pet] new conversation", flush=True)

    def openMemory_(self, sender):
        """Open the local memory file in the default text editor."""
        NSWorkspace.sharedWorkspace().openFile_(memory.ensure_file())

    def toggleStay_(self, sender):
        now_roaming = not self.cfg.get("motion", "roam_enabled", default=True)
        plant(self.cfg.data, ("motion", "roam_enabled"), now_roaming)
        self._persist_config()
        staying = not now_roaming
        if staying:
            self.roamer.target = (self.roamer.x, self.roamer.y)
            self.roamer.pause = float(self.cfg.get("drag", "resume_seconds", default=15))
        print(f"[ayra-pet] {'staying put' if staying else 'roaming again'}", flush=True)

    def toggleBubble_(self, sender):
        show = not self.cfg.get("bubble", "enabled", default=True)
        plant(self.cfg.data, ("bubble", "enabled"), show)
        self._persist_config()
        # Feedback: the transcript bubble only draws when there is live caption
        # text. Turning it on with nothing to show looked like a dead menu item,
        # so flash it for a few seconds with a one-line confirmation.
        self._bubble_confirm_until = time.time() + 4.0 if (show and not (self.heard or self.reply)) else 0.0
        self._resize_transcript()
        self.place()
        self.bubble_view.setNeedsDisplay_(True)
        print(f"[ayra-pet] transcript captions {'on' if show else 'off'}", flush=True)

    def toggleVoiceMode_(self, sender):
        """Menu: switch voice mode on or off (persisted; the mic control follows).

        On: the mic control appears in the cloud and nothing else happens — the
        microphone opens when the control is clicked. Off: whatever session is
        running ends right here, capture and playback included.
        """
        enabled = not bool(self.cfg.get("voice", "enabled", default=False))
        plant(self.cfg.data, ("voice", "enabled"), enabled)
        self._persist_config()
        voice = getattr(self, "voice", None)
        if not enabled and voice is not None:
            voice.stop("voice mode switched off")
        if enabled and voice is not None:
            # The first spoken "open …" must not meet a cold app catalog.
            voice.prewarm()
        self._resize_transcript()
        self.chat_view.setNeedsDisplay_(True)
        print(f"[ayra-pet] voice mode {'on' if enabled else 'off'}", flush=True)

    @objc.python_method
    def _build_status_menu(self):
        menu = NSMenu.alloc().init()
        show_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Show pet", b"showPet:", "")
        show_item.setTarget_(self)
        menu.addItem_(show_item)
        menu.addItem_(NSMenuItem.separatorItem())
        model_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "AI Model & API Keys…", b"openModel:", "m")
        model_item.setTarget_(self)
        menu.addItem_(model_item)
        settings_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Settings…", b"openSettings:", ",")
        settings_item.setTarget_(self)
        menu.addItem_(settings_item)
        menu.addItem_(NSMenuItem.separatorItem())
        quit_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Quit Ayra pet", b"quitNow:", "q")
        quit_item.setTarget_(self)
        menu.addItem_(quit_item)
        return menu

    @objc.python_method
    def _sync_status_item(self):
        should_show = bool(
            getattr(self, "pet_hidden", False) or getattr(self, "snoozed_until", 0.0)
        )
        bar = getattr(self, "_status_bar_override", None)
        if bar is None:
            if os.environ.get("PYTEST_CURRENT_TEST"):
                return
            bar = NSStatusBar.systemStatusBar()
        current = getattr(self, "_status_item", None)
        if should_show:
            if current is None:
                current = bar.statusItemWithLength_(NSVariableStatusItemLength)
                self._status_item = current
            button = current.button() if hasattr(current, "button") else None
            if button is not None:
                icon = None
                idle = self.images.get("idle") if getattr(self, "images", None) else None
                if idle is not None and hasattr(idle, "copy"):
                    icon = idle.copy()
                    icon.setSize_(NSMakeSize(18.0, 18.0))
                    if hasattr(icon, "setTemplate_"):
                        icon.setTemplate_(False)
                if icon is None and hasattr(NSImage, "imageWithSystemSymbolName_accessibilityDescription_"):
                    icon = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                        "sparkles", "Ayra Pet")
                    if icon is not None:
                        icon.setTemplate_(True)
                if icon is not None:
                    button.setImage_(icon)
                    button.setTitle_("")
                else:
                    button.setTitle_("Ayra")
                if hasattr(button, "setToolTip_"):
                    button.setToolTip_("Ayra Pet (hidden)")
            if hasattr(current, "setMenu_"):
                current.setMenu_(self._build_status_menu())
        elif current is not None:
            bar.removeStatusItem_(current)
            self._status_item = None

    def hidePet_(self, sender):
        voice = getattr(self, "voice", None)
        if voice is not None and voice.active():
            voice.stop("hidden")
        if self.chat_open or getattr(self, "_chat_close_at", None) is not None:
            self.close_chat(immediate=True)
        self.pet_hidden = True
        self.bubble_window.orderOut_(None)
        self.pet_window.orderOut_(None)
        self._sync_status_item()
        if getattr(self, "_tick_timer", None) is not None:
            self._schedule_tick_timer(idle=True)
        print("[ayra-pet] pet hidden", flush=True)

    def showPet_(self, sender):
        self.pet_hidden = False
        self.snoozed_until = 0.0
        self._sync_status_item()
        self._last_pet_origin = None
        self._last_drawn_pet = None
        self.pet_window.orderFrontRegardless()
        self.place()
        self._wake_tick()
        print("[ayra-pet] pet shown", flush=True)

    def snoozeNow_(self, sender):
        voice = getattr(self, "voice", None)
        if voice is not None and voice.active():
            voice.stop("snoozed")
        if self.chat_open or getattr(self, "_chat_close_at", None) is not None:
            self.close_chat(immediate=True)
        self.snoozed_until = time.time() + SNOOZE_SECONDS
        self.bubble_window.orderOut_(None)
        self.pet_window.orderOut_(None)
        self._sync_status_item()
        if getattr(self, "_tick_timer", None) is not None:
            self._schedule_tick_timer(idle=True)
        print(f"[ayra-pet] snoozing {SNOOZE_SECONDS // 60} min "
              f"({snooze_remaining(time.time(), self.snoozed_until):.0f}s)", flush=True)

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, has_visible):
        if getattr(self, "pet_hidden", False) or getattr(self, "snoozed_until", 0.0):
            self.showPet_(None)
        else:
            self.pet_window.orderFrontRegardless()
            self.place()
        return True

    def openSettings_(self, sender):
        if self.settings is None:
            self.settings = settings_ui.SettingsWindow.alloc().initWithConfig_onChange_(
                self.cfg, self.apply_look)
        self.settings.on_open_model = lambda: self.openModel_(None)
        if getattr(self, "_available_update", None) is not None:
            self.settings.set_discovered_release(self._available_update)
        self.settings.show()

    def checkUpdatesMenu_(self, sender):
        self.openSettings_(sender)
        self.settings.checkUpdates_(sender)

    @objc.python_method
    def _on_model_changed(self):
        self._key_cache_store = {}
        self._refresh_cloud_controls()

    def openModel_(self, sender):
        if self.model_window is None:
            self.model_window = model_ui.ModelWindow.alloc().initWithConfig_onChange_(
                self.cfg, self._on_model_changed)
        self.model_window.show()

    def reloadNow_(self, sender):
        self.cfg._mtime = 0
        if self.cfg.reload():
            self.apply_look()
            if self.settings is not None:
                self.settings.refresh()
            if self.model_window is not None:
                self.model_window.refresh()
        print("[ayra-pet] behaviour reloaded (manual)", flush=True)

    def quitNow_(self, sender):
        NSApplication.sharedApplication().terminate_(None)


EDIT_ITEMS = (("Undo", b"undo:", "z"), ("Redo", b"redo:", "Z"), (None, None, None),
              ("Cut", b"cut:", "x"), ("Copy", b"copy:", "c"),
              ("Paste", b"paste:", "v"), ("Select All", b"selectAll:", "a"))


def build_main_menu():
    """A main menu whose only real content is Edit.

    Without one, ⌘V in the Model window's API-key field just BEEPS. macOS routes
    the standard editing shortcuts through the app's Edit menu, and an
    accessory-policy app (no Dock icon, no menu bar) that never calls
    setMainMenu_ has no Edit menu for them to reach — so Cut/Copy/Paste/Select
    All are dead in every text field the pet owns, which is what made the
    settings windows impossible to fill in by paste.

    The items target nil, so each dispatches to whatever the first responder is
    — the standard responder-chain routing every Cocoa text field already
    implements. Nothing is drawn: an accessory app still shows no menu bar, the
    key equivalents simply have somewhere to resolve.
    """
    main = NSMenu.alloc().init()

    app_menu = NSMenu.alloc().initWithTitle_("Ayra pet")
    app_menu.addItem_(NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "AI Model & API Keys…", b"openModel:", "m"))
    app_menu.addItem_(NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        "Settings…", b"openSettings:", ","))
    app_holder = NSMenuItem.alloc().init()          # index 0 is the app menu slot
    app_holder.setSubmenu_(app_menu)
    main.addItem_(app_holder)

    edit = NSMenu.alloc().initWithTitle_("Edit")
    for title, selector, key in EDIT_ITEMS:
        if title is None:
            edit.addItem_(NSMenuItem.separatorItem())
            continue
        edit.addItem_(NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            title, selector, key))
    edit_holder = NSMenuItem.alloc().init()
    edit_holder.setSubmenu_(edit)
    main.addItem_(edit_holder)
    return main


def main():
    cfg = Config(CONFIG_PATH)
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)   # no Dock icon
    app.setMainMenu_(build_main_menu())            # or ⌘V beeps — see build_main_menu
    # LaunchAgent context: an accessory-policy app that never takes focus gets
    # App-Nap-style timer coalescing, which halved the animation rate under
    # launchd (measured p50 80 ms vs the 40 ms target; a Terminal-launched
    # instance ran at 40 ms). Holding a user-initiated activity assertion for
    # the process lifetime opts the timers out; idle system sleep still
    # happens. The return value MUST stay referenced - the assertion ends
    # with the last reference, hence the module-global.
    global _lifetime_activity
    _lifetime_activity = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
        NSActivityUserInitiatedAllowingIdleSystemSleep, "Ayra pet animation")
    controller = PetController.alloc().initWithConfig_(cfg)
    controller._reminders.notifications = mac_reminders.bundled_alerts()
    app.setDelegate_(controller)
    print("[ayra-pet] running - right-click the pet for the menu", flush=True)
    mcp_bridge.prewarm()
    app.run()


if __name__ == "__main__":
    main()
