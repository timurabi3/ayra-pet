"""Regression coverage for the v1.1.5 cursor-chain and chat-opening fixes."""
import ast
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

import ui_control
from tools import ToolError


def test_cursor_allows_100_actions_per_turn_and_refuses_the_101st(monkeypatch):
    turn = "release-v1.1.5-budget-test"
    monkeypatch.setattr(ui_control, "_turn_id", lambda: turn)
    cursor = {"id": "release-test", "label": "Release test"}
    key = (cursor["id"], turn)
    ui_control._budgets.pop(key, None)
    try:
        ui_control._budget_and_rate(cursor, count=100)
        assert ui_control._budgets[key] == 100
        with pytest.raises(ToolError, match="action budget reached"):
            ui_control._budget_and_rate(cursor)
    finally:
        ui_control._budgets.pop(key, None)


def test_cursor_batch_accepts_100_steps_and_refuses_101(monkeypatch):
    captured = {}

    def fake_run(tool, params, steps, inspect_token, mode, confirm):
        captured.update(tool=tool, count=len(steps), token=inspect_token)
        return "planned"

    monkeypatch.setattr(ui_control, "_run_action", fake_run)
    steps = [{"action": "wait", "ms": 0} for _ in range(100)]
    assert ui_control.cursor_batch(steps, "test-token") == "planned"
    assert captured == {"tool": "cursor_batch", "count": 100, "token": "test-token"}
    assert ui_control.tools.REGISTRY["cursor_batch"]["schema"]["properties"][
        "actions"]["maxItems"] == 100
    with pytest.raises(ToolError, match="at most 100 steps"):
        ui_control.cursor_batch(steps + [{"action": "wait", "ms": 0}], "test-token")


def _controller_method(name):
    """Compile one pure controller method without importing AppKit or creating a pet."""
    source = Path(__file__).resolve().parents[1] / "ayra_pet_mac.py"
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    controller = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == "PetController")
    method = next(node for node in controller.body
                  if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and node.name == name)
    method.decorator_list = []
    module = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {"time": time}
    exec(compile(module, str(source), "exec"), namespace)
    return namespace[name]


class _FakeScrollState:
    def __init__(self, *, follow_tail, running=False, voice=False):
        self._chat_follow_tail = follow_tail
        self._live_scroll_until = 0.0
        self._running = running
        self._voice = voice
        self.chat_doc = SimpleNamespace(
            frame=lambda: SimpleNamespace(size=SimpleNamespace(height=500.0)))
        clip = SimpleNamespace(bounds=lambda: SimpleNamespace(
            size=SimpleNamespace(height=200.0)))
        self.chat_scroll = SimpleNamespace(contentView=lambda: clip)

    def _turn_running(self):
        return self._running

    def _voice_session_open(self):
        return self._voice

    def _newest_exchange_top(self):
        return 40.0


def test_idle_chat_open_follows_the_latest_row():
    desired_scroll_offset = _controller_method("_desired_scroll_offset")
    opened = _FakeScrollState(follow_tail=True)
    settled = _FakeScrollState(follow_tail=False)
    assert desired_scroll_offset(opened) == 300.0
    assert desired_scroll_offset(settled) == 0.0


def test_live_and_voice_scroll_rules_still_take_precedence():
    desired_scroll_offset = _controller_method("_desired_scroll_offset")
    live = _FakeScrollState(follow_tail=False, running=True)
    voice = _FakeScrollState(follow_tail=True, voice=True)
    assert desired_scroll_offset(live) == 300.0
    assert desired_scroll_offset(voice) == 40.0
