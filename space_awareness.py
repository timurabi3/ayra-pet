"""Occupied-space geometry for the macOS pet.

Accessibility supplies roles and rectangles only: no titles, values, readable
text, URLs, screenshots, or user input are collected. The optional model pass
receives that content-free geometry through the provider already configured for
Ayra. Every model call is bounded, asynchronous, and disposable; local geometry
remains authoritative enough to evacuate occupied space when no model answers.

All Region.rect values use AppKit's bottom-left screen coordinates. AX/CG and
model rectangles are top-left, so conversion happens only at the two boundaries.
"""
from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import math
import os
import re
import threading
import time

import providers


SPACE_DEFAULTS = {
    "enabled": True,
    "ai_enabled": True,
    "scan_interval_s": 2.0,
    "ai_interval_s": 60.0,
}
AVOID_DEFAULTS = {
    "visible_text": 100,
    "focused_control": 100,
    "controls": 65,
    "occupied_space": 80,
    "ai_regions": 75,
    "path_crossing": 65,
}
AI_TIMEOUT_S = 15
AI_BACKOFF_S = 60
MAX_ELEMENTS = 1800
MAX_REGIONS = 96
MAX_DEPTH = 16
MAX_AI_REGIONS = 64
MAX_AI_REPLY_CHARS = 20000

TEXT_ROLES = frozenset({"AXStaticText", "AXTextArea"})
READING_CONTAINER_ROLES = frozenset({
    "AXWebArea", "AXDocument", "AXTable", "AXOutline", "AXList", "AXGrid",
})
OCCUPIED_ROLES = frozenset({"AXImage", "AXVideo", "AXMedia", "AXCanvas"})
INPUT_ROLES = frozenset({
    "AXTextField", "AXSearchField", "AXSecureTextField", "AXComboBox",
})
CONTROL_ROLES = frozenset({
    "AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton",
    "AXLink", "AXSlider", "AXTab", "AXSegmentedControl", "AXSwitch",
    "AXIncrementor", "AXDisclosureTriangle", "AXToolbarButton",
})
AI_KINDS = frozenset({"text", "input", "focused", "control", "occupied"})
_SAFE_ROLE = re.compile(r"^AX[A-Za-z]{1,60}$")


class LayoutError(ValueError):
    """The model returned layout data outside the strict, bounded contract."""


@dataclass(frozen=True)
class Region:
    rect: tuple
    kind: str
    strength: float = 1.0
    source: str = "accessibility"
    role: str = ""


@dataclass(frozen=True)
class Scan:
    window: tuple | None                 # AX/CG top-left coordinates
    tree: dict | None
    status: str = "ok"


@dataclass(frozen=True)
class Layout:
    window: tuple                        # AppKit bottom-left coordinates
    regions: tuple


def _rect(value):
    """Return four finite floats, or None for malformed geometry."""
    try:
        if len(value) != 4:
            return None
        result = tuple(float(v) for v in value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(v) for v in result):
        return None
    return result


def _clip(rect, bounds):
    x, y, w, h = rect
    bx, by, bw, bh = bounds
    left, top = max(x, bx), max(y, by)
    right, bottom = min(x + w, bx + bw), min(y + h, by + bh)
    if right - left < 2 or bottom - top < 2:
        return None
    return (left, top, right - left, bottom - top)


def intrusion(a, b):
    """Intersection divided by the SMALLER rectangle's area.

    Pet-area overlap alone misses the important case: a 96pt character can hide
    an entire one-line label while covering very little of the front window.
    """
    a, b = _rect(a), _rect(b)
    if a is None or b is None:
        return 0.0
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    denominator = min(aw * ah, bw * bh)
    if denominator <= 0:
        return 0.0
    width = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    height = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    return min(1.0, width * height / denominator)


def regions_from_tree(tree, screen_h, window=None):
    """Convert a content-free AX tree into visible, clipped AppKit regions."""
    if not isinstance(tree, dict):
        return ()
    window = _rect(window or tree.get("rect"))
    if window is None:
        return ()
    output = []
    stack = [(tree, 0)]
    visited = 0
    while stack and visited < MAX_ELEMENTS and len(output) < MAX_REGIONS:
        node, depth = stack.pop()
        visited += 1
        if not isinstance(node, dict):
            continue
        role = str(node.get("role") or "")
        focused = node.get("focused") is True
        rect = _rect(node.get("rect"))
        if rect is not None:
            clipped = _clip(rect, window)
            if clipped is not None:
                if focused:
                    kind, strength = "focused", 1.0
                elif role in TEXT_ROLES:
                    kind, strength = "text", 1.0
                elif role in INPUT_ROLES:
                    kind, strength = "focused", 0.95
                elif role in CONTROL_ROLES:
                    kind, strength = "control", 0.65
                elif role in READING_CONTAINER_ROLES:
                    kind, strength = "text", 0.70
                elif role in OCCUPIED_ROLES:
                    kind, strength = "occupied", 0.75
                else:
                    kind = ""
                if kind:
                    x, y, w, h = clipped
                    output.append(Region(
                        (x, float(screen_h) - y - h, w, h), kind, strength,
                        role=role if _SAFE_ROLE.fullmatch(role) else ""))
        if depth < MAX_DEPTH:
            children = node.get("children") or []
            if isinstance(children, (list, tuple)):
                stack.extend((child, depth + 1) for child in reversed(children))
    return tuple(output)


def ai_payload(layout):
    """Serialize only normalized bounds, roles and focus — never node values."""
    wx, wy, ww, wh = layout.window
    if ww <= 0 or wh <= 0:
        raise LayoutError("active window has no usable bounds")
    regions = []
    for region in layout.regions[:MAX_REGIONS]:
        x, y, w, h = region.rect
        regions.append({
            "x": round((x - wx) / ww, 4),
            "y": round((wy + wh - y - h) / wh, 4),
            "width": round(w / ww, 4),
            "height": round(h / wh, 4),
            "kind": region.kind,
            "role": region.role,
        })
    return {"coordinate_system": "normalized_top_left", "regions": regions}


SYSTEM_PROMPT = """You classify occupied regions in an active desktop window.
Input contains only normalized top-left geometry, accessibility roles and focus.
No readable text is available. Return ONLY JSON: {"regions":[{"x":0,"y":0,
"width":0.2,"height":0.1,"kind":"text","strength":0.8}]}.
x, y, width, height and strength must be finite numbers from 0 to 1; x+width and
y+height must not exceed 1. kind is text, input, focused, control or occupied.
Mark places a small desktop pet should avoid: actual reading/writing areas,
focused controls, and visibly occupied media/canvas areas suggested by geometry.
Do not mark empty margins or decorative containers. At most 24 regions. If the
input is sufficient, return no additional regions. Never invent text content."""


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LayoutError(f"{name} must be a number")
    value = float(value)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise LayoutError(f"{name} is outside 0..1")
    return value


def parse_ai_regions(raw, window):
    """Parse strict JSON and convert normalized top-left rects to AppKit."""
    if not isinstance(raw, str) or not raw or len(raw) > MAX_AI_REPLY_CHARS:
        raise LayoutError("empty or oversized layout reply")
    try:
        data = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(
            LayoutError(f"non-finite number: {value}")))
    except (json.JSONDecodeError, TypeError) as exc:
        raise LayoutError("layout reply is not strict JSON") from exc
    if not isinstance(data, dict) or set(data) != {"regions"}:
        raise LayoutError("layout reply must contain only regions")
    items = data["regions"]
    if not isinstance(items, list) or len(items) > MAX_AI_REGIONS:
        raise LayoutError("invalid region list")
    window = _rect(window)
    if window is None or window[2] <= 0 or window[3] <= 0:
        raise LayoutError("invalid active window")
    wx, wy, ww, wh = window
    output = []
    allowed = {"x", "y", "width", "height", "kind", "strength"}
    for item in items:
        if not isinstance(item, dict) or not set(item).issubset(allowed):
            raise LayoutError("unknown field in layout region")
        x = _number(item.get("x"), "x")
        y = _number(item.get("y"), "y")
        w = _number(item.get("width"), "width")
        h = _number(item.get("height"), "height")
        strength = _number(item.get("strength", 0.75), "strength")
        kind = item.get("kind", "occupied")
        if kind not in AI_KINDS or w <= 0 or h <= 0 or strength <= 0:
            raise LayoutError("invalid region kind or size")
        if x + w > 1.0 + 1e-9 or y + h > 1.0 + 1e-9:
            raise LayoutError("region extends outside the active window")
        height = h * wh
        output.append(Region((wx + x * ww, wy + wh - y * wh - height,
                              w * ww, height), kind, strength, "ai"))
    return tuple(output)


class AccessibilityScanner:
    """Read the front app's focused-window geometry without reading its content."""

    def __init__(self):
        from AppKit import NSWorkspace
        import ApplicationServices as AX
        self.workspace = NSWorkspace.sharedWorkspace()
        self.AX = AX

    def _attr(self, element, name):
        error, value = self.AX.AXUIElementCopyAttributeValue(element, name, None)
        return value if error == 0 else None

    def _frame(self, element):
        AX = self.AX
        position = self._attr(element, AX.kAXPositionAttribute)
        size = self._attr(element, AX.kAXSizeAttribute)
        if position is None or size is None:
            return None
        ok_p, point = AX.AXValueGetValue(position, AX.kAXValueCGPointType, None)
        ok_s, extent = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
        if not (ok_p and ok_s):
            return None
        return _rect((point.x, point.y, extent.width, extent.height))

    def _node(self, root, deadline):
        AX = self.AX
        count = 0

        def read(element, depth):
            nonlocal count
            if count >= MAX_ELEMENTS or time.monotonic() >= deadline:
                return None
            count += 1
            role = str(self._attr(element, AX.kAXRoleAttribute) or "")
            node = {"role": role, "rect": self._frame(element)}
            # Only a boolean. AXValue/AXTitle/AXDescription are deliberately absent.
            node["focused"] = bool(self._attr(element, AX.kAXFocusedAttribute))
            if depth < MAX_DEPTH:
                children = self._attr(element, AX.kAXChildrenAttribute) or []
                read_children = []
                for child in children:
                    child_node = read(child, depth + 1)
                    if child_node is not None:
                        read_children.append(child_node)
                    if count >= MAX_ELEMENTS or time.monotonic() >= deadline:
                        break
                if read_children:
                    node["children"] = read_children
            return node

        return read(root, 0)

    def scan(self, screen_h):
        del screen_h                         # conversion belongs to the pure layer
        AX = self.AX
        if not AX.AXIsProcessTrusted():        # read-only check: never opens a prompt
            return Scan(None, None, "accessibility_permission")
        app = self.workspace.frontmostApplication()
        if app is None or int(app.processIdentifier()) == os.getpid():
            return Scan(None, None, "no_external_front_app")
        root = AX.AXUIElementCreateApplication(int(app.processIdentifier()))
        # Electron/Chromium may expose only a native shell until this is requested.
        # This enables their AX representation; it does not press or focus anything.
        name = getattr(AX, "kAXManualAccessibilityAttribute", "AXManualAccessibility")
        try:
            AX.AXUIElementSetAttributeValue(root, name, True)
        except Exception:
            pass
        window = self._attr(root, AX.kAXFocusedWindowAttribute)
        if window is None:
            windows = self._attr(root, AX.kAXWindowsAttribute) or []
            window = next((w for w in windows if self._attr(w, "AXMain") is True),
                          windows[0] if windows else None)
        if window is None:
            return Scan(None, None, "no_active_window")
        frame = self._frame(window)
        if frame is None:
            return Scan(None, None, "no_window_bounds")
        # A hostile/hung AX server cannot stall AppKit: this runs on a worker and
        # stops walking new nodes at the deadline. Individual AX calls retain their
        # system-level timeout, while no screenshot or permission prompt is used.
        tree = self._node(window, time.monotonic() + 0.8)
        return Scan(frame, tree or {"role": "AXWindow", "rect": frame})


def layout_from_scan(scan, screen_h):
    window = _rect(scan.window)
    if window is None:
        return None
    x, y, w, h = window
    appkit_window = (x, float(screen_h) - y - h, w, h)
    return Layout(appkit_window, regions_from_tree(scan.tree, screen_h, window))


def _fingerprint(layout, model_cfg):
    material = {"layout": ai_payload(layout),
                "provider": model_cfg.get("provider"),
                "model": model_cfg.get("model_name")}
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class SpaceAwareness:
    """Lazy, nonblocking AX scans plus at most one model call in flight."""

    def __init__(self, cfg, scanner=None, sender=None, clock=time.monotonic, log=None):
        self.cfg = cfg
        self.scanner = scanner or AccessibilityScanner()
        self.sender = sender
        self.clock = clock
        self.log = log
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ayra-space")
        self._layout = None
        self._ai_regions = ()
        self._regions = ()
        self._scan_inflight = False
        self._ai_inflight = False
        self._next_scan = 0.0
        self._next_ai = 0.0
        self._ai_retry_at = 0.0
        self._last_fingerprint = None
        self._status = "waiting"
        self._closed = False

    @property
    def regions(self):
        with self._lock:
            return self._regions

    def snapshot(self):
        with self._lock:
            return {"status": self._status,
                    "local_regions": len(self._layout.regions) if self._layout else 0,
                    "ai_regions": len(self._ai_regions),
                    "scan_inflight": self._scan_inflight,
                    "ai_inflight": self._ai_inflight}

    def _setting(self, name):
        return self.cfg.get("space_awareness", name, default=SPACE_DEFAULTS[name])

    def tick(self, screen_h, force=False):
        if self._closed:
            return
        now = float(self.clock())
        if not self._setting("enabled"):
            with self._lock:
                self._layout, self._ai_regions, self._regions = None, (), ()
                self._status = "disabled"
            return
        with self._lock:
            scan_due = force or now >= self._next_scan
            if scan_due and not self._scan_inflight:
                self._scan_inflight = True
                self._next_scan = now + min(30.0, max(0.5, float(
                    self._setting("scan_interval_s"))))
                self._executor.submit(self._scan, screen_h)
            layout = self._layout
        if not self._setting("ai_enabled"):
            with self._lock:
                self._ai_regions = ()
                self._regions = self._layout.regions if self._layout else ()
            return
        if layout is None or self._ai_inflight or now < self._ai_retry_at:
            return
        if not force and now < self._next_ai:
            return
        try:
            model_cfg = copy.deepcopy(self.cfg.data.get("model", {}))
            fingerprint = _fingerprint(layout, model_cfg)
        except Exception:
            return
        if fingerprint == self._last_fingerprint and not force:
            self._next_ai = now + min(900.0, max(15.0, float(
                self._setting("ai_interval_s"))))
            return
        with self._lock:
            if self._ai_inflight:
                return
            self._ai_inflight = True
        self._next_ai = now + min(900.0, max(15.0, float(
            self._setting("ai_interval_s"))))
        self._executor.submit(self._analyze, layout, model_cfg, fingerprint)

    def _scan(self, screen_h):
        try:
            scan = self.scanner.scan(screen_h)
            layout = layout_from_scan(scan, screen_h)
            with self._lock:
                first_local_result = self._layout is None and not self._regions
                old_window = self._layout.window if self._layout else None
                self._layout = layout
                if layout is None or layout.window != old_window:
                    self._ai_regions = ()
                self._regions = ((layout.regions if layout else ()) + self._ai_regions)
                self._status = scan.status if layout is None else "ready"
                if first_local_result and layout is not None and self.log:
                    self.log(f"space awareness: {len(layout.regions)} local regions")
        except Exception as exc:
            with self._lock:
                self._layout, self._ai_regions = None, ()
                self._regions = ()
                self._status = f"local_unavailable:{type(exc).__name__}"
        finally:
            with self._lock:
                self._scan_inflight = False

    def _send(self, provider, model_cfg, messages):
        key = providers.load_key(provider) if providers.needs_key(provider) else ""
        if self.sender is not None:
            return self.sender(provider, model_cfg, key, messages, AI_TIMEOUT_S)
        return providers.send_chat(provider, model_cfg, key, messages, timeout=AI_TIMEOUT_S)

    def _analyze(self, layout, model_cfg, fingerprint):
        try:
            provider = str(model_cfg.get("provider") or "")
            bounded = dict(model_cfg)
            bounded.update({
                "system_prompt": SYSTEM_PROMPT,
                "temperature": 0.0,
                "top_p": 1.0,
                "max_tokens": min(1400, max(256, int(model_cfg.get("max_tokens") or 900))),
                "thinking": "disabled",
                "reasoning_effort": "low",
            })
            raw = self._send(provider, bounded,
                             [{"role": "user", "content": json.dumps(ai_payload(layout))}])
            additions = parse_ai_regions(raw, layout.window)
            with self._lock:
                current_cfg = self.cfg.data.get("model", {})
                if self._layout == layout and _fingerprint(layout, current_cfg) == fingerprint:
                    self._ai_regions = additions
                    self._regions = layout.regions + additions
                    self._last_fingerprint = fingerprint
                    self._status = "ready_ai"
                    if self.log:
                        self.log(f"space awareness: AI layout accepted "
                                 f"({len(additions)} additional regions)")
        except Exception as exc:
            with self._lock:
                self._ai_retry_at = float(self.clock()) + AI_BACKOFF_S
                self._status = f"ai_unavailable:{type(exc).__name__}"
            if self.log:
                self.log("space awareness: AI unavailable "
                         f"({type(exc).__name__}); local avoidance stays on")
        finally:
            with self._lock:
                self._ai_inflight = False

    def close(self):
        self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
