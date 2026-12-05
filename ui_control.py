#!/usr/bin/env python3
"""Ayra's virtual cursors — coordinate-level mouse and keyboard control (2026-12-04).

screen_tools.py acts on accessibility elements by number. This module is the
other half, Claude-Code style: click (left, right, middle; single, double,
triple; with modifiers), move, drag, scroll, type, key combinations and batches
at screen coordinates — for one cursor or several at once.

Every action is two-phase. ui_inspect pins ONE window and returns an
inspect_token that lives 60 s. An action names the token, and before anything
is posted the window is looked up again: same process, same window number, same
title, bounds within 2 pt — and in front, for pointer mode. Every coordinate
must lie inside that window and on a display whose scale is known. Without
confirm=true nothing is posted (dry run). A real action needs this
conversation's consent for that app (permissions.py asks once per app, grant
"ui:<bundle id>"), is written to ~/.ayra/ui_audit.jsonl, stops when the kill
switch ~/.ayra/ui_control.disabled exists, and counts against 100 actions per
cursor per agent turn and 10 per second overall.

Cursors: the agent Timur talks to drives cursor "ayra"; every helper started by
subagents.delegate_cursors gets its own ("helper-1" …) through the thread-local
binding below. mode="pointer" posts through the HID tap — the real pointer
moves, the window must be in front, and pointer actions of different cursors
take turns (one global lock). mode="background" leaves Timur's pointer alone and
works in a window that is not in front, so cursors in different apps can work at
the same time: a click becomes the accessibility element under the point —
pressed for left, AXShowMenu (its context menu) for right — and keys and text
are posted to the app's process. Measured 2026-12-04 on macOS 27: AppKit drops
raw mouse events posted to a background app's pid, while posted keyboard events
and accessibility actions arrive. Drag, scroll, middle button and modifier
clicks therefore need pointer mode. One app is held by one cursor at a time.

Coordinates are global CoreGraphics points (origin top-left of the main
display, other displays offset by CGDisplayBounds) unless coords="image": then
they are pixels of the inspection's screenshot as the model saw it, converted
with the transform ui_inspect reports. Retina scale is read per display from
its current mode, never assumed.

Every platform call goes through platform(): MacPlatform in production, a fake
in the tests (tests/conftest.py installs a refusal at import time).
"""
import collections
import contextlib
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime

import permissions
import screen_tools
import tools
import vision
from tools import ToolError, register
from transcript import SCREEN_MARK, SCREEN_MARK_END

READ_TOOLS = ("ui_windows", "ui_permission_check", "ui_inspect", "ui_zoom",
              "ui_cursor_position", "ui_wait_for")
ACTION_TOOLS = ("cursor_click", "cursor_move", "cursor_drag", "cursor_scroll",
                "cursor_type", "cursor_key", "cursor_batch", "ui_selftest")
TOOL_NAMES = READ_TOOLS + ACTION_TOOLS
HELPER_TOOLS = tuple(name for name in TOOL_NAMES if name != "ui_selftest")
IMAGE_TOOLS = ("ui_inspect", "ui_zoom")       # outputs that may carry a screenshot
LOOK_TOOLS = ("ui_windows", "ui_inspect", "ui_zoom", "ui_wait_for")
GRANT_PREFIX = "ui:"
SELFTEST_GRANT = "ui:selftest"

TOKEN_TTL_SEC = 60.0
BOUNDS_TOLERANCE_PT = 2.0
MAX_ACTIONS_PER_TURN = 100         # per cursor, per agent turn
MAX_ACTIONS_PER_SEC = 10           # all cursors together
CLAIM_IDLE_SEC = 30.0              # an app is free again this long after its cursor's last action
POINTER_WAIT_SEC = 10.0
SETTLE_SEC = 0.25
GLIDE_SEC = 0.12
MAX_TYPE_CHARS = 2000
MAX_BATCH_STEPS = 100
MAX_WAIT_MS = 30000
MAX_ELEMENTS = 120
MAX_WINDOWS_LISTED = 60
SHOT_PREFIX = "ui-"
SHOT_RETENTION_SEC = 7 * 86400
UNICODE_CHUNK = 20                 # UTF-16 units per keyboard event (macOS limit)

MODES = ("pointer", "background")
BUTTONS = ("left", "right", "middle")
CURSOR_COLORS = {"ayra": "#ffb02e"}
HELPER_COLORS = ("#3fe0f0", "#b48cff", "#7cfc9a", "#ff7eb6")

# CGEventType / CGMouseButton values (CGEventTypes.h), so the pure code needs no Quartz.
EVENTS = {"left": (1, 2, 6, 0), "right": (3, 4, 7, 1), "middle": (25, 26, 27, 2)}
MOUSE_MOVED = 5
KEY_ALIASES = {"esc": "escape", "enter": "return", "arrowleft": "left", "arrowright": "right",
               "arrowup": "up", "arrowdown": "down", "del": "delete", "bksp": "backspace",
               "pgup": "pageup", "pgdn": "pagedown", "spacebar": "space"}
MOD_ALIASES = {"super": "cmd", "meta": "cmd", "win": "cmd", "cmd": "cmd", "command": "cmd",
               "shift": "shift", "alt": "alt", "option": "alt", "opt": "alt",
               "ctrl": "ctrl", "control": "ctrl"}


def audit_path():
    return os.path.expanduser(os.environ.get("AYRA_UI_AUDIT") or "~/.ayra/ui_audit.jsonl")


def kill_switch_path():
    return os.path.expanduser(os.environ.get("AYRA_UI_KILL_SWITCH")
                              or "~/.ayra/ui_control.disabled")


class LayoutChanged(ToolError):
    """The inspected window is gone, moved, renamed or no longer in front."""


# ---------- state shared by all cursors ----------

_lock = threading.RLock()
_pointer_lock = threading.Lock()
_pointer_holder = [None]
_local = threading.local()
_tokens = {}                       # token -> inspection dict
_budgets = {}                      # (cursor id, turn id) -> actions used
_claims = {}                       # pid -> [cursor id, monotonic of last action]
_rate = collections.deque()        # monotonic times of recent real actions
_positions = {}                    # cursor id -> (x, y) of its last action
_platform = None
_overlay = None
_clock = time.monotonic


def platform():
    global _platform
    if _platform is None:
        _platform = MacPlatform()
    return _platform


def set_overlay(overlay):
    """The pet hands in its on-screen cursor drawer (cursor_overlay.CursorOverlay)."""
    global _overlay
    _overlay = overlay


def _show(cursor, x, y, kind=None):
    if _overlay is None:
        return
    try:
        _overlay.show(cursor["id"], cursor["label"], cursor["color"], x, y, kind)
    except Exception:
        pass                              # drawing never decides whether an action runs


class _Cursor(dict):
    pass


def _cursor_record(cursor_id, label=None, color=None, default_mode=None):
    with _lock:
        known = _cursor_record.registry.get(cursor_id)
        if known is None:
            known = _Cursor(id=cursor_id, label=label or cursor_id.capitalize(),
                            color=color or CURSOR_COLORS.get(cursor_id, HELPER_COLORS[
                                len(_cursor_record.registry) % len(HELPER_COLORS)]),
                            default_mode=default_mode or "pointer")
            _cursor_record.registry[cursor_id] = known
        else:
            if label:
                known["label"] = label
            if color:
                known["color"] = color
            if default_mode:
                known["default_mode"] = default_mode
        return known


_cursor_record.registry = {}


def current_cursor():
    """The cursor of the agent running on this thread — "ayra" unless a helper bound one."""
    return getattr(_local, "cursor", None) or _cursor_record("ayra", label="Ayra")


@contextlib.contextmanager
def cursor(cursor_id, label=None, color=None, default_mode="background"):
    """Bind a cursor of its own to the agent on this thread (subagents' helpers)."""
    previous = getattr(_local, "cursor", None)
    _local.cursor = _cursor_record(cursor_id, label=label, color=color,
                                   default_mode=default_mode)
    try:
        yield _local.cursor
    finally:
        with _lock:
            for pid, (owner, _since) in list(_claims.items()):
                if owner == cursor_id:
                    _claims.pop(pid, None)
        if _overlay is not None:
            try:
                _overlay.hide(cursor_id)
            except Exception:
                pass
        _local.cursor = previous


def _turn_id():
    try:
        import agent_runner
        turn = agent_runner.current_turn_id()
    except Exception:
        turn = None
    return turn or f"thread-{threading.get_ident()}"


# ---------- coordinate math (pure) ----------

def display_scale(display):
    """Backing scale of a display from its mode (pixels / points), or None when the
    two axes disagree or a size is missing — such a display is refused, never guessed."""
    try:
        _x, _y, width, height = display["bounds"]
        pixel_w, pixel_h = display["pixels"]
    except (KeyError, TypeError, ValueError):
        return None
    if not (width and height and pixel_w and pixel_h):
        return None
    sx, sy = float(pixel_w) / float(width), float(pixel_h) / float(height)
    if sx <= 0 or abs(sx - sy) > 0.01:
        return None
    return round(sx, 3)


def inside(bounds, x, y):
    bx, by, bw, bh = bounds
    return bx <= x < bx + bw and by <= y < by + bh


def display_at(displays, x, y):
    for display in displays or ():
        if inside(display["bounds"], x, y):
            return display
    return None


def point_to_pixel(display, x, y):
    scale = display_scale(display)
    if scale is None:
        raise ToolError(f"display {display.get('id')} has no known scale")
    bx, by = display["bounds"][:2]
    return (x - bx) * scale, (y - by) * scale


def pixel_to_point(display, px, py):
    scale = display_scale(display)
    if scale is None:
        raise ToolError(f"display {display.get('id')} has no known scale")
    bx, by = display["bounds"][:2]
    return bx + px / scale, by + py / scale


def image_to_point(image, px, py):
    """A pixel of an inspection's screenshot (as the model saw it) in global points."""
    rx, ry, rw, rh = image["rect"]
    iw, ih = image["size"]
    if not (iw and ih):
        raise ToolError("the inspection's image has no size")
    return rx + px * rw / iw, ry + py * rh / ih


def point_to_image(image, x, y):
    rx, ry, rw, rh = image["rect"]
    iw, ih = image["size"]
    return (x - rx) * iw / rw, (y - ry) * ih / rh


def bounds_close(a, b, tolerance=BOUNDS_TOLERANCE_PT):
    return all(abs(float(p) - float(q)) <= tolerance for p, q in zip(a, b))


def utf16_chunks(text, limit=UNICODE_CHUNK):
    """Text cut into pieces of at most `limit` UTF-16 units, never inside a character."""
    chunk, size = [], 0
    for character in text:
        units = len(character.encode("utf-16-le")) // 2
        if chunk and size + units > limit:
            yield "".join(chunk)
            chunk, size = [], 0
        chunk.append(character)
        size += units
    if chunk:
        yield "".join(chunk)


def parse_combo(combo):
    """"cmd+shift+g" -> (keycode, flags). Keys and modifiers as screen_tools knows them."""
    parts = [part.strip() for part in str(combo or "").lower().split("+")]
    if not parts or not parts[-1]:
        raise ToolError(f"cursor_key: no key in {combo!r}")
    *modifiers, key = parts
    flags = 0
    for modifier in modifiers:
        name = MOD_ALIASES.get(modifier)
        if name is None:
            raise ToolError(f"cursor_key: unknown modifier {modifier!r} in {combo!r}")
        flags |= screen_tools.FLAGS[name]
    key = KEY_ALIASES.get(key, key)
    if key not in screen_tools.KEYCODES:
        raise ToolError(f"cursor_key: unknown key {key!r} in {combo!r}")
    return screen_tools.KEYCODES[key], flags


def modifier_flags(modifiers):
    flags = 0
    for modifier in modifiers or ():
        name = MOD_ALIASES.get(str(modifier).strip().lower())
        if name is None:
            raise ToolError(f"unknown modifier {modifier!r} — use cmd, shift, alt or ctrl")
        flags |= screen_tools.FLAGS[name]
    return flags


# ---------- audit ----------

def _audit(record):
    line = {"ts": datetime.now().astimezone().isoformat(timespec="milliseconds"), **record}
    path = audit_path()
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def _redacted(params):
    """Parameters as the audit keeps them: typed text by length and hash, never verbatim."""
    out = {}
    for key, value in (params or {}).items():
        if key == "text" and isinstance(value, str):
            out[key] = {"chars": len(value),
                        "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]}
        elif key == "actions" and isinstance(value, list):
            out[key] = [_redacted(step) if isinstance(step, dict) else step for step in value]
        else:
            out[key] = value
    return out


def _verify_view(inspection):
    return {"app": inspection["app"], "bundle": inspection["bundle"], "pid": inspection["pid"],
            "window": inspection["window"]["number"], "title": inspection["window"]["title"],
            "bounds": inspection["window"]["bounds"],
            "screenshot": (inspection["image"] or {}).get("sha256")}


# ---------- the shared checks ----------

def _check_kill_switch():
    if os.path.exists(kill_switch_path()):
        raise ToolError(f"UI control is switched off: {kill_switch_path()} exists. Timur "
                        "removes that file to switch it back on.")


def _token(inspect_token, cursor):
    if not isinstance(inspect_token, str) or not inspect_token.strip():
        raise ToolError("no inspect_token — call ui_inspect first; every action needs a "
                        "fresh inspection of the window it acts in")
    with _lock:
        inspection = _tokens.get(inspect_token.strip())
    if inspection is None:
        raise ToolError("unknown inspect_token — call ui_inspect again")
    if _clock() - inspection["created"] > TOKEN_TTL_SEC:
        raise ToolError(f"inspect_token expired ({TOKEN_TTL_SEC:.0f} s) — call ui_inspect again")
    if inspection["cursor"] != cursor["id"]:
        raise ToolError(f"that inspect_token belongs to cursor {inspection['cursor']} — "
                        "inspect with your own cursor")
    return inspection


def _mode(mode, cursor):
    mode = (mode or cursor.get("default_mode") or "pointer").strip().lower()
    if mode not in MODES:
        raise ToolError("mode is 'pointer' (real pointer, window in front) or 'background' "
                        "(posted to the app only)")
    return mode


def _find_window(windows, inspection):
    for window in windows:
        if window["number"] == inspection["window"]["number"] and window["pid"] == inspection["pid"]:
            return window
    return None


def verify(inspection, mode):
    """The inspected window as it is now — or LayoutChanged. Never act on a changed layout."""
    desk = platform()
    window = _find_window(desk.windows(), inspection)
    pinned = inspection["window"]
    if window is None:
        raise LayoutChanged(f"{inspection['app']} window #{pinned['number']} is gone — "
                            "inspect again")
    if pinned["title"] and window["title"] and window["title"] != pinned["title"]:
        raise LayoutChanged(f"{inspection['app']} window changed its title from "
                            f"{pinned['title']!r} to {window['title']!r} — inspect again")
    if not bounds_close(window["bounds"], pinned["bounds"]):
        raise LayoutChanged(f"{inspection['app']} window moved or resized "
                            f"({_fmt_bounds(pinned['bounds'])} → {_fmt_bounds(window['bounds'])})"
                            " — inspect again")
    if mode == "pointer" and desk.frontmost_pid() != inspection["pid"]:
        raise LayoutChanged(f"{inspection['app']} is no longer in front — bring it forward "
                            "(app_open) and inspect again, or use mode='background'")
    return window


def _point(inspection, x, y, coords, label="point"):
    if isinstance(x, bool) or isinstance(y, bool) or not all(
            isinstance(value, (int, float)) for value in (x, y)):
        raise ToolError(f"{label}: x and y must be numbers")
    coords = (coords or "points").lower()
    if coords == "image":
        if not inspection.get("image"):
            raise ToolError("coords='image' needs an inspection with a screenshot — this one "
                            "has none; give global points instead")
        x, y = image_to_point(inspection["image"], float(x), float(y))
    elif coords != "points":
        raise ToolError("coords is 'points' (global, default) or 'image' (screenshot pixels)")
    x, y = float(x), float(y)
    bounds = inspection["window"]["bounds"]
    if not inside(bounds, x, y):
        raise ToolError(f"{label} ({x:.0f}, {y:.0f}) is outside the inspected window "
                        f"{_fmt_bounds(bounds)} — refused")
    display = display_at(platform().displays(), x, y)
    if display is None or display_scale(display) is None:
        raise ToolError(f"{label} ({x:.0f}, {y:.0f}) is not on a display with a known scale "
                        "— refused")
    return x, y


def _budget_and_rate(cursor, count=1):
    """Refuse when this cursor's turn budget or the global rate would be exceeded."""
    now = _clock()
    with _lock:
        key = (cursor["id"], _turn_id())
        used = _budgets.get(key, 0)
        if used + count > MAX_ACTIONS_PER_TURN:
            raise ToolError(f"action budget reached: cursor {cursor['label']} has used {used} "
                            f"of {MAX_ACTIONS_PER_TURN} actions this turn — finish the turn and "
                            "tell Timur what is left")
        while _rate and now - _rate[0] > 1.0:
            _rate.popleft()
        if len(_rate) + 1 > MAX_ACTIONS_PER_SEC:
            raise ToolError(f"rate limit: more than {MAX_ACTIONS_PER_SEC} actions in the last "
                            "second across all cursors — wait a moment and retry")
        _budgets[key] = used + count
        if len(_budgets) > 400:
            for stale in list(_budgets)[:200]:
                _budgets.pop(stale, None)


def _tick_rate(cursor, wait_up_to=1.0):
    """One real action's slot in the global rate; batch steps wait briefly for it."""
    deadline = _clock() + wait_up_to
    while True:
        now = _clock()
        with _lock:
            while _rate and now - _rate[0] > 1.0:
                _rate.popleft()
            if len(_rate) < MAX_ACTIONS_PER_SEC:
                _rate.append(now)
                return
        if now >= deadline:
            raise ToolError(f"rate limit: more than {MAX_ACTIONS_PER_SEC} actions per second "
                            "across all cursors — stopped")
        platform().sleep(0.05)


def _claim(cursor, inspection):
    now = _clock()
    with _lock:
        holder = _claims.get(inspection["pid"])
        if holder and holder[0] != cursor["id"] and now - holder[1] < CLAIM_IDLE_SEC:
            owner = _cursor_record.registry.get(holder[0], {}).get("label", holder[0])
            raise ToolError(f"{inspection['app']} is being driven by cursor {owner} — one "
                            "cursor per app; pick another app or wait")
        _claims[inspection["pid"]] = [cursor["id"], now]


@contextlib.contextmanager
def _pointer(cursor, mode):
    if mode != "pointer":
        yield
        return
    if not _pointer_lock.acquire(timeout=POINTER_WAIT_SEC):
        raise ToolError(f"the real pointer is busy with cursor {_pointer_holder[0]} — use "
                        "mode='background' or retry")
    _pointer_holder[0] = cursor["label"]
    try:
        yield
    finally:
        _pointer_holder[0] = None
        _pointer_lock.release()


# ---------- reading ----------

def _fmt_bounds(bounds):
    x, y, w, h = bounds
    return f"[{x:.0f},{y:.0f} {w:.0f}×{h:.0f}]"


def _own(window):
    return window["pid"] == os.getpid()


def _blocked_reason(bundle):
    return screen_tools.BLOCKED_APPS.get(bundle or "")


def _purge_shots():
    try:
        names = os.listdir(vision.SCREENS_DIR)
    except OSError:
        return
    cutoff = time.time() - SHOT_RETENTION_SEC
    for name in names:
        if not name.startswith(SHOT_PREFIX):
            continue
        path = os.path.join(vision.SCREENS_DIR, name)
        try:
            if os.path.getmtime(path) < cutoff:
                os.unlink(path)
        except OSError:
            pass


def _capture(window_number=None, rect=None):
    """A screenshot no larger than the model takes, with its exact size and hash — or None."""
    desk = platform()
    if not desk.permissions().get("screen_recording"):
        return None
    os.makedirs(vision.SCREENS_DIR, exist_ok=True)
    _purge_shots()
    path = os.path.join(vision.SCREENS_DIR, f"{SHOT_PREFIX}{time.strftime('%Y%m%d-%H%M%S')}-"
                                            f"{uuid.uuid4().hex[:6]}.png")
    if not desk.capture(path, window_number=window_number, rect=rect):
        return None
    size = desk.image_size(path)
    if size and max(size) > vision.MAX_SIDE:
        desk.shrink(path, vision.MAX_SIDE)
        size = desk.image_size(path)
    if not size:
        return None
    with open(path, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    return {"path": path, "size": [int(size[0]), int(size[1])], "sha256": digest}


def _window_view(window, front_pid):
    return {"window": window["number"], "app": window["app"], "bundle": window["bundle"],
            "pid": window["pid"], "title": window["title"] or None,
            "bounds_pt": [round(v, 1) for v in window["bounds"]], "layer": window["layer"],
            "frontmost_app": window["pid"] == front_pid}


@register("ui_windows", danger="read",
          description=("List the windows on screen, front to back: window number, app, bundle "
                       "id, pid, title (only with Screen Recording), bounds in global points, "
                       "layer, and whether its app is in front. Needs no permission."),
          schema={"type": "object",
                  "properties": {"app": {"type": "string",
                                         "description": "Only this app (name or bundle id)."},
                                 "all_layers": {"type": "boolean",
                                                "description": "Include menus, panels and "
                                                               "overlays (layer > 0)."}}})
def ui_windows(app=None, all_layers=False):
    desk = platform()
    front = desk.frontmost_pid()
    wanted = str(app or "").strip().casefold()
    rows = []
    for window in desk.windows():
        if _own(window) or (window["layer"] != 0 and not all_layers):
            continue
        if wanted and wanted not in (window["app"].casefold(), window["bundle"].casefold()):
            continue
        rows.append(_window_view(window, front))
        if len(rows) >= MAX_WINDOWS_LISTED:
            break
    titles = desk.permissions().get("screen_recording")
    head = (f"{len(rows)} window(s), front to back." +
            ("" if titles else " Titles are hidden: Ayra Pet has no Screen Recording "
                               "permission."))
    return head + "\n" + "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)


SETTINGS_PATHS = {
    "accessibility": "System Settings → Privacy & Security → Accessibility → enable "
                     "“Ayra Pet” (~/Applications/Ayra Pet.app), then restart the pet",
    "post_events": "the same switch as Accessibility (macOS files event posting there)",
    "screen_recording": "System Settings → Privacy & Security → Screen & System Audio "
                        "Recording → enable “Ayra Pet”, then restart the pet",
}


@register("ui_permission_check", danger="read",
          description=("Whether Ayra may post mouse/keyboard events (Accessibility) and take "
                       "screenshots (Screen Recording), with the exact System Settings path to "
                       "fix what is missing."),
          schema={"type": "object", "properties": {}})
def ui_permission_check():
    state = platform().permissions()
    lines = []
    for key in ("accessibility", "post_events", "screen_recording"):
        held = bool(state.get(key))
        lines.append(f"{key}: {'granted' if held else 'MISSING'}"
                     + ("" if held else f" — {SETTINGS_PATHS[key]}"))
    lines.append("Kill switch: " + ("ON (UI control refused)" if os.path.exists(kill_switch_path())
                                    else "off") + f" ({kill_switch_path()})")
    lines.append("macOS grants these to Ayra Pet.app (the launcher), never to Python; they "
                 "cannot be granted by a program.")
    return "\n".join(lines)


def _target_window(desk, app=None, window=None):
    windows = [w for w in desk.windows() if not _own(w)]
    if window is not None:
        if isinstance(window, bool) or not isinstance(window, int):
            raise ToolError("window must be a window number from ui_windows")
        match = next((w for w in windows if w["number"] == window), None)
        if match is None:
            raise ToolError(f"no window #{window} on screen — list them with ui_windows")
        return match
    if app:
        wanted = str(app).strip().casefold()
        layer0 = [w for w in windows if w["layer"] == 0
                  and wanted in (w["app"].casefold(), w["bundle"].casefold())]
        if not layer0:
            raise ToolError(f"no window of {app!r} on screen")
        return layer0[0]
    front = desk.frontmost_pid()
    mine = [w for w in windows if w["layer"] == 0 and w["pid"] == front]
    if not mine:
        mine = [w for w in windows if w["layer"] == 0]
    if not mine:
        raise ToolError("no window on screen to inspect")
    return mine[0]


@register("ui_inspect", danger="read",
          description=("Pin one window before acting in it (the first phase of every cursor "
                       "action): returns an inspect_token valid 60 s, the window's bounds in "
                       "global points, the frontmost app, the display scale and the "
                       "image→point transform, plus a screenshot you can see (Screen Recording "
                       "needed) and, with elements=true, the clickable elements with their "
                       "centre points. Default target: the app in front. To act in a context "
                       "menu or dialog that opened, inspect that window by number."),
          schema={"type": "object",
                  "properties": {"app": {"type": "string", "description": "App name or bundle id."},
                                 "window": {"type": "integer",
                                            "description": "Window number from ui_windows."},
                                 "image": {"type": "boolean",
                                           "description": "Attach a screenshot (default true)."},
                                 "elements": {"type": "boolean",
                                              "description": "List clickable elements with "
                                                             "centre points (Accessibility)."}}})
def ui_inspect(app=None, window=None, image=True, elements=False):
    desk = platform()
    target = _target_window(desk, app=app, window=window)
    reason = _blocked_reason(target["bundle"])
    if reason:
        raise ToolError(f"{target['app'] or target['bundle']} is off limits to Ayra ({reason})")
    cursor = current_cursor()
    front = desk.frontmost_pid()
    x, y, w, h = target["bounds"]
    display = display_at(desk.displays(), x + w / 2, y + h / 2)
    scale = display_scale(display) if display else None
    shot = _capture(window_number=target["number"]) if image else None
    title = target["title"]
    if not title and desk.permissions().get("accessibility"):
        title = desk.ax_window_title(target["pid"], target["bounds"]) or ""
    inspection = {
        "token": uuid.uuid4().hex[:16], "cursor": cursor["id"], "created": _clock(),
        "pid": target["pid"], "bundle": target["bundle"], "app": target["app"],
        "window": {"number": target["number"], "title": title, "bounds": list(target["bounds"]),
                   "layer": target["layer"]},
        "frontmost": target["pid"] == front,
        "display": None if display is None else {"id": display["id"],
                                                 "bounds": list(display["bounds"]),
                                                 "scale": scale},
        "image": None if shot is None else {**shot, "rect": list(target["bounds"])},
    }
    with _lock:
        for stale in [t for t, i in _tokens.items() if _clock() - i["created"] > TOKEN_TTL_SEC]:
            _tokens.pop(stale, None)
        _tokens[inspection["token"]] = inspection
    found = []
    if elements:
        if not desk.permissions().get("accessibility"):
            found = None
        else:
            found = desk.ax_elements(target["pid"], target["bounds"], MAX_ELEMENTS)
    lines = [f"inspect_token: {inspection['token']} (valid {TOKEN_TTL_SEC:.0f} s, cursor "
             f"{cursor['label']})",
             f"Window #{target['number']} of {target['app']} ({target['bundle'] or 'no bundle'}, "
             f"pid {target['pid']}) “{title or '—'}” at {_fmt_bounds(target['bounds'])} pt, "
             f"layer {target['layer']}; " + ("its app is in front." if inspection["frontmost"]
                                             else "its app is NOT in front (pointer mode "
                                                  "needs it in front)."),
             "Display: " + ("none with a known scale — actions here are refused" if not scale
                            else f"#{display['id']} {_fmt_bounds(display['bounds'])} pt at "
                                 f"{scale}x (1 pt = {scale} px)")]
    if shot is not None:
        iw, ih = shot["size"]
        lines.append(f"Screenshot {iw}×{ih} px of the window, sha256 {shot['sha256'][:12]}. "
                     f"Transform: point = ({x:.1f} + px × {w / iw:.4f}, {y:.1f} + py × "
                     f"{h / ih:.4f}); or pass coords='image' with the pixel you see.")
    elif image:
        lines.append("No screenshot: Ayra Pet has no Screen Recording permission "
                     "(ui_permission_check). Use elements=true or screen_read for targets.")
    if found is None:
        lines.append("No elements: Ayra Pet has no Accessibility permission.")
    elif elements:
        lines.append(f"{len(found)} clickable element(s), centre in global points:")
        lines.extend(f"  {e['role']} “{e['label']}” at ({e['center'][0]:.0f}, "
                     f"{e['center'][1]:.0f})" for e in found)
    _audit({"tool": "ui_inspect", "cursor": cursor["id"], "result": "inspected",
            "verify": _verify_view(inspection)})
    text = "\n".join(lines)
    if shot is not None:
        text += f"\n{SCREEN_MARK}{shot['path']}{SCREEN_MARK_END}"
    return text


@register("ui_zoom", danger="read",
          description=("A closer screenshot of a region (global points) for reading small "
                       "text or picking an exact point. Needs Screen Recording."),
          schema={"type": "object",
                  "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                 "width": {"type": "number"}, "height": {"type": "number"}},
                  "required": ["x", "y", "width", "height"]})
def ui_zoom(x, y, width, height):
    values = (x, y, width, height)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        raise ToolError("ui_zoom: x, y, width and height must be numbers")
    if width < 4 or height < 4:
        raise ToolError("ui_zoom: the region must be at least 4×4 pt")
    if display_at(platform().displays(), x, y) is None:
        raise ToolError("ui_zoom: the region does not start on a display")
    shot = _capture(rect=(int(x), int(y), int(width), int(height)))
    if shot is None:
        raise ToolError("ui_zoom: no screenshot — Ayra Pet needs Screen Recording "
                        "(ui_permission_check)")
    iw, ih = shot["size"]
    return (f"Zoom of [{x:.0f},{y:.0f} {width:.0f}×{height:.0f}] pt: {iw}×{ih} px. A pixel "
            f"(px, py) here is the point ({x:.1f} + px × {width / iw:.4f}, {y:.1f} + py × "
            f"{height / ih:.4f}).\n{SCREEN_MARK}{shot['path']}{SCREEN_MARK_END}")


@register("ui_cursor_position", danger="read",
          description="Where the real mouse pointer is, and where each of Ayra's cursors last acted.",
          schema={"type": "object", "properties": {}})
def ui_cursor_position():
    x, y = platform().cursor_location()
    lines = [f"Real pointer: ({x:.0f}, {y:.0f}) pt"]
    with _lock:
        for cursor_id, (cx, cy) in _positions.items():
            label = _cursor_record.registry.get(cursor_id, {}).get("label", cursor_id)
            lines.append(f"Cursor {label}: last at ({cx:.0f}, {cy:.0f}) pt")
    return "\n".join(lines)


@register("ui_wait_for", danger="read",
          description=("Wait until a window appears (or disappears with gone=true): by app and/or "
                       "title text. Returns the window and its bounds, or says it timed out."),
          schema={"type": "object",
                  "properties": {"app": {"type": "string"},
                                 "title_contains": {"type": "string"},
                                 "gone": {"type": "boolean"},
                                 "timeout_ms": {"type": "integer", "minimum": 100,
                                                "maximum": MAX_WAIT_MS}}})
def ui_wait_for(app=None, title_contains=None, gone=False, timeout_ms=5000):
    if not app and not title_contains:
        raise ToolError("ui_wait_for: give app and/or title_contains")
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
        raise ToolError("ui_wait_for: timeout_ms must be an integer")
    timeout = min(max(timeout_ms, 100), MAX_WAIT_MS) / 1000.0
    desk = platform()
    wanted_app = str(app or "").strip().casefold()
    wanted_title = str(title_contains or "").strip().casefold()
    use_ax = bool(wanted_title) and not desk.permissions().get("screen_recording") \
        and desk.permissions().get("accessibility")
    deadline = _clock() + timeout
    while True:
        front = desk.frontmost_pid()
        match = None
        for window in desk.windows():
            if _own(window):
                continue
            if wanted_app and wanted_app not in (window["app"].casefold(),
                                                 window["bundle"].casefold()):
                continue
            title = window["title"]
            if wanted_title and not title and use_ax:
                title = desk.ax_window_title(window["pid"], window["bounds"]) or ""
            if wanted_title and wanted_title not in (title or "").casefold():
                continue
            match = dict(window, title=title)
            break
        if (match is not None) != bool(gone):
            if gone:
                return "Gone: no matching window is on screen any more."
            return "Found: " + json.dumps(_window_view(match, front), ensure_ascii=False)
        if _clock() >= deadline:
            return (f"Timed out after {timeout_ms} ms — " +
                    ("a matching window is still there." if gone else
                     "no matching window" + ("" if desk.permissions().get("screen_recording")
                                             or use_ax else
                                             " (titles are hidden without Screen Recording)")
                     + "."))
        desk.sleep(0.2)


# ---------- acting ----------

def _new_windows(before, pid):
    """Windows of `pid` that appeared since `before` (context menus, dialogs, sheets)."""
    known = {w["number"] for w in before}
    return [w for w in platform().windows() if w["pid"] == pid and w["number"] not in known]


def _after_note(before, inspection):
    platform().sleep(SETTLE_SEC)
    fresh = _new_windows(before, inspection["pid"])
    parts = []
    if fresh:
        parts.append("New window(s) of " + inspection["app"] + ": " + ", ".join(
            f"#{w['number']} layer {w['layer']} {_fmt_bounds(w['bounds'])}" for w in fresh[:5])
            + " — a menu or dialog; ui_inspect(window=<number>) to act in it.")
    front = platform().frontmost_pid()
    if front != inspection["pid"]:
        parts.append(f"The app in front is now pid {front}.")
    return (" " + " ".join(parts)) if parts else ""


def _plan_click(inspection, step):
    button = str(step.get("button") or "left").lower()
    if button not in BUTTONS:
        raise ToolError("button is left, right or middle")
    clicks = step.get("clicks", 1)
    if isinstance(clicks, bool) or not isinstance(clicks, int) or not 1 <= clicks <= 3:
        raise ToolError("clicks is 1, 2 or 3")
    x, y = _point(inspection, step.get("x"), step.get("y"), step.get("coords"))
    flags = modifier_flags(step.get("modifiers"))
    words = {1: "", 2: "double-", 3: "triple-"}[clicks]
    mods = "+".join(step.get("modifiers") or [])
    verb = f"{(mods + '+') if mods else ''}{words}{button}-click"
    return {"kind": "click", "verb": verb, "button": button, "clicks": clicks,
            "point": (x, y), "flags": flags}


def _plan_move(inspection, step):
    x, y = _point(inspection, step.get("x"), step.get("y"), step.get("coords"))
    return {"kind": "move", "verb": "move", "point": (x, y)}


def _plan_drag(inspection, step):
    start, end = step.get("start"), step.get("end")
    for name, value in (("start", start), ("end", end)):
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ToolError(f"cursor_drag: {name} is [x, y]")
    a = _point(inspection, start[0], start[1], step.get("coords"), "start")
    b = _point(inspection, end[0], end[1], step.get("coords"), "end")
    duration = step.get("duration_ms", 300)
    if isinstance(duration, bool) or not isinstance(duration, int) or not 50 <= duration <= 5000:
        raise ToolError("cursor_drag: duration_ms is 50-5000")
    button = str(step.get("button") or "left").lower()
    if button not in BUTTONS:
        raise ToolError("button is left, right or middle")
    return {"kind": "drag", "verb": f"{button}-drag", "point": a, "end": b,
            "duration": duration / 1000.0, "button": button,
            "flags": modifier_flags(step.get("modifiers"))}


def _plan_scroll(inspection, step):
    dx, dy = step.get("dx", 0), step.get("dy", 0)
    direction = step.get("direction")
    if direction:
        amount = step.get("amount", 3)
        if isinstance(amount, bool) or not isinstance(amount, int) or not 1 <= amount <= 50:
            raise ToolError("cursor_scroll: amount is 1-50 lines")
        dx, dy = {"up": (0, -amount), "down": (0, amount), "left": (-amount, 0),
                  "right": (amount, 0)}.get(str(direction).lower(), (None, None))
        if dx is None:
            raise ToolError("cursor_scroll: direction is up, down, left or right")
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (dx, dy)) or not (dx or dy):
        raise ToolError("cursor_scroll: give direction+amount, or whole-line dx/dy "
                        "(dy > 0 scrolls down, dx > 0 right)")
    if abs(dx) > 50 or abs(dy) > 50:
        raise ToolError("cursor_scroll: at most 50 lines per call")
    if step.get("x") is None and step.get("y") is None:
        bx, by, bw, bh = inspection["window"]["bounds"]
        x, y = _point(inspection, bx + bw / 2, by + bh / 2, "points")
    else:
        x, y = _point(inspection, step.get("x"), step.get("y"), step.get("coords"))
    return {"kind": "scroll", "verb": f"scroll dx={dx} dy={dy}", "point": (x, y),
            "dx": dx, "dy": dy}


def _plan_type(inspection, step):
    text = step.get("text")
    if not isinstance(text, str) or not text:
        raise ToolError("cursor_type: text must be a non-empty string")
    if len(text) > MAX_TYPE_CHARS:
        raise ToolError(f"cursor_type: at most {MAX_TYPE_CHARS} characters per call")
    return {"kind": "type", "verb": f"type {len(text)} character(s)",
            "text": text.replace("\r\n", "\n").replace("\r", "\n"), "point": None}


def _plan_key(inspection, step):
    combos = [part for part in str(step.get("combo") or "").split() if part]
    if not combos:
        raise ToolError("cursor_key: give a combo such as 'cmd+shift+g', 'return' or 'esc'")
    parsed = [parse_combo(combo) for combo in combos]
    repeat = step.get("repeat", 1)
    if isinstance(repeat, bool) or not isinstance(repeat, int) or not 1 <= repeat <= 20:
        raise ToolError("cursor_key: repeat is 1-20")
    hold = step.get("hold_ms", 0)
    if isinstance(hold, bool) or not isinstance(hold, int) or not 0 <= hold <= 3000:
        raise ToolError("cursor_key: hold_ms is 0-3000")
    return {"kind": "key", "verb": f"press {' '.join(combos)}" + (f" ×{repeat}" if repeat > 1
                                                                  else ""),
            "keys": parsed, "repeat": repeat, "hold": hold / 1000.0, "point": None}


def _plan_wait(_inspection, step):
    ms = step.get("ms", 500)
    if isinstance(ms, bool) or not isinstance(ms, int) or not 0 <= ms <= 5000:
        raise ToolError("wait: ms is 0-5000")
    return {"kind": "wait", "verb": f"wait {ms} ms", "seconds": ms / 1000.0, "point": None}


PLANNERS = {"click": _plan_click, "move": _plan_move, "drag": _plan_drag,
            "scroll": _plan_scroll, "type": _plan_type, "key": _plan_key, "wait": _plan_wait}


def _describe(plan, inspection, mode, cursor):
    where = ""
    if plan.get("point"):
        x, y = plan["point"]
        where = f" at ({x:.0f}, {y:.0f}) pt"
        if inspection.get("image"):
            px, py = point_to_image(inspection["image"], x, y)
            where += f" [image px ({px:.0f}, {py:.0f})]"
        if plan["kind"] == "drag":
            ex, ey = plan["end"]
            where += f" to ({ex:.0f}, {ey:.0f}) pt"
    window = inspection["window"]
    return (f"{plan['verb']}{where} in {inspection['app']} window #{window['number']} "
            f"“{window['title'] or '—'}” {_fmt_bounds(window['bounds'])}, {mode} mode, "
            f"cursor {cursor['label']}")


def _background_problem(plan):
    """Why a planned step cannot run in background mode, or ""."""
    if plan["kind"] in ("drag", "scroll"):
        return f"{plan['kind']} needs mode='pointer' (a background app ignores posted mouse events)"
    if plan["kind"] == "click" and plan["button"] == "middle":
        return "the middle button needs mode='pointer'"
    if plan["kind"] == "click" and plan["flags"]:
        return "modifier clicks need mode='pointer'"
    return ""


def _execute(plan, inspection, mode, cursor):
    """Post one planned action. Pointer mode: through the HID tap; background: to the pid."""
    desk = platform()
    pid = inspection["pid"] if mode == "background" else None
    number = inspection["window"]["number"]
    kind = plan["kind"]
    if kind == "wait":
        desk.sleep(plan["seconds"])
        return
    if plan.get("point"):
        x, y = plan["point"]
        _show(cursor, x, y, plan.get("button") if kind == "click" else kind)
        desk.sleep(GLIDE_SEC if _overlay is not None else 0)
        with _lock:
            _positions[cursor["id"]] = (x, y)
    elif cursor["id"] in _positions:                # typing and keys pulse where it last was
        _show(cursor, *_positions[cursor["id"]], kind)
    if kind == "move":
        if mode == "pointer":                     # background: only the drawn cursor moves
            desk.mouse(MOUSE_MOVED, x, y, 0, 1, 0, None, number)
    elif kind == "click" and mode == "background":
        plan["outcome"] = desk.ax_click(inspection["pid"], x, y, plan["button"], plan["clicks"])
    elif kind == "click":
        down, up, _drag, button = EVENTS[plan["button"]]
        desk.mouse(MOUSE_MOVED, x, y, 0, 1, plan["flags"], pid, number)
        desk.sleep(0.04)                          # let the window server see the pointer arrive
        for count in range(1, plan["clicks"] + 1):
            desk.mouse(down, x, y, button, count, plan["flags"], pid, number)
            desk.sleep(0.03)
            desk.mouse(up, x, y, button, count, plan["flags"], pid, number)
            if count < plan["clicks"]:
                desk.sleep(0.03)
    elif kind == "drag":
        down, up, dragged, button = EVENTS[plan["button"]]
        (sx, sy), (ex, ey) = plan["point"], plan["end"]
        steps = max(8, int(plan["duration"] / 0.016))
        desk.mouse(MOUSE_MOVED, sx, sy, 0, 1, plan["flags"], pid, number)
        desk.mouse(down, sx, sy, button, 1, plan["flags"], pid, number)
        for index in range(1, steps + 1):
            fraction = index / steps
            px, py = sx + (ex - sx) * fraction, sy + (ey - sy) * fraction
            desk.mouse(dragged, px, py, button, 1, plan["flags"], pid, number)
            if index % 4 == 0:
                _show(cursor, px, py, "drag")
            desk.sleep(plan["duration"] / steps)
        desk.mouse(up, ex, ey, button, 1, plan["flags"], pid, number)
        with _lock:
            _positions[cursor["id"]] = (ex, ey)
    elif kind == "scroll":
        desk.scroll(x, y, plan["dy"], plan["dx"], pid)
    elif kind == "type":
        for piece in re.split(r"(\n|\t)", plan["text"]):
            if piece == "\n":
                desk.key(screen_tools.KEYCODES["return"], True, 0, pid)
                desk.key(screen_tools.KEYCODES["return"], False, 0, pid)
            elif piece == "\t":
                desk.key(screen_tools.KEYCODES["tab"], True, 0, pid)
                desk.key(screen_tools.KEYCODES["tab"], False, 0, pid)
            else:
                for chunk in utf16_chunks(piece):
                    desk.unicode(chunk, pid)
    elif kind == "key":
        for _round in range(plan["repeat"]):
            for keycode, flags in plan["keys"]:
                desk.key(keycode, True, flags, pid)
                if plan["hold"]:
                    desk.sleep(plan["hold"])
                desk.key(keycode, False, flags, pid)
                desk.sleep(0.02)


def _run_action(tool, params, steps, inspect_token, mode, confirm):
    """The pipeline every action tool shares: token → verify → plan → (dry run | act)."""
    _check_kill_switch()                         # every cursor tool refuses, dry runs included
    cursor = current_cursor()
    inspection = _token(inspect_token, cursor)
    mode = _mode(mode, cursor)
    verify(inspection, mode)
    plans = []
    for number, step in enumerate(steps, 1):
        name = step.get("action")
        planner = PLANNERS.get(name)
        if planner is None:
            raise ToolError(f"step {number}: unknown action {name!r} — use "
                            f"{', '.join(sorted(PLANNERS))}")
        try:
            plans.append(planner(inspection, step))
        except ToolError as exc:
            raise ToolError(f"step {number}: {exc}" if len(steps) > 1 else str(exc)) from None
    if mode == "background":
        for number, plan in enumerate(plans, 1):
            problem = _background_problem(plan)
            if problem:
                raise ToolError((f"step {number}: " if len(plans) > 1 else "") + problem)
    described = [_describe(plan, inspection, mode, cursor) for plan in plans]
    record = {"tool": tool, "cursor": cursor["id"], "mode": mode, "params": _redacted(params),
              "verify": _verify_view(inspection)}
    if not confirm:
        _audit({**record, "result": "dry_run"})
        return ("DRY RUN — nothing was posted. Would " + "; then ".join(described)
                + ". Repeat with confirm=true to do it.")
    real = sum(1 for plan in plans if plan["kind"] != "wait")
    _budget_and_rate(cursor, real)
    _claim(cursor, inspection)
    done = []
    before = platform().windows()
    try:
        with _pointer(cursor, mode):
            for index, plan in enumerate(plans):
                if tools.cancel_requested():
                    raise ToolError("stopped (Esc)")
                if index:
                    _check_kill_switch()
                    verify(inspection, mode)          # a click may have changed the layout
                if plan["kind"] != "wait":
                    _tick_rate(cursor, wait_up_to=1.0 if index else 0.0)
                _execute(plan, inspection, mode, cursor)
                done.append(described[index] + (f" → {plan['outcome']}" if plan.get("outcome")
                                                else ""))
                with _lock:
                    if inspection["pid"] in _claims:
                        _claims[inspection["pid"]][1] = _clock()
    except ToolError as exc:
        _audit({**record, "result": "stopped", "done": len(done), "error": str(exc)})
        finished = ("Done before it stopped: " + "; ".join(done) + ". ") if done else ""
        raise ToolError(f"{finished}{exc}") from None
    except Exception as exc:                     # a platform failure mid-action
        _audit({**record, "result": "error", "done": len(done), "error": repr(exc)})
        raise ToolError(f"{tool} failed after {len(done)} step(s): {exc}") from None
    note = _after_note(before, inspection)
    _audit({**record, "result": "posted", "done": len(done)})
    return "Done: " + "; then ".join(done) + "." + note


_TOKEN_PROP = {"type": "string", "description": "From ui_inspect, at most 60 s old."}
_MODE_PROP = {"type": "string", "enum": list(MODES),
              "description": "pointer (default): the real pointer, window in front, everything "
                             "works. background: Timur keeps his pointer and the window may be "
                             "behind — clicks press the element under the point (right = its "
                             "context menu), typing and keys reach the app; no drag, scroll, "
                             "middle button or modifier clicks."}
_CONFIRM_PROP = {"type": "boolean",
                 "description": "false (default) = dry run, nothing is posted."}
_COORDS_PROP = {"type": "string", "enum": ["points", "image"],
                "description": "points (default): global screen points. image: pixels of the "
                               "inspection's screenshot."}
_MODS_PROP = {"type": "array", "items": {"type": "string",
                                         "enum": ["cmd", "shift", "alt", "ctrl"]}}


@register("cursor_click", danger="write",
          description=("Click at a point in the inspected window: left, right (context menu) or "
                       "middle button, 1-3 clicks (double/triple), optional modifier keys."),
          schema={"type": "object",
                  "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                 "button": {"type": "string", "enum": list(BUTTONS)},
                                 "clicks": {"type": "integer", "minimum": 1, "maximum": 3},
                                 "modifiers": _MODS_PROP, "coords": _COORDS_PROP,
                                 "inspect_token": _TOKEN_PROP, "mode": _MODE_PROP,
                                 "confirm": _CONFIRM_PROP},
                  "required": ["x", "y", "inspect_token"]})
def cursor_click(x, y, inspect_token, button="left", clicks=1, modifiers=None, coords=None,
                 mode=None, confirm=False):
    params = {"x": x, "y": y, "button": button, "clicks": clicks, "modifiers": modifiers or [],
              "coords": coords}
    return _run_action("cursor_click", params, [{"action": "click", **params}],
                       inspect_token, mode, confirm is True)


@register("cursor_move", danger="write",
          description="Move the cursor to a point in the inspected window (hover).",
          schema={"type": "object",
                  "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                 "coords": _COORDS_PROP, "inspect_token": _TOKEN_PROP,
                                 "mode": _MODE_PROP, "confirm": _CONFIRM_PROP},
                  "required": ["x", "y", "inspect_token"]})
def cursor_move(x, y, inspect_token, coords=None, mode=None, confirm=False):
    params = {"x": x, "y": y, "coords": coords}
    return _run_action("cursor_move", params, [{"action": "move", **params}],
                       inspect_token, mode, confirm is True)


@register("cursor_drag", danger="write",
          description=("Press at start, move to end over duration_ms, release — both points in "
                       "the inspected window (sliders, selections, moving items)."),
          schema={"type": "object",
                  "properties": {"start": {"type": "array", "items": {"type": "number"},
                                           "minItems": 2, "maxItems": 2},
                                 "end": {"type": "array", "items": {"type": "number"},
                                         "minItems": 2, "maxItems": 2},
                                 "duration_ms": {"type": "integer", "minimum": 50,
                                                 "maximum": 5000},
                                 "button": {"type": "string", "enum": list(BUTTONS)},
                                 "modifiers": _MODS_PROP, "coords": _COORDS_PROP,
                                 "inspect_token": _TOKEN_PROP, "mode": _MODE_PROP,
                                 "confirm": _CONFIRM_PROP},
                  "required": ["start", "end", "inspect_token"]})
def cursor_drag(start, end, inspect_token, duration_ms=300, button="left", modifiers=None,
                coords=None, mode=None, confirm=False):
    params = {"start": start, "end": end, "duration_ms": duration_ms, "button": button,
              "modifiers": modifiers or [], "coords": coords}
    return _run_action("cursor_drag", params, [{"action": "drag", **params}],
                       inspect_token, mode, confirm is True)


@register("cursor_scroll", danger="write",
          description=("Scroll in the inspected window: direction up/down/left/right with amount "
                       "in lines (default 3), or dx/dy in lines (dy > 0 = down); at x/y or the "
                       "window's centre."),
          schema={"type": "object",
                  "properties": {"direction": {"type": "string",
                                               "enum": ["up", "down", "left", "right"]},
                                 "amount": {"type": "integer", "minimum": 1, "maximum": 50},
                                 "dx": {"type": "integer"}, "dy": {"type": "integer"},
                                 "x": {"type": "number"}, "y": {"type": "number"},
                                 "coords": _COORDS_PROP, "inspect_token": _TOKEN_PROP,
                                 "mode": _MODE_PROP, "confirm": _CONFIRM_PROP},
                  "required": ["inspect_token"]})
def cursor_scroll(inspect_token, direction=None, amount=3, dx=0, dy=0, x=None, y=None,
                  coords=None, mode=None, confirm=False):
    params = {"direction": direction, "amount": amount, "dx": dx, "dy": dy, "x": x, "y": y,
              "coords": coords}
    return _run_action("cursor_scroll", params, [{"action": "scroll", **params}],
                       inspect_token, mode, confirm is True)


@register("cursor_type", danger="write",
          description=("Type text (any Unicode; newline = Return, tab = Tab) into what has "
                       "focus in the inspected app — click the field first. Never into a "
                       "password field."),
          schema={"type": "object",
                  "properties": {"text": {"type": "string"}, "inspect_token": _TOKEN_PROP,
                                 "mode": _MODE_PROP, "confirm": _CONFIRM_PROP},
                  "required": ["text", "inspect_token"]})
def cursor_type(text, inspect_token, mode=None, confirm=False):
    _refuse_secure_focus(inspect_token)
    params = {"text": text}
    return _run_action("cursor_type", params, [{"action": "type", **params}],
                       inspect_token, mode, confirm is True)


@register("cursor_key", danger="write",
          description=("Press keys in the inspected app: 'return', 'esc', 'tab', arrows, 'f5', "
                       "combinations like 'cmd+shift+g' — several separated by spaces; repeat "
                       "and hold_ms optional."),
          schema={"type": "object",
                  "properties": {"combo": {"type": "string"},
                                 "repeat": {"type": "integer", "minimum": 1, "maximum": 20},
                                 "hold_ms": {"type": "integer", "minimum": 0, "maximum": 3000},
                                 "inspect_token": _TOKEN_PROP, "mode": _MODE_PROP,
                                 "confirm": _CONFIRM_PROP},
                  "required": ["combo", "inspect_token"]})
def cursor_key(combo, inspect_token, repeat=1, hold_ms=0, mode=None, confirm=False):
    params = {"combo": combo, "repeat": repeat, "hold_ms": hold_ms}
    return _run_action("cursor_key", params, [{"action": "key", **params}],
                       inspect_token, mode, confirm is True)


@register("cursor_batch", danger="write",
          description=("Run up to 100 steps in order with one inspection: each step is "
                       "{action: click|move|drag|scroll|type|key|wait, …the same fields as the "
                       "single tools}. The window is re-checked before every step; the batch "
                       "stops at the first problem and says what was done."),
          schema={"type": "object",
                  "properties": {"actions": {"type": "array", "minItems": 1,
                                             "maxItems": MAX_BATCH_STEPS,
                                             "items": {"type": "object"}},
                                 "inspect_token": _TOKEN_PROP, "mode": _MODE_PROP,
                                 "confirm": _CONFIRM_PROP},
                  "required": ["actions", "inspect_token"]})
def cursor_batch(actions, inspect_token, mode=None, confirm=False):
    if not isinstance(actions, list) or not actions:
        raise ToolError("cursor_batch: actions is a list of steps")
    if len(actions) > MAX_BATCH_STEPS:
        raise ToolError(f"cursor_batch: at most {MAX_BATCH_STEPS} steps")
    if any(not isinstance(step, dict) for step in actions):
        raise ToolError("cursor_batch: every step is an object with an 'action'")
    if any(step.get("action") == "type" for step in actions):
        _refuse_secure_focus(inspect_token)
    return _run_action("cursor_batch", {"actions": actions}, actions, inspect_token, mode,
                       confirm is True)


def _refuse_secure_focus(inspect_token):
    inspection = _tokens.get(inspect_token) if isinstance(inspect_token, str) else None
    if inspection is None:
        return                                    # _run_action explains the token problem
    desk = platform()
    if desk.permissions().get("accessibility") and desk.focus_is_secure(inspection["pid"]):
        raise ToolError("the focused field is a password field — Ayra never types into one")


@register("ui_selftest", danger="write",
          description=("Prove the coordinate transform: move the real pointer to a point, read "
                       "the pointer back, compare, and put it back. Run it first after the "
                       "Accessibility grant."),
          schema={"type": "object",
                  "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                 "confirm": _CONFIRM_PROP}})
def ui_selftest(x=None, y=None, confirm=False):
    desk = platform()
    displays = desk.displays()
    if x is None or y is None:
        main = next((d for d in displays if d.get("main")), displays[0] if displays else None)
        if main is None:
            raise ToolError("ui_selftest: no display found")
        bx, by, bw, bh = main["bounds"]
        x, y = bx + bw / 2, by + bh / 2
    display = display_at(displays, x, y)
    if display is None or display_scale(display) is None:
        raise ToolError(f"ui_selftest: ({x}, {y}) is not on a display with a known scale")
    px, py = point_to_pixel(display, x, y)
    transform = (f"display #{display['id']} {_fmt_bounds(display['bounds'])} at "
                 f"{display_scale(display)}x: ({x:.0f}, {y:.0f}) pt = pixel ({px:.0f}, {py:.0f})")
    cursor = current_cursor()
    _check_kill_switch()
    if confirm is not True:
        _audit({"tool": "ui_selftest", "cursor": cursor["id"], "result": "dry_run",
                "params": {"x": x, "y": y}})
        return f"DRY RUN — would move the pointer to ({x:.0f}, {y:.0f}) and read it back; {transform}."
    if not desk.permissions().get("post_events"):
        raise ToolError("ui_selftest: Ayra may not post events — " + SETTINGS_PATHS["accessibility"])
    _budget_and_rate(cursor)
    _tick_rate(cursor, 0.0)
    with _pointer(cursor, "pointer"):
        original = desk.cursor_location()
        desk.mouse(MOUSE_MOVED, x, y, 0, 1, 0, None, None)
        desk.sleep(0.08)
        got = desk.cursor_location()
        desk.mouse(MOUSE_MOVED, original[0], original[1], 0, 1, 0, None, None)
    ok = abs(got[0] - x) <= 0.5 and abs(got[1] - y) <= 0.5
    _audit({"tool": "ui_selftest", "cursor": cursor["id"], "result": "pass" if ok else "fail",
            "params": {"x": x, "y": y}, "read_back": got, "transform": transform})
    if not ok:
        raise ToolError(f"ui_selftest FAILED: asked ({x:.1f}, {y:.1f}), the pointer reports "
                        f"({got[0]:.1f}, {got[1]:.1f}); {transform}")
    return f"ui_selftest passed: pointer reached ({got[0]:.1f}, {got[1]:.1f}); {transform}; restored."


# ---------- the approval gate's view (permissions.py calls this) ----------

def gate(tool_name, args):
    """What a real action needs from the conversation: {"grant", "label"}; {"deny"} when
    it is refused anyway; None when the tool itself will explain (bad token)."""
    if os.path.exists(kill_switch_path()):
        return {"deny": "UI control is switched off (kill switch)"}
    if tool_name == "ui_selftest":
        return {"grant": SELFTEST_GRANT, "label": "the mouse pointer (self-test)"}
    token = (args or {}).get("inspect_token")
    with _lock:
        inspection = _tokens.get(token) if isinstance(token, str) else None
    if inspection is None:
        return None
    reason = _blocked_reason(inspection["bundle"])
    if reason:
        return {"deny": f"{inspection['app']} is off limits to Ayra ({reason})"}
    key = inspection["bundle"] or f"pid:{inspection['pid']}"
    return {"grant": GRANT_PREFIX + key, "label": inspection["app"] or key}


permissions.ui_gate = gate


# ---------- the platform ----------

class MacPlatform:
    """Quartz events, CGWindowList, CGDisplay and screencapture. Imported lazily so the
    module loads anywhere; the pet's process holds the TCC grants (Ayra Pet.app)."""

    def __init__(self):
        import ApplicationServices as AX
        import Quartz
        from AppKit import NSRunningApplication, NSWorkspace
        self.AX, self.Q = AX, Quartz
        self.NSRunningApplication = NSRunningApplication
        self.workspace = NSWorkspace.sharedWorkspace()
        self._bundles = {}
        self._fields = (getattr(Quartz, "kCGMouseEventWindowUnderMousePointer", 91),
                        getattr(Quartz, "kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent",
                                92))

    def _bundle(self, pid):
        if pid not in self._bundles:
            if len(self._bundles) > 500:
                self._bundles.clear()
            app = self.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            self._bundles[pid] = (app.bundleIdentifier() or "") if app is not None else ""
        return self._bundles[pid]

    def windows(self):
        Q = self.Q
        infos = Q.CGWindowListCopyWindowInfo(
            Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements,
            Q.kCGNullWindowID) or []
        out = []
        for z, info in enumerate(infos):
            box = info.get("kCGWindowBounds") or {}
            pid = int(info.get("kCGWindowOwnerPID") or 0)
            out.append({"number": int(info.get("kCGWindowNumber") or 0), "pid": pid,
                        "app": str(info.get("kCGWindowOwnerName") or ""),
                        "bundle": self._bundle(pid),
                        "title": str(info.get("kCGWindowName") or ""),
                        "bounds": (float(box.get("X", 0)), float(box.get("Y", 0)),
                                   float(box.get("Width", 0)), float(box.get("Height", 0))),
                        "layer": int(info.get("kCGWindowLayer") or 0), "z": z})
        return out

    def frontmost_pid(self):
        app = self.workspace.frontmostApplication()
        return int(app.processIdentifier()) if app is not None else None

    def displays(self):
        Q = self.Q
        _error, ids, count = Q.CGGetActiveDisplayList(32, None, None)
        out = []
        for display in list(ids or [])[:count]:
            rect = Q.CGDisplayBounds(display)
            mode = Q.CGDisplayCopyDisplayMode(display)
            out.append({"id": int(display), "main": bool(Q.CGDisplayIsMain(display)),
                        "bounds": (rect.origin.x, rect.origin.y, rect.size.width,
                                   rect.size.height),
                        "pixels": ((Q.CGDisplayModeGetPixelWidth(mode),
                                    Q.CGDisplayModeGetPixelHeight(mode)) if mode else (0, 0))})
        return out

    def permissions(self):
        Q = self.Q
        return {"accessibility": bool(self.AX.AXIsProcessTrusted()),
                "post_events": bool(Q.CGPreflightPostEventAccess()),
                "screen_recording": bool(Q.CGPreflightScreenCaptureAccess())}

    def capture(self, path, window_number=None, rect=None):
        command = ["/usr/sbin/screencapture", "-x", "-t", "png"]
        if window_number:
            command += ["-o", "-l", str(window_number)]
        elif rect:
            command += ["-R", ",".join(str(int(v)) for v in rect)]
        else:
            command += ["-m"]
        try:
            result = subprocess.run(command + [path], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0 and os.path.isfile(path) and os.path.getsize(path) > 0

    def image_size(self, path):
        try:
            result = subprocess.run([vision.SIPS, "-g", "pixelWidth", "-g", "pixelHeight", path],
                                    capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return None
        found = dict(re.findall(r"(pixelWidth|pixelHeight):\s*(\d+)", result.stdout))
        if "pixelWidth" not in found or "pixelHeight" not in found:
            return None
        return int(found["pixelWidth"]), int(found["pixelHeight"])

    def shrink(self, path, max_side):
        subprocess.run([vision.SIPS, "-Z", str(int(max_side)), path], capture_output=True,
                       timeout=20)

    def cursor_location(self):
        point = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return float(point.x), float(point.y)

    def _source(self):
        return self.Q.CGEventSourceCreate(self.Q.kCGEventSourceStateHIDSystemState)

    def _post(self, event, pid):
        if pid:
            self.Q.CGEventPostToPid(int(pid), event)
        else:
            self.Q.CGEventPost(self.Q.kCGHIDEventTap, event)

    def mouse(self, event_type, x, y, button, click_state, flags, pid, window_number):
        Q = self.Q
        event = Q.CGEventCreateMouseEvent(self._source(), event_type, Q.CGPointMake(x, y), button)
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventClickState, int(click_state))
        if flags:
            Q.CGEventSetFlags(event, flags)
        if pid and window_number:
            for field in self._fields:
                Q.CGEventSetIntegerValueField(event, field, int(window_number))
        self._post(event, pid)

    def scroll(self, x, y, lines_down, lines_right, pid):
        Q = self.Q
        event = Q.CGEventCreateScrollWheelEvent2(self._source(), Q.kCGScrollEventUnitLine, 2,
                                                 int(-lines_down), int(-lines_right), 0)
        Q.CGEventSetLocation(event, Q.CGPointMake(x, y))
        self._post(event, pid)

    def key(self, keycode, down, flags, pid):
        Q = self.Q
        event = Q.CGEventCreateKeyboardEvent(self._source(), int(keycode), bool(down))
        Q.CGEventSetFlags(event, flags or 0)
        self._post(event, pid)

    def unicode(self, chunk, pid):
        Q = self.Q
        units = len(chunk.encode("utf-16-le")) // 2
        for down in (True, False):
            event = Q.CGEventCreateKeyboardEvent(self._source(), 0, down)
            Q.CGEventKeyboardSetUnicodeString(event, units, chunk)
            self._post(event, pid)
        time.sleep(0.005)

    def sleep(self, seconds):
        if seconds > 0:
            time.sleep(seconds)

    # -- accessibility reads (need the Accessibility grant) --

    def _attr(self, element, attribute):
        error, value = self.AX.AXUIElementCopyAttributeValue(element, attribute, None)
        return value if error == 0 else None

    def _frame(self, element):
        AX = self.AX
        position, size = self._attr(element, AX.kAXPositionAttribute), \
            self._attr(element, AX.kAXSizeAttribute)
        if position is None or size is None:
            return None
        ok_p, point = AX.AXValueGetValue(position, AX.kAXValueCGPointType, None)
        ok_s, extent = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
        if not (ok_p and ok_s):
            return None
        return float(point.x), float(point.y), float(extent.width), float(extent.height)

    def _ax_window(self, pid, bounds):
        AX = self.AX
        app = AX.AXUIElementCreateApplication(int(pid))
        windows = self._attr(app, AX.kAXWindowsAttribute) or []
        for window in windows:
            frame = self._frame(window)
            if frame and bounds_close(frame, bounds, 4.0):
                return window
        # Context menus, popovers and some panels are not listed in AXWindows: take the
        # element under the window's centre and climb to the ancestor that fills it.
        x, y, w, h = bounds
        error, node = AX.AXUIElementCopyElementAtPosition(app, x + w / 2, y + h / 2, None)
        container = None
        for _level in range(12):
            if error != 0 or node is None:
                break
            frame = self._frame(node)
            if frame and bounds_close(frame, bounds, 6.0):
                return node
            if str(self._attr(node, AX.kAXRoleAttribute) or "") in (
                    "AXMenu", "AXWindow", "AXSheet", "AXPopover"):
                container = container or node
            node = self._attr(node, AX.kAXParentAttribute)
        return container or self._attr(app, AX.kAXFocusedWindowAttribute)

    def ax_window_title(self, pid, bounds):
        try:
            window = self._ax_window(pid, bounds)
            return str(self._attr(window, self.AX.kAXTitleAttribute) or "") if window else ""
        except Exception:
            return ""

    def focus_is_secure(self, pid):
        try:
            app = self.AX.AXUIElementCreateApplication(int(pid))
            focus = self._attr(app, self.AX.kAXFocusedUIElementAttribute)
            return bool(focus) and self._attr(focus, self.AX.kAXSubroleAttribute) == \
                screen_tools.SECURE
        except Exception:
            return False

    def _actions(self, element):
        error, names = self.AX.AXUIElementCopyActionNames(element, None)
        return list(names or []) if error == 0 else []

    def ax_click(self, pid, x, y, button, clicks):
        """A background click: the accessibility element under (x, y) in `pid` — pressed
        (left; a text field is focused instead), or its context menu shown (right).
        Walks up a few parents, because the hit is often a label inside the button."""
        AX = self.AX
        app = AX.AXUIElementCreateApplication(int(pid))
        error, element = AX.AXUIElementCopyElementAtPosition(app, float(x), float(y), None)
        if error != 0 or element is None:
            raise ToolError(f"no accessible element at ({x:.0f}, {y:.0f}) — use mode='pointer'")
        hit_role = str(self._attr(element, AX.kAXRoleAttribute) or "")
        wanted = "AXShowMenu" if button == "right" else "AXPress"
        node = element
        for _level in range(5):
            if node is None:
                break
            if wanted in self._actions(node):
                role = str(self._attr(node, AX.kAXRoleAttribute) or "")
                label = screen_tools._clip(self._attr(node, AX.kAXTitleAttribute)
                                           or self._attr(node, AX.kAXDescriptionAttribute) or "", 40)
                if wanted == "AXShowMenu":
                    # The app runs a modal tracking loop while its menu is open, so the
                    # call cannot complete until the menu closes: kAXErrorCannotComplete
                    # (-25204) after this timeout means "open", not "refused".
                    AX.AXUIElementSetMessagingTimeout(node, 1.0)
                    error = AX.AXUIElementPerformAction(node, wanted)
                    if error not in (0, -25204):
                        raise ToolError(f"{role} refused AXShowMenu ({error}) — use mode='pointer'")
                    return f"AXShowMenu on {role} “{label}”"
                for _count in range(clicks):
                    if AX.AXUIElementPerformAction(node, wanted) != 0:
                        raise ToolError(f"{role} refused {wanted} — use mode='pointer'")
                return f"{wanted} on {role} “{label}”"
            if button != "right" and str(self._attr(node, AX.kAXRoleAttribute) or "") in \
                    screen_tools.EDITABLE_ROLES:
                AX.AXUIElementSetAttributeValue(node, AX.kAXFocusedAttribute, True)
                return f"focused {self._attr(node, AX.kAXRoleAttribute)}"
            node = self._attr(node, AX.kAXParentAttribute)
        raise ToolError(f"the {hit_role or 'element'} at ({x:.0f}, {y:.0f}) has no {wanted} — "
                        "use mode='pointer'")

    def ax_elements(self, pid, bounds, limit):
        AX = self.AX
        try:
            window = self._ax_window(pid, bounds)
        except Exception:
            return []
        if window is None:
            return []
        found, stack, seen = [], [(window, 0)], 0
        deadline = time.monotonic() + 2.5
        while stack and len(found) < limit and seen < 1500 and time.monotonic() < deadline:
            element, depth = stack.pop()
            seen += 1
            role = str(self._attr(element, AX.kAXRoleAttribute) or "")
            if role in screen_tools.ACTIONABLE:
                frame = self._frame(element)
                secure = self._attr(element, AX.kAXSubroleAttribute) == screen_tools.SECURE
                label = (self._attr(element, AX.kAXTitleAttribute)
                         or self._attr(element, AX.kAXDescriptionAttribute)
                         or ("" if secure else self._attr(element, AX.kAXValueAttribute)) or "")
                if frame and frame[2] > 1 and frame[3] > 1:
                    cx, cy = frame[0] + frame[2] / 2, frame[1] + frame[3] / 2
                    if inside(bounds, cx, cy):
                        found.append({"role": role, "label": screen_tools._clip(label, 60)
                                      + (" (password)" if secure else ""),
                                      "center": (cx, cy)})
            if depth < 30:
                children = self._attr(element, AX.kAXChildrenAttribute) or []
                stack.extend((child, depth + 1) for child in reversed(list(children)))
        return found
