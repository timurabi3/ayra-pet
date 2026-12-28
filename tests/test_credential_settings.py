"""Offscreen Model window with a synthetic credential store. No calls to macOS security."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import AppKit
import pytest

import model_ui
import providers
import settings_ui


class FakeStore:
    def __init__(self):
        self.items = {}
        self.reject = set()
        self.writes = []

    def run(self, args, **kwargs):
        assert args[0] == "/usr/bin/security"
        operation = {"find-generic-password": "read", "add-generic-password": "write",
                     "delete-generic-password": "delete"}[args[1]]
        provider = args[args.index("-a") + 1]
        if operation != "read":
            self.writes.append((provider, operation))
        code = 1 if operation in self.reject else 0
        if not code and operation == "read" and provider not in self.items:
            code = 44
        if code and kwargs.get("check"):
            raise subprocess.CalledProcessError(code, ["synthetic helper"])
        if not code:
            if operation == "write":
                self.items[provider] = args[args.index("-w") + 1]
            elif operation == "delete":
                self.items.pop(provider, None)
        return SimpleNamespace(returncode=code, stdout=self.items.get(provider, ""), stderr="")


@pytest.fixture()
def editor(tmp_path, monkeypatch):
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
    store = FakeStore()
    helper = SimpleNamespace(run=store.run, CalledProcessError=subprocess.CalledProcessError)
    monkeypatch.setattr(providers, "subprocess", helper)
    config = SimpleNamespace(path=str(tmp_path / "model.json"), data=deepcopy(model_ui.MODEL_DEFAULTS))
    settings_ui.write_config_file(config.path, config.data)
    config.reload = lambda: setattr(config, "data", json.loads(Path(config.path).read_text()))
    window = model_ui.ModelWindow.alloc().initWithConfig_onChange_(config, lambda: None)
    fields = {field["path"][-1]: field["ctl"] for field in window.fields}
    yield window, fields, store, config
    assert not window.window.isVisible()
    window.window.close()


def test_unreadable_existing_key_survives_an_unrelated_save(editor):
    window, fields, store, cfg = editor
    store.items["anthropic"] = "previous"
    store.reject.add("read")
    window.refresh()
    fields["model_name"].setStringValue_("edited-model")
    window.save_(None)
    assert store.writes == []
    assert store.items["anthropic"] == "previous"
    assert cfg.data["model"]["model_name"] == "edited-model"
    assert "unavailable" in str(window.test_status.stringValue()).lower()
    assert "api_key" not in cfg.data["model"]


def test_key_change_requires_explicit_save_and_allows_revert(editor):
    window, fields, store, cfg = editor
    store.items["anthropic"] = "previous"
    window.refresh()
    window.save_(None)
    fields["api_key"].setStringValue_("")
    window.changed_(fields["api_key"])
    assert not store.writes
    window.revert_(None)
    assert fields["api_key"].stringValue() == "previous"
    window.save_(None)
    assert not store.writes


@pytest.mark.parametrize("operation", ["write", "delete"])
def test_failed_key_operation_keeps_draft_for_retry(editor, operation, capsys):
    window, fields, store, cfg = editor
    previous = Path(cfg.path).read_bytes()
    store.items["anthropic"] = "previous"
    window.refresh()
    expected = "replacement-value" if operation == "write" else ""
    fields["api_key"].setStringValue_(expected)
    fields["model_name"].setStringValue_("kept-model")
    store.reject.add(operation)
    window.save_(None)
    assert Path(cfg.path).read_bytes() == previous
    assert fields["api_key"].stringValue() == expected
    assert fields["model_name"].stringValue() == "kept-model"
    assert "retry" in str(window.test_status.stringValue()).lower()
    store.reject.clear()
    window.save_(None)
    assert store.items.get("anthropic", "") == expected
    assert cfg.data["model"]["model_name"] == "kept-model"
    assert "api_key" not in cfg.data["model"]
    messages = capsys.readouterr().out + str(window.test_status.stringValue())
    assert all(value not in messages for value in ["previous", "replacement-value", "chars"])


def test_failed_read_cannot_silently_replace_a_key(editor):
    window, fields, store, cfg = editor
    store.items["anthropic"] = "old-value"
    store.reject.add("read")
    window.refresh()
    fields["api_key"].setStringValue_("new-value")
    window.save_(None)
    assert not store.writes
    assert store.items["anthropic"] == "old-value"
    assert "revert" in str(window.test_status.stringValue()).lower()
    store.reject.clear()
    window.revert_(None)
    assert fields["api_key"].stringValue() == "old-value"


def test_new_key_saved_once_and_never_written_to_json(editor):
    window, fields, store, cfg = editor
    fields["api_key"].setStringValue_("local-sample")
    window.changed_(fields["api_key"])
    assert not store.writes
    window.save_(None)
    window.save_(None)
    assert store.writes == [("anthropic", "write")]
    assert "local-sample" not in Path(cfg.path).read_text()


def test_external_change_during_edit_is_preserved(editor):
    window, fields, store, cfg = editor
    store.items["anthropic"] = "previous"
    window.refresh()
    fields["api_key"].setStringValue_("")
    store.items["anthropic"] = "new-external"
    window.save_(None)
    assert not store.writes
    assert store.items["anthropic"] == "new-external"
    assert "revert" in str(window.test_status.stringValue()).lower()
    window.revert_(None)
    assert fields["api_key"].stringValue() == "new-external"


def test_access_lost_while_editing_is_retryable(editor):
    window, fields, store, cfg = editor
    fields["api_key"].setStringValue_("new-value")
    store.reject.add("read")
    window.save_(None)
    assert not store.writes
    assert "retry" in str(window.test_status.stringValue()).lower()
    store.reject.clear()
    window.save_(None)
    assert store.items["anthropic"] == "new-value"
