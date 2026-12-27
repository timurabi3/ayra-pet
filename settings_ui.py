#!/usr/bin/env python3
"""Settings window for the macOS Ayra pet.

Deliberately schema-driven. SCHEMA below is the single description of every
setting - label, where it lives in pet-behaviour.json, what kind of control it
gets and its range. The window is then generated in a loop, so adding a setting
later is one line here rather than another hand-placed control. That is the same
reason the pet's avoidance list is data rather than code: this surface exists to
be tinkered with.

Every control is continuous: dragging a slider retunes the live pet immediately.
Save writes pet-behaviour.json; Revert re-reads it; Defaults restores DEFAULTS.
"""
import copy
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

import objc
from AppKit import (
    NSBezelStyleRounded, NSButton, NSButtonTypeSwitch, NSColor, NSFont,
    NSLineBreakByWordWrapping, NSMakeRect, NSMakeSize, NSPopUpButton,
    NSSecureTextField, NSScrollView, NSSlider, NSTextField, NSTextView,
    NSView, NSWindow, NSWindowStyleMaskClosable, NSWindowStyleMaskResizable,
    NSWindowStyleMaskTitled, NSBackingStoreBuffered, NSApplication, NSWorkspace,
)
from Foundation import NSObject, NSURL

import updater

LEVEL_CHOICES = ["normal", "floating", "status", "screensaver"]

# (label, key path in the JSON, kind, lo/choices, hi, display format)
SCHEMA = [
    ("Appearance", [
        ("Pet size",               ("pet", "size_pt"),          "float", 48, 240, "%.0f pt"),
        ("Opacity",                ("pet", "opacity_pct"),      "float", 20, 100, "%.0f %%"),
        ("Stacking level",         ("pet", "window_level"),     "choice", LEVEL_CHOICES, None, None),
        ("Show transcript bubble", ("bubble", "enabled"),       "bool", None, None, None),
        ("Bubble width",           ("bubble", "width_pt"),      "float", 180, 620, "%.0f pt"),
        ("Bubble max height",      ("bubble", "max_height_pt"), "float", 60, 320, "%.0f pt"),
        ("Gap to pet",             ("bubble", "gap_pt"),        "float", 0, 40, "%.0f pt"),
        ("Text size",              ("bubble", "font_pt"),       "float", 8, 22, "%.0f pt"),
        ("Label size",             ("bubble", "label_font_pt"), "float", 6, 16, "%.0f pt"),
    ]),
    ("Chat history", [
        ("Show thinking and tools", ("chat", "show_process"), "bool", None, None, None),
    ]),
    ("Motion", [
        ("Roaming",                ("motion", "roam_enabled"),   "bool", None, None, None),
        ("Roam speed",             ("motion", "speed_pt_s"),    "float", 10, 300, "%.0f pt/s"),
        ("Frame time",             ("motion", "frame_ms"),      "float", 8, 120, "%.0f ms"),
        ("Pause min",              ("motion", "pause_min_s"),   "float", 0, 10, "%.1f s"),
        ("Pause max",              ("motion", "pause_max_s"),   "float", 0, 20, "%.1f s"),
        ("Candidates scored",      ("motion", "candidates"),    "int", 8, 200, "%.0f"),
        ("Pick from best",         ("motion", "pick_from_best"), "int", 1, 40, "%.0f"),
        ("Roam in every state",    ("motion", "roam_always"),   "bool", None, None, None),
        ("Window sampling",        ("window_sample_hz",),       "float", 0.2, 10, "%.1f Hz"),
    ]),
    ("Active space  —  geometry only; readable text is never collected", [
        ("Avoid text and controls", ("space_awareness", "enabled"), "bool", None, None, None),
        ("AI-assisted layout",     ("space_awareness", "ai_enabled"), "bool", None, None, None),
        ("Local scan interval",    ("space_awareness", "scan_interval_s"), "float", 1, 10, "%.1f s"),
        ("AI refresh interval",    ("space_awareness", "ai_interval_s"), "float", 15, 600, "%.0f s"),
    ]),
    ("Avoidance  —  0 means ignore; nothing here is ever a hard block", [
        ("Visible text",            ("avoid", "visible_text"),     "float", 0, 100, "%.0f %%"),
        ("Inputs / focused controls", ("avoid", "focused_control"), "float", 0, 100, "%.0f %%"),
        ("Other controls",          ("avoid", "controls"),         "float", 0, 100, "%.0f %%"),
        ("Images / media / canvas", ("avoid", "occupied_space"),   "float", 0, 100, "%.0f %%"),
        ("AI-occupied regions",     ("avoid", "ai_regions"),       "float", 0, 100, "%.0f %%"),
        ("Crossing occupied space", ("avoid", "path_crossing"),    "float", 0, 100, "%.0f %%"),
        ("Front window",           ("avoid", "front_window"),   "float", 0, 100, "%.0f %%"),
        ("Other windows",          ("avoid", "other_windows"),  "float", 0, 100, "%.0f %%"),
        ("Reading area / text",    ("avoid", "reading_area"),   "float", 0, 100, "%.0f %%"),
        ("Cursor / pointer",       ("avoid", "cursor"),         "float", 0, 100, "%.0f %%"),
        ("Bubble would clip",      ("avoid", "bubble_clipped"), "float", 0, 100, "%.0f %%"),
        ("Menubar / notch",        ("avoid", "menubar_notch"),  "float", 0, 100, "%.0f %%"),
        ("Dock",                   ("avoid", "dock"),           "float", 0, 100, "%.0f %%"),
        ("Dragged-away-from spot", ("avoid", "drag_origin"),    "float", 0, 100, "%.0f %%"),
    ]),
    ("Drag", [
        ("Hold after drop",        ("drag", "resume_seconds"),       "float", 0, 120, "%.0f s"),
        ("Origin radius",          ("drag", "origin_radius_pct"),    "float", 0, 60, "%.0f %%"),
        ("Origin fades over",      ("drag", "origin_decay_seconds"), "float", 10, 3600, "%.0f s"),
    ]),
    ("Voice", [
        ("Voice mode",             ("voice", "enabled"),        "bool", None, None, None),
        ("Speak replies",          ("voice", "speak_replies"),  "bool", None, None, None),
        ("Open apps by voice",     ("voice", "open_apps"),      "bool", None, None, None),
        ("Language",               ("voice", "locale"),         "choice", ["auto", "en-US", "de-DE", "tr-TR", "pl-PL", "fr-FR", "es-ES", "it-IT", "pt-BR", "nl-NL", "ru-RU", "uk-UA", "ar-SA", "zh-CN", "ja-JP", "ko-KR", "hi-IN", "sv-SE", "da-DK", "nb-NO", "fi-FI", "cs-CZ", "ro-RO", "hu-HU", "el-GR", "he-IL", "id-ID", "vi-VN", "th-TH"], None, None),
    ]),
    ("Updates", [
        ("Check automatically",  ("updates", "auto_check"),     "bool",   None, None, None),
        ("Auto-install updates", ("updates", "auto_install"),   "bool",   None, None, None),
        ("Check interval",       ("updates", "check_interval"), "choice", updater.CHECK_INTERVALS, None, None),
    ]),
]

DEFAULTS = {
    "chat": {"show_process": False},
    "avoid": {"front_window": 85, "other_windows": 25, "reading_area": 75, "cursor": 80,
              "bubble_clipped": 80, "menubar_notch": 70, "dock": 45, "drag_origin": 90,
              "visible_text": 100, "focused_control": 100, "controls": 65,
              "occupied_space": 80, "ai_regions": 75, "path_crossing": 65},
    "space_awareness": {"enabled": True, "ai_enabled": True,
                        "scan_interval_s": 2.0, "ai_interval_s": 60.0},
    "drag": {"resume_seconds": 15, "origin_radius_pct": 15, "origin_decay_seconds": 600},
    "motion": {"frame_ms": 16, "speed_pt_s": 25, "pause_min_s": 2.0, "pause_max_s": 5.0,
               "candidates": 64, "pick_from_best": 4, "roam_always": False,
               "roam_enabled": True},
    "pet": {"size_pt": 96, "opacity_pct": 100, "window_level": "status", "skin": "pikachu"},
    "bubble": {"enabled": True, "width_pt": 300, "max_height_pt": 130, "gap_pt": 10,
               "pad_pt": 10, "row_gap_pt": 6, "label_w_pt": 38, "nub_pt": 7,
               "font_pt": 11, "label_font_pt": 8},
    "window_sample_hz": 2,
    "voice": {"enabled": True, "speak_replies": False, "open_apps": True, "locale": "en-US"},
    "updates": dict(updater.DEFAULTS),
}


def dig(data, path, default=None):
    node = data
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def plant(data, path, value):
    node = data
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


HERE = os.path.dirname(os.path.abspath(__file__))


def _allowed_write_roots():
    return (
        HERE,
        os.path.expanduser("~/Library/Application Support/AyraPet"),
        tempfile.gettempdir(),
    )


def write_config_file(path, data):
    """Write `pet-behaviour.json` atomically inside allowed roots."""
    if "\x00" in str(path):
        raise ValueError(f"bad config path: {path!r}")
    target = Path(path).resolve()
    allowed = [Path(root).resolve() for root in _allowed_write_roots()]
    if not any(target == root or str(target).startswith(str(root) + os.sep)
               for root in allowed):
        raise ValueError(f"refusing config write outside allowed dirs: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    # ensure_ascii=False: the file is hand-edited and lives in git, and the
    # default escapes every em-dash in the comments to —. That made the
    # config churn between two representations depending on whether a human or
    # the app wrote it last.
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    os.replace(str(tmp), str(target))
    return str(target)


ROW_H = 30
LABEL_W = 190
CTRL_W = 250
READ_W = 74
PAD = 18
WIDTH = PAD * 2 + LABEL_W + 10 + CTRL_W + 10 + READ_W


def deep_update(target, source):
    """Write every key of `source` into `target`, descending into dicts, and
    leave what `source` does not name untouched."""
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            deep_update(target[key], value)
        else:
            target[key] = copy.deepcopy(value)
    return target


class SchemaWindow(NSObject):
    """Base for any schema-driven settings window. A subclass sets SCHEMA/DEFAULTS/
    TITLE as class attributes; construction, control creation, change handling, and
    save/revert/defaults are all here once. Hooks let a subclass special-case one
    field kind without the base class knowing what that field is for —
    model_ui.ModelWindow uses them for the API-key field, which must never touch
    pet-behaviour.json — and extra_buttons() lets a subclass add controls to the
    button bar (ModelWindow's "Test connection", for example)."""

    SCHEMA = []
    DEFAULTS = {}
    TITLE = "Ayra pet"

    def initWithConfig_onChange_(self, cfg, on_change):
        self = objc.super(SchemaWindow, self).init()
        if self is None:
            return None
        self.cfg = cfg
        self.on_change = on_change
        self.fields = []                 # flat list; a control's tag indexes it
        self.build()
        return self

    @objc.python_method
    def load_secret_value(self, path):
        return ""

    @objc.python_method
    def save_secret_value(self, path, value):
        pass

    @objc.python_method
    def on_field_changed(self, path, value):
        pass

    @objc.python_method
    def extra_buttons(self, canvas):
        return

    # ---------- construction ----------
    @objc.python_method
    def label(self, text, x, y, w, bold=False, grey=False):
        field = NSTextField.alloc().initWithFrame_(NSMakeRect(x, y, w, 18))
        field.setStringValue_(text)
        field.setBezeled_(False); field.setDrawsBackground_(False)
        field.setEditable_(False); field.setSelectable_(False)
        size = 12 if not bold else 13
        field.setFont_(NSFont.boldSystemFontOfSize_(size) if bold
                       else NSFont.systemFontOfSize_(size))
        if grey:
            field.setTextColor_(NSColor.secondaryLabelColor())
        return field

    @objc.python_method
    def build(self):
        rows = sum(len(items) for _, items in self.SCHEMA) + len(self.SCHEMA) * 2
        # 96, not 70: the button bar sits at y=16 and a subclass may put a
        # wrapped status line above it (ModelWindow does, at y=52..86).
        height = rows * ROW_H + 96
        canvas = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, WIDTH, height))
        y = height - 30

        for section, items in self.SCHEMA:
            canvas.addSubview_(self.label(section, PAD, y, WIDTH - PAD * 2, bold=True))
            y -= ROW_H
            for (text, path, kind, lo, hi, fmt) in items:
                canvas.addSubview_(self.label(text, PAD, y + 3, LABEL_W))
                x = PAD + LABEL_W + 10
                tag = len(self.fields)
                if kind == "secret":
                    value = self.load_secret_value(path)
                else:
                    value = dig(self.cfg.data, path, dig(self.DEFAULTS, path))
                readout = None

                if kind in ("float", "int"):
                    ctl = NSSlider.alloc().initWithFrame_(NSMakeRect(x, y, CTRL_W, 22))
                    ctl.setMinValue_(float(lo)); ctl.setMaxValue_(float(hi))
                    ctl.setFloatValue_(float(value if value is not None else lo))
                    ctl.setContinuous_(True)          # retune the live pet as you drag
                    readout = self.label(fmt % float(value or 0),
                                         x + CTRL_W + 10, y + 3, READ_W, grey=True)
                    canvas.addSubview_(readout)
                elif kind == "bool":
                    ctl = NSButton.alloc().initWithFrame_(NSMakeRect(x, y, CTRL_W, 22))
                    ctl.setButtonType_(NSButtonTypeSwitch)
                    ctl.setTitle_("")
                    ctl.setState_(1 if value else 0)
                elif kind == "choice":
                    ctl = NSPopUpButton.alloc().initWithFrame_pullsDown_(
                        NSMakeRect(x, y - 2, CTRL_W, 26), False)
                    choice_pairs = []
                    for entry in lo:
                        if isinstance(entry, (tuple, list)) and len(entry) == 2:
                            c_val, c_title = str(entry[0]), str(entry[1])
                        else:
                            c_val = str(entry)
                            c_title = "(none)" if c_val == "" else c_val
                        ctl.addItemWithTitle_(c_title)
                        ctl.lastItem().setRepresentedObject_(c_val)
                        choice_pairs.append((c_val, c_title))
                    val_str = "" if value is None else str(value)
                    for idx, (c_val, _) in enumerate(choice_pairs):
                        if c_val == val_str:
                            ctl.selectItemAtIndex_(idx)
                            break
                elif kind == "secret":
                    ctl = NSSecureTextField.alloc().initWithFrame_(NSMakeRect(x, y, CTRL_W, 22))
                    ctl.setStringValue_(str(value or ""))
                elif kind == "text_multiline":
                    ctl = NSTextView.alloc().initWithFrame_(NSMakeRect(x, y - 40, CTRL_W, 62))
                    ctl.setString_(str(value or ""))
                    ctl.setFont_(NSFont.systemFontOfSize_(11))
                else:                                  # text
                    ctl = NSTextField.alloc().initWithFrame_(NSMakeRect(x, y, CTRL_W, 22))
                    ctl.setStringValue_(str(value or ""))
                    ctl.setFont_(NSFont.monospacedSystemFontOfSize_weight_(11, 0))

                if kind != "text_multiline":
                    ctl.setTag_(tag)
                    ctl.setTarget_(self)
                    ctl.setAction_(b"changed:")
                canvas.addSubview_(ctl)
                self.fields.append({"path": path, "kind": kind, "fmt": fmt,
                                    "ctl": ctl, "readout": readout, "choices": lo})
                y -= (ROW_H + 40) if kind == "text_multiline" else ROW_H
            y -= ROW_H // 2

        # buttons
        bar = 16
        for title, sel, bx, bw in (("Defaults", b"defaults:", PAD, 82),
                                   ("Revert", b"revert:", PAD + 88, 76),
                                   ("Save", b"save:", WIDTH - PAD - 86, 86)):
            button = NSButton.alloc().initWithFrame_(NSMakeRect(bx, bar, bw, 30))
            button.setTitle_(title); button.setBezelStyle_(NSBezelStyleRounded)
            button.setTarget_(self); button.setAction_(sel)
            canvas.addSubview_(button)
        self.extra_buttons(canvas)

        scroll = NSScrollView.alloc().initWithFrame_(
            NSMakeRect(0, 0, WIDTH, min(height, 760)))
        scroll.setHasVerticalScroller_(True)
        scroll.setDocumentView_(canvas)

        self.window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, WIDTH, min(height, 760)),
            NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable,
            NSBackingStoreBuffered, False)
        self.window.setTitle_(self.TITLE)
        self.window.setContentView_(scroll)
        self.window.center()
        self.window.setReleasedWhenClosed_(False)

    # ---------- actions ----------
    def changed_(self, sender):
        field = self.fields[sender.tag()]
        kind = field["kind"]
        if kind == "float":
            value = float(sender.floatValue())
        elif kind == "int":
            value = int(round(sender.floatValue()))
        elif kind == "bool":
            value = bool(sender.state())
        elif kind == "choice":
            item = sender.selectedItem()
            if item is not None and item.representedObject() is not None:
                value = str(item.representedObject())
            else:
                value = str(sender.titleOfSelectedItem() or "")
        else:                                          # text, secret
            value = str(sender.stringValue())

        if kind == "secret":
            self.save_secret_value(field["path"], value)
        else:
            plant(self.cfg.data, field["path"], value)
        if field["readout"] is not None:
            field["readout"].setStringValue_(field["fmt"] % float(value))
        self.on_field_changed(field["path"], value)
        self.on_change()

    @objc.python_method
    def refresh(self):
        for field in self.fields:
            kind, ctl = field["kind"], field["ctl"]
            if kind == "secret":
                ctl.setStringValue_(self.load_secret_value(field["path"]))
                continue
            value = dig(self.cfg.data, field["path"], dig(self.DEFAULTS, field["path"]))
            if kind in ("float", "int"):
                ctl.setFloatValue_(float(value or 0))
                field["readout"].setStringValue_(field["fmt"] % float(value or 0))
            elif kind == "bool":
                ctl.setState_(1 if value else 0)
            elif kind == "choice":
                val_str = "" if value is None else str(value)
                for idx in range(ctl.numberOfItems()):
                    item = ctl.itemAtIndex_(idx)
                    rep = item.representedObject() if item is not None else None
                    if rep is not None and str(rep) == val_str:
                        ctl.selectItemAtIndex_(idx)
                        break
                else:
                    if val_str in field["choices"]:
                        ctl.selectItemWithTitle_(val_str)
            elif kind == "text_multiline":
                ctl.setString_(str(value or ""))
            else:
                ctl.setStringValue_(str(value or ""))
        self.on_change()

    def defaults_(self, sender):
        # Merge, do not replace: DEFAULTS names only the keys this window
        # edits. Replacing cfg.data wholesale erased everything else — the
        # model, the agent mode, the chat geometry — with one click.
        self.cfg.data = deep_update(copy.deepcopy(self.cfg.data), self.DEFAULTS)
        self.refresh()

    def revert_(self, sender):
        self.cfg._mtime = 0
        self.cfg.reload()
        self.refresh()

    @objc.python_method
    def report(self, message):
        """Say what happened. The base class only has the log; a subclass with
        somewhere on screen to put it overrides this."""
        print(f"[ayra-pet] {self.TITLE}: {message}", flush=True)

    def save_(self, sender):
        # Commit whatever is still being edited. A focused field keeps its text
        # in the window's field editor, so reading stringValue() without this
        # returns the value from BEFORE the user typed — which is one way a
        # freshly pasted key gets saved as empty.
        if self.window is not None:
            self.window.makeFirstResponder_(None)

        secret_len = None
        for field in self.fields:
            if field["kind"] == "text_multiline":
                plant(self.cfg.data, field["path"], str(field["ctl"].string()))
            elif field["kind"] == "text":
                plant(self.cfg.data, field["path"], str(field["ctl"].stringValue()).strip())
            elif field["kind"] == "secret":
                # Keychain-backed and deliberately absent from the JSON, so Save
                # has to write it explicitly. It used to persist ONLY as a side
                # effect of the field's changed: action firing; when that did not
                # happen Save reported success and stored nothing, and the chat
                # went on answering "No API key set" (live, 2026-09-06).
                value = str(field["ctl"].stringValue())
                self.save_secret_value(field["path"], value)
                secret_len = len(value)

        try:
            write_config_file(self.cfg.path, self.cfg.data)
            # We just wrote the file ourselves; adopt its mtime so the watcher
            # does not immediately re-read what it already has.
            self.cfg._mtime = 0
            self.cfg.reload()
        except Exception as exc:
            self.report(f"save failed: {exc}")
            return

        self.on_change()

        if secret_len is None:
            self.report("saved")
        elif secret_len:
            # The length, never the value. A key that pasted short is the
            # difference between working and not, and "6 dots" is unreadable —
            # this makes the truncation visible instead of a mystery.
            self.report(f"saved — API key stored ({secret_len} chars)")
        else:
            self.report("saved — API key cleared")

    @objc.python_method
    def show(self):
        # Re-read before showing. The window is built once and reused
        # (openModel_/openSettings_ keep the instance), so a field populated
        # when no key existed would otherwise stay empty forever — and now that
        # Save writes secrets, saving that stale empty field would DELETE a key
        # stored since.
        self.refresh()
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)


class SettingsWindow(SchemaWindow):
    SCHEMA = SCHEMA
    DEFAULTS = DEFAULTS
    TITLE = "Ayra pet — Settings"

    @objc.python_method
    def extra_buttons(self, canvas):
        self._pending_release = None
        self._update_busy = False
        self._update_lock = threading.Lock()
        self._last_check_result = None
        self.on_open_model = None

        model_btn = NSButton.alloc().initWithFrame_(
            NSMakeRect(PAD + 172, 16, 116, 30))
        model_btn.setTitle_("AI Model…")
        model_btn.setBezelStyle_(NSBezelStyleRounded)
        model_btn.setTarget_(self)
        model_btn.setAction_(b"openModelFromSettings:")
        canvas.addSubview_(model_btn)
        self.model_button = model_btn

        button = NSButton.alloc().initWithFrame_(
            NSMakeRect(WIDTH - PAD - 86 - 152, 16, 146, 30))
        button.setTitle_("Check for Updates")
        button.setBezelStyle_(NSBezelStyleRounded)
        button.setTarget_(self)
        button.setAction_(b"checkUpdates:")
        canvas.addSubview_(button)
        self.update_button = button

        status = NSTextField.alloc().initWithFrame_(
            NSMakeRect(PAD, 52, WIDTH - 2 * PAD, 34))
        status.setStringValue_(f"Ayra Pet v{updater.current_version()}")
        status.setBezeled_(False)
        status.setDrawsBackground_(False)
        status.setEditable_(False)
        status.setSelectable_(True)
        status.setFont_(NSFont.systemFontOfSize_(11))
        status.cell().setWraps_(True)
        status.cell().setLineBreakMode_(NSLineBreakByWordWrapping)
        status.setTextColor_(NSColor.secondaryLabelColor())
        canvas.addSubview_(status)
        self.status_label = status

    @objc.python_method
    def report(self, message):
        print(f"[ayra-pet] {self.TITLE}: {message}", flush=True)
        status = getattr(self, "status_label", None)
        if status is not None:
            status.setStringValue_(f"Ayra Pet v{updater.current_version()} · {message}")

    @objc.python_method
    def set_discovered_release(self, release):
        if release is None:
            return
        self._pending_release = release
        btn = getattr(self, "update_button", None)
        if btn is not None and not self._update_busy:
            btn.setTitle_(f"Install v{release.version}")
        status = getattr(self, "status_label", None)
        if status is not None and not self._update_busy:
            status.setStringValue_(
                f"Update available: v{release.version} (current v{updater.current_version()}) "
                "— click Install to update."
            )

    def openModelFromSettings_(self, sender):
        cb = getattr(self, "on_open_model", None)
        if cb is not None:
            cb()

    def checkUpdates_(self, sender):
        if self._update_busy:
            return
        if self._pending_release is not None:
            self._start_install(self._pending_release)
            return
        self._update_busy = True
        if getattr(self, "update_button", None) is not None:
            self.update_button.setEnabled_(False)
        if getattr(self, "status_label", None) is not None:
            self.status_label.setStringValue_("Checking GitHub for updates…")
        threading.Thread(target=self._run_update_check, daemon=True).start()

    @objc.python_method
    def _run_update_check(self):
        result = updater.check_for_update()
        with self._update_lock:
            self._last_check_result = result
        self.performSelectorOnMainThread_withObject_waitUntilDone_(
            b"updateCheckDone:", None, False)

    def updateCheckDone_(self, _ignored):
        with self._update_lock:
            result = self._last_check_result
        self._update_busy = False
        btn = getattr(self, "update_button", None)
        if btn is not None:
            btn.setEnabled_(True)
        if result is None:
            return
        if result.status == "update_available" and result.release is not None:
            self.set_discovered_release(result.release)
        elif result.status == "up_to_date":
            self._pending_release = None
            if btn is not None:
                btn.setTitle_("Check for Updates")
            if getattr(self, "status_label", None) is not None:
                self.status_label.setStringValue_(
                    f"✓ Ayra Pet v{result.current_version} is up to date")
        else:
            if btn is not None:
                btn.setTitle_("Check for Updates")
            if getattr(self, "status_label", None) is not None:
                self.status_label.setStringValue_(
                    f"✗ Update check failed: {result.message}")

    @objc.python_method
    def _start_install(self, release):
        app_path = updater.running_app_bundle_path()
        if app_path is None:
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(release.html_url))
            if getattr(self, "status_label", None) is not None:
                self.status_label.setStringValue_(
                    f"Source install — opened v{release.version} release page.")
            return

        can_replace, reason = updater.can_replace_bundle(app_path)
        self._update_busy = True
        btn = getattr(self, "update_button", None)
        if btn is not None:
            btn.setEnabled_(False)
        if getattr(self, "status_label", None) is not None:
            self.status_label.setStringValue_(f"Downloading v{release.version}…")
        threading.Thread(
            target=self._run_install_worker,
            args=(release, app_path, can_replace, reason),
            daemon=True,
        ).start()

    @objc.python_method
    def _run_install_worker(self, release, app_path, can_replace, reason):
        temp_dir = Path(tempfile.mkdtemp(prefix="ayra-update-"))
        last_report = [0.0, -1]

        def on_progress(done, total):
            now = time.monotonic()
            pct = int(done * 100 / total) if total > 0 else -1
            if pct >= 0 and (pct - last_report[1] >= 5 or now - last_report[0] >= 0.25):
                last_report[0] = now
                last_report[1] = pct
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    b"setUpdateStatus:", f"Downloading v{release.version} ({pct}%)…", False)

        try:
            dmg_path = updater.download_and_verify(release, temp_dir, progress_cb=on_progress)
            if not can_replace:
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    b"openDmgFallback:", f"{dmg_path}\n{reason}", False)
                return
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"setUpdateStatus:", f"Verifying {updater.APP_BUNDLE_NAME}…", False)
            staged_app = updater.stage_app_from_dmg(dmg_path, temp_dir / "stage")
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"setUpdateStatus:", f"Installing v{release.version} & relaunching…", False)
            updater.spawn_replace_and_relaunch(app_path, staged_app, temp_dir)
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"terminateForUpdate:", None, False)
        except Exception as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"finishInstallError:", f"✗ Update failed: {exc}", False)

    def setUpdateStatus_(self, text):
        status = getattr(self, "status_label", None)
        if status is not None:
            status.setStringValue_(str(text))

    def openDmgFallback_(self, payload):
        dmg_str, _, reason = str(payload).partition("\n")
        self._update_busy = False
        btn = getattr(self, "update_button", None)
        if btn is not None:
            btn.setEnabled_(True)
        NSWorkspace.sharedWorkspace().openFile_(dmg_str)
        if getattr(self, "status_label", None) is not None:
            self.status_label.setStringValue_(reason or "Opened downloaded DMG.")

    def finishInstallError_(self, text):
        self._update_busy = False
        btn = getattr(self, "update_button", None)
        if btn is not None:
            btn.setEnabled_(True)
        if getattr(self, "status_label", None) is not None:
            self.status_label.setStringValue_(str(text))

    def terminateForUpdate_(self, _ignored):
        NSApplication.sharedApplication().terminate_(None)
