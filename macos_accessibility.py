"""Small, direct macOS Accessibility boundary for resume delivery.

The Pet process already owns Accessibility permission.  Calling an ``osascript``
child discards that identity and was the reason the original resume attempt only
described Codex.  This module deliberately talks to ApplicationServices in the
Pet process and exposes a fakeable boundary for the dispatcher tests.
"""
from __future__ import annotations

import time
from dataclasses import dataclass


class AccessibilityError(RuntimeError):
    pass


class AccessibilityUnavailable(AccessibilityError):
    pass


class TargetNotFound(AccessibilityError):
    pass


class TargetAmbiguous(AccessibilityError):
    pass


class ComposerNotFound(AccessibilityError):
    pass


class NotDelivered(AccessibilityError):
    """Raised only before a single keystroke has been posted.

    Everything after the first keystroke is uncertain, because some of the
    message may already be in the composer. This exception is the promise that
    nothing was typed, so the caller can retry instead of burning the job.
    """


EDITABLE_ROLES = {"AXTextArea", "AXTextField", "AXComboBox"}
MARKER_ROLES = {"AXStaticText", "AXButton", "AXRow", "AXTab", "AXRadioButton"}
MAX_NODES = 5_000
# Measured on the live windows, 2026-09-21: Claude nests 268 nodes down to
# depth 35 — its composer sits at 32, its session name and usage readout at 28.
# The previous ceiling of 24 kept only 50 of those nodes, so Claude could never
# be captured at all. Codex bottoms out at 29, zCode at 6.
MAX_DEPTH = 40
MAX_TEXT = 512

# An Electron/WebKit app answers AXManualAccessibility by building its web
# content tree ASYNCHRONOUSLY. Reading in the same breath returns only the
# native window shell, measured live on 2026-09-21: Codex 12 nodes -> 1574,
# zCode 13 -> 430, Claude 54 -> 122. A 12-node shell has no composer, no task
# and no banner, which is what "Codex task header is not uniquely available"
# and "captured application has no visible window" in README.md actually were.
SETTLE_TIMEOUT_SEC = 8.0
SETTLE_INTERVAL_SEC = 0.4
# Two equal reads are not proof the app is ready: a shell that has not started
# building yet is also perfectly stable. Wait a floor, and want the count to
# hold across several reads, before believing it.
SETTLE_STABLE_READS = 2
# A window that has not begun building holds *only* containers: zCode fresh
# from a restart was 8 nodes, every one an AXGroup, and perfectly stable. Node
# count cannot tell that apart from a genuinely small window; content can.
READY_ROLES = {"AXButton", "AXTextArea", "AXTextField", "AXComboBox",
               "AXStaticText", "AXRadioButton", "AXPopUpButton", "AXHeading"}

# activateWithOptions_ returns as soon as the request is accepted, not when the
# app is actually in front. Keystrokes go to the HID tap, i.e. to whatever holds
# focus at that moment — so typing straight after activate sends the message to
# the previous app. Measured live on 2026-09-21: two zCode deliveries reported
# "sent but not visible", and zCode's composer was empty afterwards.
FRONTMOST_TIMEOUT_SEC = 5.0
FRONTMOST_POLL_SEC = 0.1
RETURN_KEYCODE = 36
BACKSPACE_KEYCODE = 51
# Electron composers drop characters posted back to back with no gap.
TYPE_DELAY_SEC = 0.012
CLICK_SETTLE_SEC = 0.25

# Generic chrome titles that identify the app, not the conversation in it.
GENERIC_TITLES = {"claude", "zcode", "chatgpt", "codex", ""}
_RENAME_SUFFIX = ", rename session"


def _text(value):
    return value.strip()[:MAX_TEXT] if isinstance(value, str) else ""


def _looks_ready(nodes):
    """True once the window exposes something a person could act on."""
    return any((node or {}).get("role") in READY_ROLES for node in nodes)


class AccessibilityDriver:
    """Capture and re-resolve a specific application target without guessing."""

    def __init__(self, backend=None):
        self.backend = backend or PyObjCAccessibilityBackend()

    @classmethod
    def production(cls):
        return cls(PyObjCAccessibilityBackend())

    def is_trusted(self):
        return bool(self.backend.is_trusted())

    def capture(self, bundle_id, kind, *, allow_missing_composer=False):
        self._require_trusted()
        window = self._single_window(bundle_id)
        nodes = self.backend.nodes(window)
        marker = self._single_marker(nodes, kind)
        try:
            composer = self._single_composer(nodes)
        except ComposerNotFound:
            if not allow_missing_composer:
                raise
            composer = None
        target = {"kind": str(kind), "bundle_id": str(bundle_id),
                "app_name": _text(window.get("title")) or str(bundle_id),
                "marker": marker["text"],
                "composer": ({} if composer is None else {
                    "role": composer["role"], "path": list(composer["path"])})}
        return target

    def nodes_for(self, bundle_id):
        """The settled node list for an app, for callers that only read text.

        The usage-limit readers need exactly the tree `capture` already walks;
        exposing it here avoids a second, differently-settled traversal.
        """
        self._require_trusted()
        return self.backend.nodes(self._single_window(bundle_id))

    def preflight(self, target):
        self._resolve(target)
        return True

    def submit(self, target, message):
        if not isinstance(message, str) or not message:
            raise AccessibilityError("resume message is empty")
        try:
            self._prepare_input(target)
        except AccessibilityError as exc:
            raise NotDelivered(str(exc)) from exc
        self.backend.type_text(target["bundle_id"], message)
        self.backend.press_return(target["bundle_id"])

    def _prepare_input(self, target):
        window, composer = self._resolve(target)
        self.backend.activate(target["bundle_id"])
        # Everything up to here can still be retried safely; nothing was typed.
        self.backend.wait_frontmost(target["bundle_id"])
        window, composer = self._resolve(target)
        self.backend.focus(window, composer["path"])
        if not self.backend.is_focused(window, composer["path"]):
            # zCode's composer ignores kAXFocusedAttribute entirely: setting it
            # reports success and the field stays inert, so a whole message was
            # typed into nothing. A real click on the field does focus it —
            # measured live, AXFocused flipped to True and the text landed.
            self.backend.click_element(window, composer["path"])
        if not self.backend.is_focused(window, composer["path"]):
            raise NotDelivered("captured composer never took focus")

    def message_visible(self, target, message):
        """Did the message reach the conversation?

        Deliberately does not re-resolve the composer. A successful send is
        exactly when the composer changes — it empties, and its position in the
        tree moves as the new message is rendered — so requiring the captured
        composer path to still exist reported a delivered message as
        "verification unavailable". Measured live on zCode: the text was in the
        conversation and the queue had resumed, and the job still said
        uncertain.
        """
        self._require_trusted()
        wanted = _text(message)
        if not wanted:
            return False
        window = self._single_window(target["bundle_id"])
        nodes = self.backend.nodes(window)
        if self._single_marker(nodes, target.get('kind'))['text'] != target.get('marker'):
            return False
        return any(node.get("text") == wanted and node.get('role') not in EDITABLE_ROLES
                   for node in nodes)

    def _require_trusted(self):
        if not self.is_trusted():
            raise AccessibilityUnavailable("Ayra Pet has no Accessibility permission")

    def _single_window(self, bundle_id):
        windows = [w for w in (self.backend.windows(bundle_id) or [])
                   if not w.get('minimized')]
        if not windows:
            raise TargetNotFound("captured application has no visible window")
        if len(windows) != 1:
            for flag in ('main', 'focused'):
                current = [w for w in windows if w.get(flag)]
                if len(current) == 1:
                    return current[0]
            raise TargetAmbiguous("captured application has multiple visible windows")
        return windows[0]

    @staticmethod
    def _app_marker(nodes, kind):
        """The conversation's own name, where the app publishes one.

        The generic "whichever node is AXSelected" rule binds to the wrong
        thing in both apps checked live: Codex's only selected node was an
        image preview tab (AXRadioButton "preview-1024x600.png") and zCode's
        was the "Project" sidebar tab. Neither survives normal use, so the job
        would die as "captured task marker changed".
        """
        if kind == "codex":
            # Codex names its AXWebArea after the thread ("Fix OLED lamp
            # status glitch") — the exact identity we need to re-verify.
            webs = [node for node in nodes if node.get("role") == "AXWebArea"
                    and _text(node.get("text"))
                    and _text(node.get("text")).lower() not in GENERIC_TITLES]
            if len(webs) == 1:
                return {"path": list(webs[0].get("path") or []),
                        "role": "AXWebArea", "text": _text(webs[0]["text"])}
        if kind == "claude":
            # Claude exposes no selected row at all, but labels its rename
            # control "<session name>, rename session".
            named = {_text(node.get("text"))[:-len(_RENAME_SUFFIX)]
                     for node in nodes if node.get("role") == "AXButton"
                     and _text(node.get("text")).endswith(_RENAME_SUFFIX)}
            named = {name for name in named if name}
            if len(named) == 1:
                return {"path": [], "role": "AXButton", "text": next(iter(named))}
        if kind == 'zcode':
            candidates = []
            for node in nodes:
                if node.get('role') != 'AXHeading' or not _text(node.get('text')):
                    continue
                parent = list(node.get('path') or [])[:-1]
                siblings = [n for n in nodes if list(n.get('path') or [])[:-1] == parent]
                if (any(n.get('role') == 'AXButton' and ' · ' in n.get('text', '') for n in siblings)
                        and any(n.get('role') == 'AXPopUpButton' and n.get('text') == 'More' for n in siblings)):
                    candidates.append(node)
            if len(candidates) == 1:
                return candidates[0]
        return None

    @staticmethod
    def _single_marker(nodes, kind=None):
        app_marker = AccessibilityDriver._app_marker(nodes, kind)
        if app_marker is not None:
            return app_marker
        markers = {}
        for node in nodes:
            if node.get("role") not in MARKER_ROLES or not node.get("selected"):
                continue
            text = _text(node.get("text"))
            if text:
                markers.setdefault(text, node)
        if not markers:
            if kind == "codex":
                return AccessibilityDriver._codex_header_marker(nodes)
            raise TargetNotFound("captured task marker is not selected")
        if len(markers) != 1:
            raise TargetAmbiguous("multiple selected task markers")
        return next(iter(markers.values()))

    @staticmethod
    def _codex_header_marker(nodes):
        """Codex's rate-limit state exposes no AXSelected task row.

        Its rendered task header remains a direct Accessibility button between
        the Back, Forward, and Share controls. This is a semantic tree pattern,
        not a coordinate guess, and is re-evaluated before every delivery.
        """
        buttons = [node for node in nodes if node.get("role") == "AXButton"
                   and _text(node.get("text"))]
        candidates = []
        for before, previous, candidate, after in zip(buttons, buttons[1:],
                                                        buttons[2:], buttons[3:]):
            if (_text(before.get("text")) == "Back"
                    and _text(previous.get("text")) == "Forward"
                    and _text(after.get("text")) == "Share"):
                candidates.append(candidate)
        if len(candidates) != 1:
            raise TargetNotFound("Codex task header is not uniquely available")
        return candidates[0]

    @staticmethod
    def _single_composer(nodes):
        # Chromium/WebKit contenteditable chat fields frequently advertise an
        # AXTextArea but report AXValue as non-settable; focus + keyboard handles them.
        composers = [node for node in nodes if node.get("role") in EDITABLE_ROLES
                     and (node.get("editable") or node.get("role") == "AXTextArea")]
        if not composers:
            raise ComposerNotFound("captured target has no editable composer")
        # zCode advertises its mode and model dropdowns ("Ask before changes",
        # "Max") as settable AXComboBox alongside the real prompt box, which
        # made every zCode capture ambiguous. A combo box picks a value; it is
        # never where a message is typed.
        typed = [node for node in composers if node.get('role') == 'AXTextArea']
        if not typed:
            typed = [node for node in composers if node.get('role') == 'AXTextField']
        if typed:
            composers = typed
        if len(composers) != 1:
            raise TargetAmbiguous("captured target has multiple editable composers")
        return composers[0]

    def _resolve(self, target):
        self._require_trusted()
        if not isinstance(target, dict):
            raise TargetNotFound("captured target is invalid")
        bundle_id = target.get("bundle_id")
        marker = _text(target.get("marker"))
        if not isinstance(bundle_id, str) or not marker:
            raise TargetNotFound("captured target is invalid")
        window = self._single_window(bundle_id)
        nodes = self.backend.nodes(window)
        selected = self._single_marker(nodes, target.get("kind"))
        if selected["text"] != marker:
            raise TargetNotFound("captured task marker changed")
        # Chat rendering moves AX paths. The unchanged conversation identity
        # and a single current composer are the binding, not a stale index.
        composer = self._single_composer(nodes)
        value = _text(composer.get('value'))
        placeholder = _text(composer.get('placeholder'))
        if value and value != placeholder:
            raise ComposerNotFound('captured composer contains an unsent draft')
        return window, composer


@dataclass
class _LiveWindow:
    pid: int
    element: object
    title: str

    def as_dict(self):
        return {"pid": self.pid, "element": self.element, "title": self.title}


class PyObjCAccessibilityBackend:
    """Production backend; only this class imports platform APIs."""

    def __init__(self):
        import ApplicationServices as AX
        import Quartz
        from AppKit import NSWorkspace
        self.AX = AX
        self.Quartz = Quartz
        self.workspace = NSWorkspace.sharedWorkspace()

    def is_trusted(self):
        return bool(self.AX.AXIsProcessTrusted())

    def windows(self, bundle_id):
        app = next((candidate for candidate in self.workspace.runningApplications()
                    if candidate.bundleIdentifier() == bundle_id), None)
        if app is None:
            return []
        root = self.AX.AXUIElementCreateApplication(app.processIdentifier())
        # Claude lazily exposes its web content to assistive technology. Its
        # initial tree otherwise contains only the native window shell, which
        # makes a verified task binding impossible. This is a request for the
        # app's accessibility representation, not a UI action or message.
        # Returns -25205 on Codex and still works; the call is a request for
        # the app's accessibility representation, never a UI action.
        self._enable_manual_accessibility(root)
        _error, elements = self._attribute(root, self.AX.kAXWindowsAttribute)
        windows = []
        for element in elements or []:
            window = _LiveWindow(app.processIdentifier(), element,
                                 self._string_attribute(element, self.AX.kAXTitleAttribute)).as_dict()
            window.update(main=self._bool_attribute(element, 'AXMain'),
                          focused=self._bool_attribute(element, 'AXFocused'),
                          minimized=self._bool_attribute(element, 'AXMinimized'))
            windows.append(window)
        return windows

    def nodes(self, window):
        """The window subtree, read only once it has stopped growing.

        See SETTLE_TIMEOUT_SEC: the first read of a freshly-poked Electron app
        is the native shell, not the app.
        """
        deadline = time.monotonic() + SETTLE_TIMEOUT_SEC
        best = self._walk(window)
        stable = 0
        while time.monotonic() < deadline:
            if len(best) and not _looks_ready(best):
                stable = 0                      # still only containers
            time.sleep(SETTLE_INTERVAL_SEC)
            current = self._walk(window)
            if len(current) > len(best):
                best, stable = current, 0
                continue
            if len(current) == len(best):
                stable += 1
                best = current
                if stable >= SETTLE_STABLE_READS:
                    return best
            else:
                stable = 0
        return best

    @staticmethod
    def _ready(nodes):
        return _looks_ready(nodes)

    def _walk(self, window):
        root = window["element"]
        output, stack = [], [(root, [])]
        while stack and len(output) < MAX_NODES:
            element, path = stack.pop()
            role = self._string_attribute(element, self.AX.kAXRoleAttribute)
            values = [self._string_attribute(element, attribute)
                      for attribute in (self.AX.kAXTitleAttribute,
                                        self.AX.kAXValueAttribute,
                                        self.AX.kAXDescriptionAttribute)]
            text = next((value for value in values if value), "")
            selected = self._bool_attribute(element, self.AX.kAXSelectedAttribute)
            editable = role in EDITABLE_ROLES and self._is_settable(
                element, self.AX.kAXValueAttribute)
            output.append({"path": path, "role": role, "text": text,
                           "selected": selected, "editable": editable,
                           'value': values[1],
                           'placeholder': self._string_attribute(element, 'AXPlaceholderValue'),
                           'url': self._url_attribute(element)})
            if len(path) >= MAX_DEPTH:
                continue
            _error, children = self._attribute(element, self.AX.kAXChildrenAttribute)
            if children:
                stack.extend((child, path + [index])
                             for index, child in reversed(list(enumerate(children))))
        return output

    def activate(self, bundle_id):
        app = next((candidate for candidate in self.workspace.runningApplications()
                    if candidate.bundleIdentifier() == bundle_id), None)
        if app is None:
            raise NotDelivered("captured application is not running")
        # A rejected activation request is not proof the app is absent. Ask
        # for foreground activation, then let wait_frontmost verify reality.
        app.activateWithOptions_(3)

    def wait_frontmost(self, bundle_id):
        """Block until the app is really the active one.

        `isActive()` is the truthful signal and `frontmostApplication()` is not:
        measured live, activating Claude set isActive() within half a second
        while frontmostApplication() kept naming the previous app for over four
        seconds. Keystrokes went to Claude the whole time, so gating on the
        stale reading would have aborted deliveries that were about to work.
        Codex sets both at once; either is accepted.
        """
        deadline = time.monotonic() + FRONTMOST_TIMEOUT_SEC
        while time.monotonic() < deadline:
            app = next((candidate for candidate in self.workspace.runningApplications()
                        if candidate.bundleIdentifier() == bundle_id), None)
            if app is None:
                raise NotDelivered("captured application is not running")
            if app.isActive():
                return True
            front = self.workspace.frontmostApplication()
            if front is not None and front.bundleIdentifier() == bundle_id:
                return True
            time.sleep(FRONTMOST_POLL_SEC)
        raise NotDelivered("captured application did not become active")

    def click_element(self, window, path):
        """Click the centre of an element, the way a person would.

        Some web-backed fields only accept focus from a real pointer event.
        The rectangle comes from the element itself, so this is not a guessed
        coordinate — if it cannot be read, nothing is clicked.
        """
        element = self._element_at_path(window["element"], path)
        centre = self._centre(element)
        if centre is None:
            raise ComposerNotFound("captured composer has no clickable rectangle")
        x, y = centre
        source = self.Quartz.CGEventSourceCreate(
            self.Quartz.kCGEventSourceStateHIDSystemState)
        move = self.Quartz.CGEventCreateMouseEvent(
            source, self.Quartz.kCGEventMouseMoved, (x, y),
            self.Quartz.kCGMouseButtonLeft)
        self.Quartz.CGEventPost(self.Quartz.kCGHIDEventTap, move)
        time.sleep(CLICK_SETTLE_SEC)
        for kind in (self.Quartz.kCGEventLeftMouseDown,
                     self.Quartz.kCGEventLeftMouseUp):
            event = self.Quartz.CGEventCreateMouseEvent(
                source, kind, (x, y), self.Quartz.kCGMouseButtonLeft)
            self.Quartz.CGEventPost(self.Quartz.kCGHIDEventTap, event)
            time.sleep(CLICK_SETTLE_SEC)
        time.sleep(CLICK_SETTLE_SEC)

    def _centre(self, element):
        import re
        values = []
        for attribute in ("AXPosition", "AXSize"):
            error, value = self._attribute(element, attribute)
            if error != 0 or value is None:
                return None
            pair = re.findall(r"-?\d+\.?\d*", str(value))[-2:]
            if len(pair) != 2:
                return None
            values.append([float(n) for n in pair])
        (x, y), (width, height) = values
        if width <= 0 or height <= 0:
            return None
        return x + width / 2, y + height / 2

    def is_focused(self, window, path):
        element = self._element_at_path(window["element"], path)
        return self._bool_attribute(element, self.AX.kAXFocusedAttribute)

    def focus(self, window, path):
        element = self._element_at_path(window["element"], path)
        error = self.AX.AXUIElementSetAttributeValue(
            element, self.AX.kAXFocusedAttribute, True)
        if error != 0:
            error = self.AX.AXUIElementPerformAction(element, self.AX.kAXPressAction)
        if error != 0:
            raise ComposerNotFound("captured composer cannot receive focus")

    def type_text(self, bundle_id, text):
        """Type into whatever holds focus in the app `submit` just activated.

        The previous implementation called AXUIElementPostKeyboardEvent with
        the character itself. That parameter is a CGCharCode — an unsigned
        short — so every non-empty message raised

            ValueError: depythonifying 'unsigned short', got 'str'

        and no resume job could ever type a single character. Only the fake
        backend in the tests had a working type_text, which is why it survived.
        CGEvent carries the character as a real unicode string, so it also
        sends text this keyboard layout cannot produce.
        """
        for character in text:
            for pressed in (True, False):
                event = self._key_event(0, pressed)
                self.Quartz.CGEventKeyboardSetUnicodeString(event, len(character),
                                                            character)
                self._post(event)
            time.sleep(TYPE_DELAY_SEC)

    def press_return(self, bundle_id):
        for pressed in (True, False):
            self._post(self._key_event(RETURN_KEYCODE, pressed))

    def press_backspace(self, bundle_id, count=1):
        for _ in range(max(0, int(count))):
            for pressed in (True, False):
                self._post(self._key_event(BACKSPACE_KEYCODE, pressed))
            time.sleep(TYPE_DELAY_SEC)

    def _key_event(self, keycode, pressed):
        source = self.Quartz.CGEventSourceCreate(
            self.Quartz.kCGEventSourceStateHIDSystemState)
        event = self.Quartz.CGEventCreateKeyboardEvent(source, keycode, pressed)
        if event is None:
            raise AccessibilityError("cannot create a keyboard event")
        return event

    def _post(self, event):
        # A seam the tests replace; posting to the HID tap is what a keyboard
        # does, and `submit` has already brought the target app to the front.
        self.Quartz.CGEventPost(self.Quartz.kCGHIDEventTap, event)

    def _attribute(self, element, name):
        return self.AX.AXUIElementCopyAttributeValue(element, name, None)

    def _string_attribute(self, element, name):
        error, value = self._attribute(element, name)
        return _text(value) if error == 0 else ""

    def _bool_attribute(self, element, name):
        error, value = self._attribute(element, name)
        return bool(value) if error == 0 else False

    def _url_attribute(self, element):
        error, value = self._attribute(element, 'AXURL')
        return str(value)[:2048] if error == 0 and value is not None else ''

    def _is_settable(self, element, name):
        try:
            return bool(self.AX.AXUIElementIsAttributeSettable(element, name))
        except Exception:
            return False

    def _enable_manual_accessibility(self, element):
        name = getattr(self.AX, "kAXManualAccessibilityAttribute", "AXManualAccessibility")
        try:
            self.AX.AXUIElementSetAttributeValue(element, name, True)
        except Exception:
            pass

    def _element_at_path(self, element, path):
        current = element
        for index in path:
            _error, children = self._attribute(current, self.AX.kAXChildrenAttribute)
            if not children or not 0 <= index < len(children):
                raise ComposerNotFound("captured composer path no longer exists")
            current = children[index]
        return current
