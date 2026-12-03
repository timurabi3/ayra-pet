"""Bounded, typed Mac actions for the Ayra Pet voice executor.

Two operations, and no third: open an application that is in the current
installed-app inventory, and create one Apple Notes note from spoken content.
The executor is the only place in the voice path that touches the desktop, and
it is deliberately narrow — never a shell string, an AppleScript program, a
guessed coordinate, or a generic "type anywhere" instruction.  A caller may
only hand over a bundle id the inventory already knows and the exact text the
owner approved.

What decides a status:

* ``succeeded`` requires an observation — the bundle id really frontmost, the
  fresh note really read back.  A boolean returned by a launch request is not
  an observation.
* ``blocked`` is the safe stop: something did not look the way this flow
  expects, and the flow refuses to guess, press again, or type anyway.
* ``failed`` is an operation that was attempted once and did not arrive.

The Apple Notes flow costs at most ``AX_OPERATION_LIMIT`` Accessibility
operations (one permission probe, one window observation, one press, one fresh
note observation, one typing pass, one read-back), and it is one attempt: no
step is retried, and a refused step is never followed by another action.  Every
element is re-resolved and re-checked immediately before it is used, so a note
that closes, a window that changes, or a field that turns out to be secure is a
``blocked`` result, never a write to the wrong target.

``create_note`` expects Apple Notes to be running: it brings the app to the
front but never launches it, because a verified ``open_app`` receipt already
owns that step (see the voice plan's duplicate-execution rule).

``DesktopActions`` takes its two platform seams as arguments so the tests can
drive fakes; both production seams import AppKit lazily, and importing this
module has no side effects.
"""
from __future__ import annotations

import hashlib
import plistlib
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

SUCCEEDED = "succeeded"
BLOCKED = "blocked"
FAILED = "failed"
STATUSES = (SUCCEEDED, BLOCKED, FAILED)

NOTES_BUNDLE_ID = "com.apple.Notes"

# The whole Notes flow may touch Accessibility six times: the permission probe,
# the window observation, the single create press, the fresh-note observation,
# the single typing pass and the read-back.  The seventh call is refused before
# it reaches the application.
AX_OPERATION_LIMIT = 6
# Spoken content longer than this is refused rather than truncated: what gets
# typed must be exactly what the owner saw and approved.
MAX_NOTE_TEXT = 2000
MAX_APP_NAME = 120
MAX_APPS = 200
MAX_EVIDENCE = 600
MAX_TITLE = 200

FRONTMOST_TIMEOUT_SEC = 5.0
FRONTMOST_POLL_SEC = 0.1
TYPE_DELAY_SEC = 0.012

MAX_DEPTH = 24
MAX_NODES = 2000
MAX_AX_TEXT = MAX_NOTE_TEXT + 200

# Scanned shallowly (direct bundles plus one directory below each root, where
# macOS keeps /System/Applications/Utilities).  Unreadable bundles are skipped.
APP_ROOTS = (Path("/Applications"), Path("/System/Applications"),
             Path.home() / "Applications")
# Apps people open by name that live outside every root above.
FINDER_BUNDLE = Path("/System/Library/CoreServices/Finder.app")
EXTRA_BUNDLES = (FINDER_BUNDLE,)
# The inventory is re-read at most this often; an unknown bundle id forces one
# fresh read, so an app installed a second ago still opens.
INVENTORY_TTL_SEC = 60.0

# The control that makes a new note.  Apple Notes labels it per locale, so an
# enabled AXButton matching any of these tokens is accepted — and exactly one
# match is required, otherwise the flow blocks instead of choosing a control.
NEW_NOTE_TOKENS = ("new note", "neue notiz", "newnote", "new-note", "new_note")
SECURE_SUBROLE = "AXSecureTextField"
NOTE_EDITOR_ROLES = ("AXTextArea",)


class DesktopActionError(RuntimeError):
    """A desktop action could not be completed as requested."""


class NotesNotRunning(DesktopActionError):
    pass


class NotesWindowMismatch(DesktopActionError):
    pass


class NoFreshNote(DesktopActionError):
    pass


class SecureField(DesktopActionError):
    pass


class StaleTarget(DesktopActionError):
    pass


class RepeatedClick(DesktopActionError):
    pass


class AXBudgetExceeded(DesktopActionError):
    pass


@dataclass(frozen=True)
class ActionResult:
    """One attempted typed action and the observation that decides its status.

    ``action`` is the stable operation name (``open_app``/``create_note``); the
    specifics — which bundle, which note, what was read back — live in
    ``evidence``, which is what the Pet transcript shows as the receipt.
    """

    status: str
    action: str
    evidence: str

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"unknown action status: {self.status!r}")


def _bounded(value, limit=MAX_EVIDENCE):
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit]


def _note_content(text):
    """The exact text to type, or the reason it must not be typed."""
    if not isinstance(text, str):
        return None, "the spoken note content is not text"
    content = text.strip()
    if not content:
        return None, "the spoken note content is empty"
    if len(content) > MAX_NOTE_TEXT:
        return None, f"the spoken note content exceeds {MAX_NOTE_TEXT} characters"
    return content, ""


def _scan_apps(roots, limit, extra_bundles=()):
    """Display name -> (bundle id, path), sorted, bounded, junk skipped.

    Each entry is read from the bundle's own Info.plist; a malformed or
    unreadable bundle is skipped rather than guessed at.  The first bundle
    wins a display name, so the scan order of the roots is the tie-break.
    """
    found = {}

    def admit(bundle):
        identity = _bundle_identity(bundle)
        if identity is not None:
            display, identifier = identity
            found.setdefault(display, (identifier, str(bundle)))

    for root in roots:
        for bundle in _candidate_bundles(root):
            if len(found) >= limit:
                break
            admit(bundle)
    for bundle in extra_bundles:
        if len(found) < limit:
            admit(Path(bundle))
    ordered = sorted(found.items(), key=lambda item: (item[0].casefold(), item[1][0]))
    return dict(ordered)


def _candidate_bundles(root):
    try:
        children = sorted(root.iterdir(), key=lambda entry: entry.name)
    except OSError:
        return
    for child in children:
        try:
            if child.name.endswith(".app") and child.is_dir():
                yield child
            elif child.is_dir():
                for nested in sorted(child.iterdir(), key=lambda entry: entry.name):
                    if nested.name.endswith(".app") and nested.is_dir():
                        yield nested
        except OSError:
            continue


def _bundle_identity(bundle):
    try:
        with (bundle / "Contents" / "Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
    except Exception:
        return None                    # a bundle we cannot read is not a candidate
    if not isinstance(info, dict):
        return None
    identifier = info.get("CFBundleIdentifier")
    display = info.get("CFBundleDisplayName") or info.get("CFBundleName") or bundle.stem
    if not isinstance(identifier, str) or not identifier.strip():
        return None
    if not isinstance(display, str):
        return None
    # Invisible format characters are not part of a name ("‎WhatsApp").
    display = "".join(char for char in display if unicodedata.category(char) != "Cf")
    if not display.strip():
        return None
    return display.strip()[:MAX_APP_NAME], identifier.strip()


class BoundedAX:
    """The Apple Notes boundary, counted against one ceiling.

    The budget is not a performance tweak: it is the promise that a mistaken or
    looping flow cannot keep touching the user's window.  Every call — the
    permission probe included — is counted, and the call after the limit is
    refused before it reaches the application.
    """

    def __init__(self, backend, limit=AX_OPERATION_LIMIT):
        self.backend = backend
        self.limit = max(1, int(limit))
        self.calls = 0

    def _call(self, name, *args):
        if self.calls >= self.limit:
            raise AXBudgetExceeded(
                f"the notes flow already used its {self.limit} accessibility operations")
        self.calls += 1
        return getattr(self.backend, name)(*args)

    def is_trusted(self):
        return bool(self._call("is_trusted"))

    def note_window(self):
        return self._call("note_window")

    def press_new_note(self, window_token):
        return self._call("press_new_note", window_token)

    def fresh_editor(self, window_token, before_token):
        return self._call("fresh_editor", window_token, before_token)

    def type_text(self, editor_token, text):
        return self._call("type_text", editor_token, text)

    def read_note(self, editor_token):
        return self._call("read_note", editor_token)


class MacWorkspace:
    """NSWorkspace as the executor needs it: observe, activate, open."""

    def __init__(self):
        from AppKit import NSWorkspace
        self._workspace = NSWorkspace.sharedWorkspace()

    def _running(self, bundle_id):
        return next((candidate for candidate in self._workspace.runningApplications()
                     if candidate.bundleIdentifier() == bundle_id), None)

    def frontmost_bundle_id(self):
        application = self._workspace.frontmostApplication()
        return None if application is None else application.bundleIdentifier()

    def activate(self, bundle_id):
        """Raise an already-running app; never launches one."""
        application = self._running(bundle_id)
        if application is None:
            return False
        return bool(application.activateWithOptions_(1))

    def open_app(self, bundle_id, path):
        """Open the exact bundle the inventory found, by URL, once."""
        if self._running(bundle_id) is not None:
            return self.activate(bundle_id)
        from AppKit import NSURL
        return bool(self._workspace.openURL_(NSURL.fileURLWithPath_(path)))


class NotesAccessibility:
    """The production Apple Notes boundary.

    Reads are single-pass and bounded (``MAX_DEPTH``/``MAX_NODES``); nothing
    here waits for a window to settle, because Notes is a native app that
    answers synchronously — the settle loop in macos_accessibility.py exists
    for Electron/WebKit apps and would only add seconds here.

    Tokens are opaque strings: a window token is ``<pid>:<index>:<title>`` and
    an editor token appends ``#<child index path>``.  Every operation
    re-resolves its token first, so a closed window or a deleted note is a
    ``StaleTarget``, never a write into whatever moved into that position.
    Freshness is content-based: if the note body is byte-identical before and
    after the press, the flow cannot prove a note was created and blocks
    instead of typing into an unproven target.
    """

    def __init__(self, bundle_id=NOTES_BUNDLE_ID):
        import ApplicationServices as AX
        import Quartz
        from AppKit import NSWorkspace
        self._AX = AX
        self._Quartz = Quartz
        self._workspace = NSWorkspace.sharedWorkspace()
        self.bundle_id = bundle_id
        self._pressed = set()
        self._before = None

    # -- boundary ---------------------------------------------------------

    def is_trusted(self):
        return bool(self._AX.AXIsProcessTrusted())

    def note_window(self):
        root, pid = self._application_root()
        window, index, title = self._main_window(root)
        token = f"{pid}:{index}:{title}"
        self._pressed = set()          # one press per observed window
        bodies = self._note_bodies(window)
        if len(bodies) > 1:
            raise NotesWindowMismatch("the notes window has no single note body")
        self._before = None if not bodies else _digest(bodies[0][2])
        return {"token": token, "title": title,
                "editor": "" if not bodies else self._editor_token(token, bodies[0][0])}

    def press_new_note(self, window_token):
        if window_token in self._pressed:
            raise RepeatedClick("the new-note control was already pressed for this window")
        window = self._window_element(window_token)
        controls = [(path, element) for path, element in self._walk(window)[1:]
                    if self._is_new_note_control(element)]
        if len(controls) != 1:
            raise NotesWindowMismatch("the new-note control is not uniquely available")
        self._pressed.add(window_token)
        error = self._AX.AXUIElementPerformAction(controls[0][1], self._AX.kAXPressAction)
        if error != 0:
            raise DesktopActionError("the new-note control refused to be pressed")
        return {"token": self._editor_token(window_token, controls[0][0])}

    def fresh_editor(self, window_token, before_token):
        window = self._window_element(window_token)
        bodies = self._note_bodies(window)
        if not bodies:
            raise NoFreshNote("no note body is visible after the press")
        if len(bodies) != 1:
            raise NotesWindowMismatch("the notes window has no single note body")
        path, element, value = bodies[0]
        token = self._editor_token(window_token, path)
        if before_token and token == before_token:
            raise NoFreshNote("the note body is the one that existed before the press")
        if self._before is not None and _digest(value) == self._before:
            raise NoFreshNote("the note body is unchanged after the press")
        if not self._bool(element, self._AX.kAXFocusedAttribute):
            self._AX.AXUIElementSetAttributeValue(
                element, self._AX.kAXFocusedAttribute, True)
            if not self._bool(element, self._AX.kAXFocusedAttribute):
                raise StaleTarget("the fresh note body never took focus")
        return {"token": token, "role": self._string(element, self._AX.kAXRoleAttribute),
                "secure": False}

    def type_text(self, editor_token, text):
        element = self._resolve_editor(editor_token)
        if element is None:
            raise StaleTarget("the observed note body no longer exists")
        role = self._string(element, self._AX.kAXRoleAttribute)
        subrole = self._string(element, self._AX.kAXSubroleAttribute)
        if subrole == SECURE_SUBROLE or role == SECURE_SUBROLE:
            raise SecureField("the observed element is a secure text field")
        if role not in NOTE_EDITOR_ROLES or not self._bool(
                element, self._AX.kAXEnabledAttribute):
            raise StaleTarget("the observed element is no longer an editable note body")
        if not self._bool(element, self._AX.kAXFocusedAttribute):
            self._AX.AXUIElementSetAttributeValue(
                element, self._AX.kAXFocusedAttribute, True)
            if not self._bool(element, self._AX.kAXFocusedAttribute):
                raise StaleTarget("the note body lost focus before typing")
        for character in str(text):
            for pressed in (True, False):
                self._Quartz.CGEventPost(
                    self._Quartz.kCGHIDEventTap, self._key_event(character, pressed))
            time.sleep(TYPE_DELAY_SEC)

    def read_note(self, editor_token):
        element = self._resolve_editor(editor_token)
        if element is None:
            raise StaleTarget("the created note could not be re-resolved for reading back")
        value = self._string(element, self._AX.kAXValueAttribute, MAX_AX_TEXT)
        title = value.splitlines()[0].strip() if value.strip() else ""
        return {"title": title[:MAX_TITLE], "body": value[:MAX_AX_TEXT]}

    # -- resolution -------------------------------------------------------

    def _application_root(self):
        application = next(
            (candidate for candidate in self._workspace.runningApplications()
             if candidate.bundleIdentifier() == self.bundle_id), None)
        if application is None:
            raise NotesNotRunning("Apple Notes is not running")
        pid = application.processIdentifier()
        return self._AX.AXUIElementCreateApplication(pid), pid

    def _main_window(self, root):
        windows = self._elements(root, self._AX.kAXWindowsAttribute)
        main = [(index, window) for index, window in enumerate(windows)
                if self._bool(window, self._AX.kAXMainAttribute)]
        if len(main) != 1:
            raise NotesWindowMismatch("Apple Notes does not have exactly one main window")
        index, window = main[0]
        return window, index, self._string(window, self._AX.kAXTitleAttribute)

    def _window_element(self, window_token):
        try:
            pid, index, title = str(window_token).split(":", 2)
            pid, index = int(pid), int(index)
        except ValueError:
            raise StaleTarget("the notes window token is not resolvable") from None
        root = self._AX.AXUIElementCreateApplication(pid)
        windows = self._elements(root, self._AX.kAXWindowsAttribute)
        if not 0 <= index < len(windows):
            raise StaleTarget("the observed notes window is gone")
        window = windows[index]
        if self._string(window, self._AX.kAXTitleAttribute) != title:
            raise NotesWindowMismatch("the window in that position is not the observed one")
        return window

    @staticmethod
    def _editor_token(window_token, path):
        return f"{window_token}#" + ".".join(str(step) for step in path)

    def _resolve_editor(self, editor_token):
        window_token, _, encoded = str(editor_token).partition("#")
        try:
            path = [int(step) for step in encoded.split(".")]
        except ValueError:
            return None
        try:
            element = self._window_element(window_token)
        except DesktopActionError:
            return None
        for step in path:
            children = self._elements(element, self._AX.kAXChildrenAttribute)
            if not 0 <= step < len(children):
                return None
            element = children[step]
        return element

    def _note_bodies(self, window):
        """Every enabled, non-secure note body in the window.

        A secure text field is never a note body: the flow refuses to type a
        spoken note into one and says so, instead of typing anyway.
        """
        bodies = []
        for path, element in self._walk(window)[1:]:
            role = self._string(element, self._AX.kAXRoleAttribute)
            subrole = self._string(element, self._AX.kAXSubroleAttribute)
            if subrole == SECURE_SUBROLE or role == SECURE_SUBROLE:
                raise SecureField("the notes window exposes a secure text field")
            if role in NOTE_EDITOR_ROLES and self._bool(
                    element, self._AX.kAXEnabledAttribute):
                bodies.append((path, element,
                               self._string(element, self._AX.kAXValueAttribute, MAX_AX_TEXT)))
        return bodies

    def _is_new_note_control(self, element):
        if self._string(element, self._AX.kAXRoleAttribute) != "AXButton":
            return False
        if not self._bool(element, self._AX.kAXEnabledAttribute):
            return False
        label = " ".join(filter(None, (
            self._string(element, self._AX.kAXTitleAttribute),
            self._string(element, self._AX.kAXDescriptionAttribute),
            self._string(element, self._AX.kAXIdentifierAttribute)))).casefold()
        return any(token in label for token in NEW_NOTE_TOKENS)

    def _walk(self, element):
        output, stack = [], [(element, [])]
        while stack and len(output) < MAX_NODES:
            current, path = stack.pop()
            output.append((path, current))
            if len(path) >= MAX_DEPTH:
                continue
            children = self._elements(current, self._AX.kAXChildrenAttribute)
            stack.extend((child, path + [index])
                         for index, child in reversed(list(enumerate(children))))
        return output

    def _key_event(self, character, pressed):
        source = self._Quartz.CGEventSourceCreate(
            self._Quartz.kCGEventSourceStateHIDSystemState)
        event = self._Quartz.CGEventCreateKeyboardEvent(source, 0, pressed)
        if event is None:
            raise DesktopActionError("cannot create a keyboard event")
        self._Quartz.CGEventKeyboardSetUnicodeString(event, len(character), character)
        return event

    def _value(self, element, attribute):
        error, value = self._AX.AXUIElementCopyAttributeValue(element, attribute, None)
        return value if error == 0 else None

    def _string(self, element, attribute, limit=MAX_EVIDENCE):
        value = self._value(element, attribute)
        return value[:limit] if isinstance(value, str) else ""

    def _bool(self, element, attribute):
        return bool(self._value(element, attribute))

    def _elements(self, element, attribute):
        value = self._value(element, attribute)
        return list(value) if value is not None else []


def _digest(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


class DesktopActions:
    """The typed Mac action surface handed to the voice executor."""

    def __init__(self, app_roots=None, max_apps=MAX_APPS, workspace=None, ax=None,
                 ax_limit=AX_OPERATION_LIMIT, frontmost_timeout=FRONTMOST_TIMEOUT_SEC,
                 clock=time.monotonic, sleeper=time.sleep, extra_bundles=None):
        self._app_roots = APP_ROOTS if app_roots is None else tuple(app_roots)
        # The production extras (Finder) come with the production roots only, so
        # an executor scoped to test roots sees exactly those roots.
        if extra_bundles is None:
            extra_bundles = EXTRA_BUNDLES if app_roots is None else ()
        self._extra_bundles = tuple(extra_bundles)
        self._inventory_lock = threading.Lock()
        self._inventory_cache = None           # (read at, {display: (id, path)})
        self._max_apps = max(1, int(max_apps))
        self._workspace = MacWorkspace() if workspace is None else workspace
        self._ax = BoundedAX(NotesAccessibility() if ax is None else ax, ax_limit)
        self._frontmost_timeout = max(0.0, float(frontmost_timeout))
        self._clock = clock
        self._sleeper = sleeper

    @classmethod
    def production(cls):
        return cls()

    def installed_apps(self):
        """Display name -> bundle id for every readable app in the roots."""
        return {name: identifier for name, (identifier, _path) in self._inventory().items()}

    def app_inventory(self):
        """Display name -> (bundle id, bundle path): what a voice catalog reads."""
        return dict(self._inventory())

    def open_app(self, bundle_id):
        """Open an installed app once, and only call it open once it is frontmost."""
        action = "open_app"
        if not isinstance(bundle_id, str) or not bundle_id.strip():
            return ActionResult(BLOCKED, action, "no bundle id was given")
        wanted = bundle_id.strip()

        def find(inventory):
            return next(((name, identifier, path)
                         for name, (identifier, path) in inventory.items()
                         if identifier == wanted), None)

        found = find(self._inventory())
        if found is None:
            found = find(self._inventory(refresh=True))   # installed since the last read
        if found is None:
            return ActionResult(BLOCKED, action,
                                f"{wanted} is not in the current installed-app inventory")
        name, identifier, path = found
        if not self._workspace.open_app(identifier, path):
            return ActionResult(FAILED, action,
                                f"NSWorkspace did not open {name} ({identifier})")
        reached, observed = self._await_frontmost(identifier)
        if not reached:
            return ActionResult(FAILED, action,
                                f"{name} ({identifier}) never became frontmost; "
                                f"frontmost was {observed!r}")
        return ActionResult(SUCCEEDED, action,
                            f"{name} ({identifier}) was opened once and is frontmost")

    def create_note(self, text):
        """Create exactly one Apple Notes note holding exactly ``text``."""
        action = "create_note"
        content, reason = _note_content(text)
        if content is None:
            return ActionResult(BLOCKED, action, reason)
        # The ceiling belongs to this note flow, not the lifetime of the pet.
        ax = BoundedAX(self._ax.backend, self._ax.limit)
        if not ax.is_trusted():
            return ActionResult(BLOCKED, action, "Ayra Pet has no Accessibility permission")
        if not self._workspace.activate(NOTES_BUNDLE_ID):
            return ActionResult(BLOCKED, action, "Apple Notes is not running")
        reached, observed = self._await_frontmost(NOTES_BUNDLE_ID)
        if not reached:
            return ActionResult(BLOCKED, action,
                                f"Apple Notes did not come to the front; "
                                f"frontmost was {observed!r}")

        def blocked(message):
            return ActionResult(BLOCKED, action, _bounded(message))

        try:
            window = ax.note_window()
        except DesktopActionError as error:
            return blocked(f"no single Notes window to write in: {error}")
        window_token = str(window.get("token") or "")
        before = str(window.get("editor") or "")

        try:
            ax.press_new_note(window_token)
        except RepeatedClick as error:
            return blocked(f"refused a second press of the new-note control: {error}")
        except DesktopActionError as error:
            return blocked(f"the new-note control was not usable: {error}")

        try:
            editor = ax.fresh_editor(window_token, before)
        except DesktopActionError as error:
            return blocked(f"no fresh note was observed after the press: {error}")
        token = str(editor.get("token") or "")
        if editor.get("secure"):
            return blocked("the focused note body is a secure field; nothing was typed")
        if not token or (before and token == before):
            return blocked("the observed note body is the one that existed before the "
                           "press; nothing was typed")

        try:
            ax.type_text(token, content)
        except StaleTarget as error:
            return blocked(f"the note body was gone before typing; nothing was typed: {error}")
        except DesktopActionError as error:
            return blocked(f"typing was refused; nothing was typed: {error}")

        try:
            readback = ax.read_note(token)
        except DesktopActionError as error:
            return blocked("the content was typed once and could not be read back: "
                           f"{error}")
        title = _bounded(readback.get("title") if isinstance(readback, dict) else "", MAX_TITLE)
        body = _bounded(readback.get("body") if isinstance(readback, dict) else "",
                        MAX_AX_TEXT)
        if title != content and content not in body:
            return blocked("the note read back without the spoken content; "
                           f"title={title!r}")
        return ActionResult(SUCCEEDED, action,
                            f"note created in Apple Notes; title={title!r} body={body!r}")

    def _inventory(self, refresh=False):
        """The installed-app inventory, read at most once per INVENTORY_TTL_SEC.

        Reading it means opening every bundle's Info.plist (~100 ms for ~150
        apps on this Mac) — far too slow to repeat inside a spoken "open X".
        Safe to call from the voice worker and the main thread at once.
        """
        with self._inventory_lock:
            now = self._clock()
            cache = self._inventory_cache
            if refresh or cache is None or now - cache[0] >= INVENTORY_TTL_SEC:
                cache = (now, _scan_apps(self._app_roots, self._max_apps,
                                         self._extra_bundles))
                self._inventory_cache = cache
            return cache[1]

    def _await_frontmost(self, bundle_id):
        """Poll until the bundle is frontmost; one observation, no retry of the action."""
        deadline = self._clock() + self._frontmost_timeout
        observed = self._workspace.frontmost_bundle_id()
        while True:
            if observed == bundle_id:
                return True, observed
            if self._clock() >= deadline:
                return False, observed
            self._sleeper(FRONTMOST_POLL_SEC)
            observed = self._workspace.frontmost_bundle_id()
