"""Terminal-like prompt recall, without taking over AppKit's text editing."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from prompt_history import PromptHistory


def test_up_walks_back_and_down_returns_the_exact_draft():
    history = PromptHistory()
    history.record("first")
    history.record("second")

    assert history.previous("  unfinished draft  ") == "second"
    assert history.previous("ignored while navigating") == "first"
    assert history.previous("ignored while navigating") == "first"
    assert history.next() == "second"
    assert history.next() == "  unfinished draft  "
    assert history.next() is None


def test_empty_and_consecutive_duplicate_prompts_are_not_entries():
    history = PromptHistory()
    history.record("")
    history.record("   ")
    history.record("same")
    history.record("same")
    history.record("other")
    history.record("same")

    assert history.previous("") == "same"
    assert history.previous("") == "other"
    assert history.previous("") == "same"
    assert history.previous("") == "same"


def test_editing_a_recalled_prompt_preserves_it_as_the_new_draft():
    history = PromptHistory()
    history.record("first")
    history.record("second")
    assert history.previous("original") == "second"

    history.edited("second, edited")

    assert history.navigating is False
    assert history.next() is None
    assert history.previous("second, edited") == "second"
    assert history.next() == "second, edited"


def test_sending_resets_navigation_and_deduplicates_against_the_latest_entry():
    history = PromptHistory()
    history.record("first")
    history.record("second")
    assert history.previous("draft") == "second"

    history.record("second")

    assert history.navigating is False
    assert history.previous("new draft") == "second"
    assert history.previous("") == "first"


def test_restore_keeps_local_text_but_excludes_voice_remote_and_core_rows():
    history = PromptHistory.from_events([
        {"kind": "user", "text": "old local typed", "done": True},
        {"kind": "user", "text": "typed", "source": "typed", "done": True},
        {"kind": "user", "text": "spoken", "source": "voice", "done": True},
        {"kind": "user", "text": "remote", "remote": "pi-voice", "done": True},
        {"kind": "user", "text": "core-owned", "owner": "core", "done": True},
        {"kind": "user", "text": "unfinished", "done": False},
        {"kind": "reply", "text": "not a prompt", "done": True},
    ])

    assert history.previous("") == "typed"
    assert history.previous("") == "old local typed"
    assert history.previous("") == "old local typed"


def test_clear_forgets_prompts_and_any_saved_draft():
    history = PromptHistory()
    history.record("private prompt")
    assert history.previous("draft") == "private prompt"

    history.clear()

    assert history.previous("draft") is None
    assert history.next() is None


@pytest.fixture(scope="module")
def controller():
    import ayra_pet_mac
    from AppKit import NSApplication

    NSApplication.sharedApplication()
    cfg = ayra_pet_mac.Config(ayra_pet_mac.CONFIG_PATH)
    return ayra_pet_mac.PetController.alloc().initWithConfig_(cfg)


@pytest.fixture
def chat(controller):
    controller.prompt_history.clear()
    controller.chat_field.setStringValue_("")
    controller._turn_source = "typed"
    controller.transcript.clear()
    editor = controller.windowWillReturnFieldEditor_toObject_(
        controller.chat_window, controller.chat_field)
    editor.setString_("")
    yield controller, editor
    controller.prompt_history.clear()
    controller.chat_field.setStringValue_("")
    controller._turn_source = "typed"
    controller.transcript.clear()


def test_field_editor_recalls_prompts_and_restores_draft(chat, monkeypatch):
    controller, editor = chat
    monkeypatch.setattr(controller, "_plain_arrow_key", lambda: True)
    controller.prompt_history.record("first")
    controller.prompt_history.record("second")
    controller.chat_field.setStringValue_("draft")

    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveUp:") is True
    assert controller.chat_field.stringValue() == "second"
    assert editor.string() == "second"
    assert editor.selectedRange().location == len("second")

    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveUp:") is True
    assert controller.chat_field.stringValue() == "first"
    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveDown:") is True
    assert controller.chat_field.stringValue() == "second"
    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveDown:") is True
    assert controller.chat_field.stringValue() == "draft"
    assert editor.string() == "draft"
    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveDown:") is False


def test_recall_puts_the_caret_after_emoji_too(chat, monkeypatch):
    controller, editor = chat
    monkeypatch.setattr(controller, "_plain_arrow_key", lambda: True)
    controller.prompt_history.record("hello 👋")

    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveUp:") is True

    assert editor.selectedRange().location == editor.string().length()


def test_multiline_editing_and_modified_arrows_keep_appkit_behaviour(chat, monkeypatch):
    controller, editor = chat
    controller.prompt_history.record("older")
    controller.chat_field.setStringValue_("line one\nline two")
    monkeypatch.setattr(controller, "_plain_arrow_key", lambda: True)

    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveUp:") is False
    assert controller.chat_field.stringValue() == "line one\nline two"

    monkeypatch.setattr(controller, "_plain_arrow_key", lambda: False)
    controller.chat_field.setStringValue_("one line")
    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveUp:") is False


def test_manual_edit_ends_recall_without_losing_the_edit(chat, monkeypatch):
    controller, editor = chat
    monkeypatch.setattr(controller, "_plain_arrow_key", lambda: True)
    controller.prompt_history.record("older")
    controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveUp:")

    controller.chat_field.setStringValue_("older, edited")
    controller.controlTextDidChange_(None)

    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveDown:") is False
    assert controller.chat_field.stringValue() == "older, edited"


def test_escape_and_unrelated_selectors_still_use_their_existing_paths(chat, monkeypatch):
    controller, editor = chat
    monkeypatch.setattr(controller, "handle_escape", lambda: True)

    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"cancelOperation:") is True
    assert controller.control_textView_doCommandBySelector_(
        controller.chat_field, editor, b"moveLeft:") is False


def test_real_up_key_event_reaches_the_field_editor(chat):
    import ayra_pet_mac
    from AppKit import (NSEvent, NSEventModifierFlagFunction,
                        NSEventModifierFlagNumericPad, NSEventTypeKeyDown)

    controller, editor = chat
    ayra_pet_mac.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    controller.prompt_history.record("from a real arrow key")
    controller.chat_field.setStringValue_("draft")
    controller.open_chat()
    controller.chat_field.selectText_(None)
    assert controller.chat_window.firstResponder() == editor
    assert editor.string() == "draft"
    assert controller.chat_field.delegate() == controller
    assert controller.respondsToSelector_(b"control:textView:doCommandBySelector:")
    event = NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
        NSEventTypeKeyDown, (0, 0),
        NSEventModifierFlagFunction | NSEventModifierFlagNumericPad, 0,
        controller.chat_window.windowNumber(), None,
        "\uF700", "\uF700", False, 126)
    try:
        editor.interpretKeyEvents_([event])

        assert controller.chat_field.stringValue() == "from a real arrow key"
        assert editor.string() == "from a real arrow key"
    finally:
        controller.close_chat(immediate=True)


def test_successful_typed_send_records_source_but_voice_does_not_enter_history(chat, monkeypatch):
    controller, _ = chat
    monkeypatch.setattr(controller, "_run_agent", lambda: None)

    controller.chat_field.setStringValue_("typed prompt")
    controller.sendChat_(None)
    controller._agent_thread.join(2)

    assert controller.transcript.events[-1]["source"] == "typed"
    assert controller.prompt_history.previous("") == "typed prompt"
    controller.prompt_history.reset()

    controller._turn_source = "voice"
    controller.chat_field.setStringValue_("spoken prompt")
    controller.sendChat_(None)
    controller._agent_thread.join(2)

    assert controller.transcript.events[-1]["source"] == "voice"
    assert controller.prompt_history.previous("") == "typed prompt"
