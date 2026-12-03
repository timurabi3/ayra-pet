#!/usr/bin/env python3
"""Seeing and interacting with the macOS screen.

`screen_read` reads the frontmost app window's accessibility outline (text only);
`screenshot` captures the window pixels; `ui_click`, `ui_type`, `ui_key`, and
`app_open` interact with UI elements. The first look at the screen in a
conversation always asks for consent once (`permissions.SCREEN_TOOLS`), and
`BLOCKED_APPS` (password managers, System Settings, terminals, and Ayra Pet) are
never read or touched.
"""
import os
import subprocess
import time
import uuid

import tools
import vision
from tools import ToolError, register
from transcript import SCREEN_MARK, SCREEN_MARK_END

TOOL_NAMES = ("screen_read", "screenshot", "ui_click", "ui_type", "ui_key", "app_open")
MAX_OUTLINE_ITEMS = 250
MAX_OUTLINE_CHARS = 8000
TEXT_CLIP = 120
KEEP_SCREENS = 30
CAPTURE_TIMEOUT_SEC = 15
SETTLE_SEC = 0.3
WALK_LIMIT = 1500
WALK_SECONDS = 3.0
SECURE = "AXSecureTextField"

# Never read, never touched, in any mode. Passwords and authentication dialogs
# for the obvious reason; System Settings because one click there changes the
# Mac's security; the terminals because typing into one would run commands
# the shell tool's denylist refuses (the agent has `shell` for commands); and
# the pet itself.
BLOCKED_APPS = {
    "com.apple.Passwords": "a password manager",
    "com.apple.keychainaccess": "a password manager",
    "com.1password.1password": "a password manager",
    "com.agilebits.onepassword7": "a password manager",
    "com.bitwarden.desktop": "a password manager",
    "com.apple.SecurityAgent": "an authentication dialog",
    "com.apple.LocalAuthentication.UIAgent": "an authentication dialog",
    "com.apple.systempreferences": "System Settings",
    "com.apple.Terminal": "a terminal — use the shell tool",
    "com.googlecode.iterm2": "a terminal — use the shell tool",
    "co.zeit.hyper": "a terminal — use the shell tool",
    "dev.warp.Warp-Stable": "a terminal — use the shell tool",
    "com.mitchellh.ghostty": "a terminal — use the shell tool",
    "net.kovidgoyal.kitty": "a terminal — use the shell tool",
    "com.github.wez.wezterm": "a terminal — use the shell tool",
    "org.alacritty": "a terminal — use the shell tool",
    "org.python.python": "Ayra Pet itself",
    "xyz.ayrapet.app": "Ayra Pet itself",
}

ACTIONABLE = frozenset({"AXButton", "AXLink", "AXTextField", "AXTextArea", "AXSearchField",
                        "AXComboBox", "AXCheckBox", "AXRadioButton", "AXPopUpButton",
                        "AXMenuButton", "AXMenuItem", "AXTab", "AXSlider",
                        "AXDisclosureTriangle"})
TEXTUAL = frozenset({"AXStaticText", "AXHeading", "AXCell", "AXRow", "AXImage", "AXWebArea"})
EDITABLE_ROLES = frozenset({"AXTextArea", "AXTextField", "AXComboBox", "AXSearchField"})

KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
    "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
    "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "forwarddelete": 117, "home": 115, "end": 119,
    "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
FLAGS = {"cmd": 1 << 20, "command": 1 << 20, "shift": 1 << 17, "alt": 1 << 19,
         "option": 1 << 19, "opt": 1 << 19, "ctrl": 1 << 18, "control": 1 << 18}

_desktop = None
_app_actions = None
_snapshots = {}                      # bundle id -> {"window", "nodes", "taken"}
_trust_requested = False             # macOS's Accessibility dialog, once per run


def desktop():
    global _desktop
    if _desktop is None:
        _desktop = Desktop()
    return _desktop


def _actions():
    global _app_actions
    if _app_actions is None:
        import desktop_actions
        _app_actions = desktop_actions.DesktopActions.production()
    return _app_actions


# ---------- shared checks ----------

def _clip(text, limit=TEXT_CLIP):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _label(node):
    return node.get("title") or node.get("description") or ""


def _trusted():
    """Accessibility is the pet's to hold — macOS grants it to Ayra Pet.app, the
    launcher, not to Python. The first refusal in a run brings up macOS's own
    dialog; after that the error only explains (one dialog, not one per call)."""
    global _trust_requested
    if desktop().is_trusted():
        return
    if not _trust_requested:
        _trust_requested = True
        desktop().request_trust()
    raise ToolError("Ayra Pet has no Accessibility permission. System Settings → "
                    "Privacy & Security → Accessibility → enable Ayra Pet, then "
                    "restart the pet. (macOS has asked as well.)")


def _app(app):
    """The running app a tool works on — the one named, or the frontmost — never
    one of BLOCKED_APPS."""
    target = desktop().find(app) if app else desktop().frontmost()
    if target is None:
        raise ToolError(f"no running app called {app!r}" if app else "no app is in front")
    reason = BLOCKED_APPS.get(target["bundle"])
    if reason:
        raise ToolError(f"{target['name'] or target['bundle']} is off limits to Ayra "
                        f"({reason})")
    return target


def _window(target):
    window = desktop().front_window(target)
    if window is None:
        raise ToolError(f"{target['name']} has no open window")
    return window


def _element(target, ref):
    """The element [ref] of the app's last read, checked to still be the same."""
    snapshot = _snapshots.get(target["bundle"])
    if snapshot is None:
        raise ToolError(f"read {target['name']} first with screen_read — the numbers "
                        "come from it")
    if isinstance(ref, bool) or not isinstance(ref, int) \
            or not 0 <= ref < len(snapshot["nodes"]):
        raise ToolError(f"there is no element [{ref}] in the last read of {target['name']}")
    node = snapshot["nodes"][ref]
    window = _window(target)
    now = desktop().describe(window, node["path"])
    if now is None or now.get("role") != node.get("role") or _label(now) != _label(node):
        raise ToolError(f"{target['name']} changed since it was read — read it again")
    return window, now


def _after(target):
    """What the app looks like once an action has landed."""
    time.sleep(SETTLE_SEC)
    window = desktop().front_window(target) or {}
    focus = desktop().focused(target) or {}
    if focus.get("subrole") == SECURE:
        shown = "a password field"
    else:
        shown = (f'{focus.get("role") or "nothing"} '
                 f'"{_clip(focus.get("title") or focus.get("value") or "")}"')
    return f'Now: window "{window.get("title") or ""}", focus on {shown}.'


# ---------- reading ----------

def _outline_line(index, node):
    role = node.get("role") or ""
    secure = node.get("subrole") == SECURE
    label = _clip(_label(node))
    value = "" if secure else _clip(node.get("value") or "")
    if role not in ACTIONABLE and not (role in TEXTUAL and (label or value)):
        return None
    parts = ["  " * min(len(node.get("path") or []), 6) + f"[{index}] {role}"]
    if label:
        parts.append(f'"{label}"')
    if value and value != label:
        parts.append(f'= "{value}"')
    flags = [name for name, on in (("secure", secure),
                                   ("editable", node.get("editable") and not secure),
                                   ("focused", node.get("focused")),
                                   ("selected", node.get("selected"))) if on]
    if flags:
        parts.append(f"({', '.join(flags)})")
    return " ".join(parts)


@register("screen_read", danger="read",
          description=("Read an app's front window as text: its buttons, fields, links and "
                       "visible text, each numbered [n] for ui_click and ui_type. Default: "
                       "the app in front. Cheaper than a screenshot; read before acting."),
          schema={"type": "object",
                  "properties": {"app": {"type": "string",
                                         "description": "App name or bundle id."}}})
def screen_read(app=None):
    _trusted()
    target = _app(app)
    window = _window(target)
    nodes = desktop().walk(window)
    _snapshots[target["bundle"]] = {"window": window, "nodes": nodes,
                                    "taken": time.monotonic()}
    lines = []
    for index, node in enumerate(nodes):
        line = _outline_line(index, node)
        if line is not None:
            lines.append(line)
        if len(lines) >= MAX_OUTLINE_ITEMS:
            break
    header = (f'{target["name"]} — "{window.get("title") or ""}" '
              f'({len(lines)} of {len(nodes)} elements shown)')
    body = "\n".join(lines) or "(no readable elements — a screenshot may show more)"
    return tools.truncate(f"{header}\n{body}", MAX_OUTLINE_CHARS)


@register("screenshot", danger="read",
          description=("See an app's front window (or the whole main display) as an image. "
                       "Needs Screen Recording permission. Use screen_read first when text "
                       "is enough."),
          schema={"type": "object",
                  "properties": {"app": {"type": "string"},
                                 "scope": {"type": "string", "enum": ["window", "screen"]}}})
def screenshot(app=None, scope="window"):
    if scope not in ("window", "screen"):
        raise ToolError("screenshot: scope is 'window' or 'screen'")
    if not desktop().capture_allowed():
        desktop().request_capture()
        raise ToolError("Ayra Pet may not record the screen yet. System Settings → "
                        "Privacy & Security → Screen & System Audio Recording → enable "
                        "Ayra Pet, then restart the pet. (macOS has just asked as well.)")
    target = _app(app)
    number = None
    if scope == "window":
        number = desktop().window_number(target)
        if number is None:
            raise ToolError(f"{target['name']} has no window on screen")
    os.makedirs(vision.SCREENS_DIR, exist_ok=True)
    path = os.path.join(vision.SCREENS_DIR,
                        f"shot-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.png")
    if not desktop().capture(path, number):
        raise ToolError("screencapture did not produce an image")
    _prune_screens()
    what = target["name"] if scope == "window" else "the main display"
    return f"Screenshot of {what}: {path}\n{SCREEN_MARK}{path}{SCREEN_MARK_END}"


def _prune_screens():
    shots = sorted((os.path.join(vision.SCREENS_DIR, name)
                    for name in os.listdir(vision.SCREENS_DIR) if name.startswith("shot-")),
                   key=os.path.getmtime)
    for old in shots[:-KEEP_SCREENS]:
        try:
            os.unlink(old)
        except OSError:
            pass


# ---------- acting ----------

@register("ui_click", danger="write",
          description=("Click element [ref] from the app's last screen_read. Presses it "
                       "without moving the pointer when the app allows it."),
          schema={"type": "object",
                  "properties": {"ref": {"type": "integer"}, "app": {"type": "string"}},
                  "required": ["ref"]})
def ui_click(ref, app=None):
    _trusted()
    target = _app(app)
    window, node = _element(target, ref)
    how = "pressed"
    if not desktop().press(window, node["path"]):
        desktop().click(target, window, node["path"])
        how = "clicked"
    return f'{how} [{ref}] {node["role"]} "{_clip(_label(node))}". ' + _after(target)


@register("ui_type", danger="write",
          description=("Type text. With ref, into element [ref] from the last screen_read "
                       "(replace=true clears it first); without, into whatever has focus. "
                       "submit=true presses Return afterwards. Never into a password field."),
          schema={"type": "object",
                  "properties": {"text": {"type": "string"}, "ref": {"type": "integer"},
                                 "app": {"type": "string"},
                                 "submit": {"type": "boolean"},
                                 "replace": {"type": "boolean"}},
                  "required": ["text"]})
def ui_type(text, ref=None, app=None, submit=False, replace=False):
    if not isinstance(text, str):
        raise ToolError("ui_type: `text` must be a string")
    _trusted()
    target = _app(app)
    if ref is not None:
        window, node = _element(target, ref)
        if node.get("subrole") == SECURE:
            raise ToolError("that is a password field — Ayra never types into one")
        desktop().focus(target, window, node["path"])
        where = f"[{ref}]"
    else:
        desktop().activate(target)
        if (desktop().focused(target) or {}).get("subrole") == SECURE:
            raise ToolError("the focused field is a password field — Ayra never types "
                            "into one")
        where = "the focused element"
    if replace:
        desktop().key(target, KEYCODES["a"], FLAGS["cmd"])
    desktop().type_text(target, text)
    if submit:
        desktop().key(target, KEYCODES["return"], 0)
    done = f"typed {len(text)} characters into {where}" + (" and pressed Return" if submit else "")
    return f"{done}. " + _after(target)


def _combo(combo):
    *modifiers, key = combo.split("+")
    flags = 0
    for modifier in modifiers:
        if modifier not in FLAGS:
            raise ToolError(f"ui_key: unknown modifier {modifier!r} in {combo!r}")
        flags |= FLAGS[modifier]
    if key not in KEYCODES:
        raise ToolError(f"ui_key: unknown key {key!r} in {combo!r}")
    return KEYCODES[key], flags


@register("ui_key", danger="write",
          description=("Press keys in an app: 'return', 'tab', 'escape', arrows, "
                       "'pagedown', combinations like 'cmd+l' or 'cmd+shift+t'; several "
                       "separated by spaces."),
          schema={"type": "object",
                  "properties": {"keys": {"type": "string"}, "app": {"type": "string"}},
                  "required": ["keys"]})
def ui_key(keys, app=None):
    combos = [_combo(part) for part in str(keys or "").lower().split()]
    if not combos:
        raise ToolError("ui_key: no keys given")
    _trusted()
    target = _app(app)
    desktop().activate(target)
    for keycode, flags in combos:
        desktop().key(target, keycode, flags)
    return f"pressed {keys}. " + _after(target)


@register("app_open", danger="write",
          description="Open an installed app by name, or bring it to the front.",
          schema={"type": "object", "properties": {"name": {"type": "string"}},
                  "required": ["name"]})
def app_open(name):
    wanted = str(name or "").strip().casefold()
    if not wanted:
        raise ToolError("app_open: `name` must be an app name")
    inventory = _actions().installed_apps()          # display name -> bundle id
    match = next(((display, bundle) for display, bundle in inventory.items()
                  if wanted in (display.casefold(), bundle.casefold())), None)
    if match is None:
        near = sorted(display for display in inventory if wanted in display.casefold())[:5]
        raise ToolError(f"no installed app called {name!r}"
                        + (f" — did you mean {', '.join(near)}?" if near else ""))
    display, bundle = match
    if bundle in BLOCKED_APPS:
        raise ToolError(f"{display} is off limits to Ayra ({BLOCKED_APPS[bundle]})")
    result = _actions().open_app(bundle)
    if result.status != "succeeded":
        raise ToolError(f"app_open: {result.evidence}")
    return f"{display}: {result.evidence}"


# ---------- the platform ----------

class Desktop:
    """NSWorkspace, Accessibility, Quartz keyboard events and screencapture.

    Built on macos_accessibility.PyObjCAccessibilityBackend, which already finds
    windows, walks them, focuses, clicks and types for the resume jobs. The pet
    process holds the Accessibility permission; Screen Recording is separate.
    """

    def __init__(self):
        import ApplicationServices as AX
        import Quartz
        from AppKit import NSRunningApplication, NSWorkspace

        import macos_accessibility
        self.AX, self.Quartz = AX, Quartz
        self.NSRunningApplication = NSRunningApplication
        self.workspace = NSWorkspace.sharedWorkspace()
        self.backend = macos_accessibility.PyObjCAccessibilityBackend()

    @staticmethod
    def _describe_app(app):
        if app is None:
            return None
        return {"bundle": app.bundleIdentifier() or "", "name": app.localizedName() or "",
                "pid": int(app.processIdentifier())}

    def frontmost(self):
        """Return the frontmost user application excluding the pet itself."""
        front = self.workspace.frontmostApplication()
        if front is not None and int(front.processIdentifier()) != os.getpid():
            return self._describe_app(front)
        for info in self._on_screen():
            pid = int(info.get("kCGWindowOwnerPID") or 0)
            if pid and pid != os.getpid() and info.get("kCGWindowLayer", 1) == 0:
                app = self.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                if app is not None and app.activationPolicy() == 0:     # a regular app
                    return self._describe_app(app)
        return None

    def _on_screen(self):
        """On-screen window infos, front to back. Owner and layer need no Screen
        Recording permission; only window names would."""
        options = (self.Quartz.kCGWindowListOptionOnScreenOnly
                   | self.Quartz.kCGWindowListExcludeDesktopElements)
        return self.Quartz.CGWindowListCopyWindowInfo(options,
                                                      self.Quartz.kCGNullWindowID) or []

    def find(self, query):
        wanted = str(query).strip().casefold()
        for app in self.workspace.runningApplications():
            if wanted in ((app.bundleIdentifier() or "").casefold(),
                          (app.localizedName() or "").casefold()):
                return self._describe_app(app)
        return None

    def is_trusted(self):
        return self.backend.is_trusted()

    def request_trust(self):
        """macOS's "would like to control this computer" dialog, with its button
        to the Accessibility pane. Asks only; it grants nothing by itself."""
        try:
            self.AX.AXIsProcessTrustedWithOptions({self.AX.kAXTrustedCheckOptionPrompt: True})
        except Exception:
            pass

    def front_window(self, app):
        root = self.AX.AXUIElementCreateApplication(app["pid"])
        self.backend._enable_manual_accessibility(root)
        for attribute in (self.AX.kAXFocusedWindowAttribute, self.AX.kAXMainWindowAttribute):
            error, element = self.backend._attribute(root, attribute)
            if error == 0 and element is not None:
                return self._window(app, element)
        # By pid, not by bundle id: the pet and any other Python app share
        # org.python.python, and a bundle lookup would pick whichever came first.
        error, windows = self.backend._attribute(root, self.AX.kAXWindowsAttribute)
        return self._window(app, windows[0]) if error == 0 and windows else None

    def _window(self, app, element):
        return {"pid": app["pid"], "element": element,
                "title": self.backend._string_attribute(element, self.AX.kAXTitleAttribute)}

    def _node(self, element, path):
        get, flag, AX = self.backend._string_attribute, self.backend._bool_attribute, self.AX
        role = get(element, AX.kAXRoleAttribute)
        subrole = get(element, AX.kAXSubroleAttribute)
        secure = subrole == SECURE                     # its value is never even read
        return {"path": list(path), "role": role, "subrole": subrole,
                "title": get(element, AX.kAXTitleAttribute),
                "value": "" if secure else get(element, AX.kAXValueAttribute),
                "description": get(element, AX.kAXDescriptionAttribute),
                "focused": flag(element, AX.kAXFocusedAttribute),
                "selected": flag(element, AX.kAXSelectedAttribute),
                "editable": role in EDITABLE_ROLES
                            and self.backend._is_settable(element, AX.kAXValueAttribute)}

    def walk(self, window):
        out, stack = [], [(window["element"], [])]
        deadline = time.monotonic() + WALK_SECONDS
        while stack and len(out) < WALK_LIMIT and time.monotonic() < deadline:
            element, path = stack.pop()
            out.append(self._node(element, path))
            if len(path) >= 40:
                continue
            error, children = self.backend._attribute(element, self.AX.kAXChildrenAttribute)
            if error == 0 and children:
                stack.extend((child, path + [index])
                             for index, child in reversed(list(enumerate(children))))
        return out

    def _element_at(self, window, path):
        return self.backend._element_at_path(window["element"], list(path))

    def describe(self, window, path):
        try:
            return self._node(self._element_at(window, path), path)
        except Exception:
            return None

    def press(self, window, path):
        error = self.AX.AXUIElementPerformAction(self._element_at(window, path),
                                                 self.AX.kAXPressAction)
        return error == 0

    def activate(self, app):
        self.backend.activate(app["bundle"])
        self.backend.wait_frontmost(app["bundle"])

    def focus(self, app, window, path):
        self.activate(app)
        try:
            self.backend.focus(window, list(path))
        except Exception:
            self.backend.click_element(window, list(path))

    def click(self, app, window, path):
        self.activate(app)
        self.backend.click_element(window, list(path))

    def type_text(self, app, text):
        self.backend.type_text(app["bundle"], text)

    def key(self, app, keycode, flags):
        source = self.Quartz.CGEventSourceCreate(self.Quartz.kCGEventSourceStateHIDSystemState)
        for pressed in (True, False):
            event = self.Quartz.CGEventCreateKeyboardEvent(source, keycode, pressed)
            self.Quartz.CGEventSetFlags(event, flags)
            self.Quartz.CGEventPost(self.Quartz.kCGHIDEventTap, event)
        time.sleep(0.05)

    def focused(self, app):
        root = self.AX.AXUIElementCreateApplication(app["pid"])
        error, element = self.backend._attribute(root, self.AX.kAXFocusedUIElementAttribute)
        if error != 0 or element is None:
            return None
        node = self._node(element, [])
        return {key: node[key] for key in ("role", "subrole", "title", "value")}

    def capture_allowed(self):
        return bool(self.Quartz.CGPreflightScreenCaptureAccess())

    def request_capture(self):
        try:
            self.Quartz.CGRequestScreenCaptureAccess()
        except Exception:
            pass

    def window_number(self, app):
        for info in self._on_screen():
            if (info.get("kCGWindowOwnerPID") == app["pid"]
                    and info.get("kCGWindowLayer", 1) == 0):
                return int(info.get("kCGWindowNumber"))
        return None

    def capture(self, target, window_number=None):
        command = ["/usr/sbin/screencapture", "-x", "-o", "-t", "png"]
        command += ["-l", str(window_number)] if window_number else ["-m"]
        try:
            result = subprocess.run(command + [target], capture_output=True, text=True,
                                    timeout=CAPTURE_TIMEOUT_SEC)
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0 and os.path.isfile(target) and os.path.getsize(target) > 0
