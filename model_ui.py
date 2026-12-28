#!/usr/bin/env python3
"""The Model window: right-click -> Model… Two sections — Provider (service,
API key in macOS Keychain, model name, plus "Test connection") and Advanced
(temperature, max tokens, top-p, Ollama context size, system prompt).
"""
import hashlib
import subprocess
import threading

import objc
from AppKit import (NSBezelStyleRounded, NSButton, NSColor, NSFont,
                    NSLineBreakByWordWrapping, NSMakeRect)

import providers
from settings_ui import PAD, SchemaWindow, dig, plant, WIDTH

MODEL_SCHEMA = [
    ("Provider & Credentials", [
        ("Provider",           ("model", "provider"),    "choice", providers.PROVIDER_IDS, None, None),
        ("Model name",         ("model", "model_name"),  "text",   None, None, None),
        ("API key (Keychain)", ("model", "api_key"),     "secret", None, None, None),
        ("Endpoint URL",       ("model", "base_url"),    "text",   None, None, None),
    ]),
    ("Reasoning & Fallback", [
        ("Thinking effort",    ("agent", "reasoning_effort"),   "choice", [("", "(provider default)"), "low", "medium", "high", "max"], None, None),
        ("Fallback provider",  ("model", "fallback_provider"),  "choice", [("", "(none)")] + list(providers.PROVIDER_IDS), None, None),
        ("Fallback model",     ("model", "fallback_model"),     "text",   None, None, None),
    ]),
    ("Smart Model Router (Fast / Strong)", [
        ("Auto-route Fast / Strong", ("model", "router", "enabled"),          "bool",   None, None, None),
        ("Fast tier provider",       ("model", "router", "fast", "provider"), "choice", providers.PROVIDER_IDS, None, None),
        ("Fast tier model",          ("model", "router", "fast", "model"),    "text",   None, None, None),
        ("Strong tier provider",     ("model", "router", "strong", "provider"), "choice", providers.PROVIDER_IDS, None, None),
        ("Strong tier model",        ("model", "router", "strong", "model"),  "text",   None, None, None),
    ]),
    ("Advanced Generation", [
        ("Temperature",      ("model", "temperature"),   "float", 0.0, 2.0, "%.2f"),
        ("Max tokens",       ("model", "max_tokens"),    "int",   64, 16384, "%.0f"),
        ("Top P",            ("model", "top_p"),         "float", 0.0, 1.0, "%.2f"),
        ("Context (Ollama)", ("model", "num_ctx"),       "int",   1024, 65536, "%.0f"),
        ("System prompt",    ("model", "system_prompt"), "text_multiline", None, None, None),
    ]),
]

MODEL_DEFAULTS = {
    "model": {
        "provider": "anthropic",
        "model_name": "claude-sonnet-4-5",
        "base_url": "",
        "fallback_provider": "",
        "fallback_model": "",
        "temperature": 0.7,
        "max_tokens": 1024,
        "top_p": 1.0,
        "num_ctx": providers.OLLAMA_DEFAULT_NUM_CTX,
        "system_prompt": ("You are Ayra, a helpful desktop pet living on macOS. "
                          "Keep replies concise, clear, and practical."),
        "router": {
            "enabled": False,
            "fast": {"provider": "gemini", "model": "gemini-2.5-flash"},
            "strong": {"provider": "anthropic", "model": "claude-sonnet-4-5"},
        },
    },
    "agent": {
        "reasoning_effort": "medium",
    },
}


def test_provider(provider, cfg, api_key):
    """One minimal real request, cheap by construction: max_tokens forced to 16,
    no system prompt. Returns (ok, message) safe to show inline in the window."""
    probe = dict(cfg)
    probe["max_tokens"] = 16
    probe["system_prompt"] = ""
    try:
        reply = providers.send_chat(
            provider, probe, api_key,
            [{"role": "user", "content": "Reply with the single word: ok"}], timeout=15)
    except providers.ChatError as exc:
        return False, str(exc)[:300]   # the label wraps now; do not clip the reason
    return True, (reply.strip()[:60] or "connected")


class ModelWindow(SchemaWindow):
    SCHEMA = MODEL_SCHEMA
    DEFAULTS = MODEL_DEFAULTS
    TITLE = "Ayra pet — Model"

    @objc.python_method
    def current_provider(self):
        return dig(self.cfg.data, ("model", "provider"), "anthropic")

    @objc.python_method
    def load_secret_value(self, path):
        provider = self.current_provider()
        value = providers.key_for_editing(provider)
        # Compare against this window's original field, never the JSON config.
        self._key_provider = provider
        self._key_snapshot = hashlib.sha256(value.encode()).digest() if value is not None else None
        status = getattr(self, "test_status", None)
        if status is not None:
            status.setStringValue_(self._key_read_status())
        return value or ""

    @objc.python_method
    def _key_read_status(self):
        if self._key_snapshot is None:
            return "Keychain unavailable. Your key is unchanged. Choose Revert to reload it."
        return ""

    @objc.python_method
    def save_secret_value(self, path, value):
        provider = self.current_provider()
        if provider != self._key_provider:
            self.report("Provider changed. Choose Revert before editing the API key.")
            return False
        if self._key_snapshot is None:
            if value:
                self.report(self._key_read_status())
                return False
            return self._key_read_status()
        snapshot = hashlib.sha256(value.encode()).digest()
        if snapshot == self._key_snapshot:
            return "API key unchanged."
        current = providers.key_for_editing(provider)
        if current is None:
            self.report("Keychain unavailable. Check access and retry Save.")
            return False
        if hashlib.sha256(current.encode()).digest() != self._key_snapshot:
            self.report("The key changed elsewhere. Choose Revert to reload it before saving.")
            return False
        try:
            if value:
                providers.save_key(provider, value)
            else:
                providers.delete_key(provider)
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
            # A subprocess exception may include the credential in its arguments.
            self.report("Could not update the API key. Check Keychain access and retry Save.")
            return False
        self._key_snapshot = snapshot
        return "API key stored." if value else "API key cleared."

    @objc.python_method
    def report(self, message):
        """This window has a status line next to Test — use it. Printing to a
        log the user never opens is how "Model saved" and "No API key set for
        deepseek" managed to both be true at the same time."""
        print(f"[ayra-pet] {self.TITLE}: {message}", flush=True)
        status = getattr(self, "test_status", None)
        if status is not None:
            status.setStringValue_(str(message))

    @objc.python_method
    def on_field_changed(self, path, value):
        if path != ("model", "provider"):
            return
        known_defaults = {p["default_model"] for p in providers.PROVIDERS if p.get("default_model")}
        new_default = providers.provider_by_id(value).get("default_model") or ""
        for field in self.fields:
            if field["kind"] == "secret":
                field["ctl"].setStringValue_(self.load_secret_value(field["path"]))
            elif field["path"] == ("model", "model_name"):
                current = str(field["ctl"].stringValue() or "").strip()
                if (not current or current in known_defaults) and new_default:
                    field["ctl"].setStringValue_(new_default)
                    plant(self.cfg.data, ("model", "model_name"), new_default)

    @objc.python_method
    def extra_buttons(self, canvas):
        placeholders = {
            ("model", "model_name"): "e.g. claude-sonnet-4-5, gpt-4.1, qwen2.5:7b",
            ("model", "api_key"): "Stored safely in macOS Keychain",
            ("model", "base_url"): "Optional (Custom / Ollama URL, e.g. http://localhost:1234/v1)",
            ("model", "fallback_model"): "Optional fallback model name",
            ("model", "router", "fast", "model"): "e.g. gemini-2.5-flash",
            ("model", "router", "strong", "model"): "e.g. claude-sonnet-4-5",
        }
        for field in self.fields:
            hint = placeholders.get(field["path"])
            if hint and hasattr(field["ctl"], "setPlaceholderString_"):
                field["ctl"].setPlaceholderString_(hint)

        button = NSButton.alloc().initWithFrame_(
            NSMakeRect(WIDTH - PAD - 86 - 134, 16, 128, 30))
        button.setTitle_("Test connection")
        button.setBezelStyle_(NSBezelStyleRounded)
        button.setTarget_(self)
        button.setAction_(b"testConnection:")
        canvas.addSubview_(button)
        self.test_button = button

        # Full width, above the buttons, and selectable. At its old 100 pt it
        # rendered `deepseek said 401: Authentication Fails, Your api key ... is
        # invalid` as "✗ deepseek" — the one line that identified the problem was
        # the part it cut off. Provider errors are sentences; give them room.
        from AppKit import NSTextField
        status = NSTextField.alloc().initWithFrame_(
            NSMakeRect(PAD, 52, WIDTH - 2 * PAD, 34))
        status.setStringValue_("")
        status.setBezeled_(False); status.setDrawsBackground_(False)
        status.setEditable_(False)
        status.setSelectable_(True)          # so the error can be copied out
        status.setFont_(NSFont.systemFontOfSize_(11))
        status.cell().setWraps_(True)
        status.cell().setLineBreakMode_(NSLineBreakByWordWrapping)
        status.setTextColor_(NSColor.secondaryLabelColor())
        canvas.addSubview_(status)
        self.test_status = status
        status.setStringValue_(self._key_read_status())

    # ---------- test connection ----------
    @objc.python_method
    def _live_model_cfg(self):
        """The window's *current* control values as a flat model cfg dict (same
        shape as cfg.data["model"]) — the test button must test what's on
        screen, not what was last saved."""
        live = {}
        for field in self.fields:
            kind, ctl, path = field["kind"], field["ctl"], field["path"]
            if kind == "secret":
                continue                                   # handled separately
            if kind in ("float",):
                value = float(ctl.floatValue())
            elif kind == "int":
                value = int(round(ctl.floatValue()))
            elif kind == "bool":
                value = bool(ctl.state())
            elif kind == "choice":
                item = ctl.selectedItem()
                if item is not None and item.representedObject() is not None:
                    value = str(item.representedObject())
                else:
                    value = str(ctl.titleOfSelectedItem() or "")
            elif kind == "text_multiline":
                value = str(ctl.string())
            else:
                value = str(ctl.stringValue())
            if len(path) == 2 and path[0] == "model":
                live[path[1]] = value
            elif path == ("agent", "reasoning_effort") and value:
                live["reasoning_effort"] = value
        return live

    def testConnection_(self, sender):
        cfg = self._live_model_cfg()
        provider = cfg.get("provider", "anthropic")
        key_field = next((f for f in self.fields if f["kind"] == "secret"), None)
        typed_key = str(key_field["ctl"].stringValue()) if key_field else ""
        stored_key = providers.load_key(provider) if (providers.needs_key(provider) or provider == "custom") else ""
        api_key = typed_key or stored_key
        source = ("typed in this window" if typed_key else
                  "stored in Keychain" if stored_key else "none")
        if provider == "custom":
            key_note = f"{len(api_key)} chars" if api_key else "no key (optional)"
        else:
            key_note = f"{len(api_key)} chars" if providers.needs_key(provider) else "local"
        self.test_status.setStringValue_(
            f"Testing {cfg.get('model_name', '?')} ({source}, {key_note})…")
        threading.Thread(target=self._run_test, args=(provider, cfg, api_key),
                         daemon=True).start()

    @objc.python_method
    def _run_test(self, provider, cfg, api_key):
        ok, message = test_provider(provider, cfg, api_key)
        text = ("✓ " if ok else "✗ ") + message
        self.performSelectorOnMainThread_withObject_waitUntilDone_(
            b"setTestResult:", text, False)

    def setTestResult_(self, text):
        self.test_status.setStringValue_(str(text))
