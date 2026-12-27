"""Measure real Cocoa text with no desktop window, timer, pet or agent."""
import time
from types import SimpleNamespace
import pytest
from AppKit import NSApplication, NSMakeRect, NSView

import ayra_pet_mac as app
import chat_bubble
import cloud_controls
import transcript as tx
import transcript_view


@pytest.fixture
def reader():
    NSApplication.sharedApplication()
    frame = NSMakeRect(0, 0, 508, 257)
    cfg = {"width_pt": 508, "height_pt": 257}
    host = SimpleNamespace(
        chat_window=SimpleNamespace(frame=lambda: frame),
        chat_geometry=lambda: (cfg["width_pt"], 52, 10),
        geometry=lambda: (None, (0, 0, 1366, 800)),
        chat_view=chat_bubble.ChatBubbleView.alloc().initWithFrame_(frame),
        chat_doc=transcript_view.TranscriptView.alloc().initWithFrame_(frame),
        chat_visible_events=[], chat_field_height=24, cloud_toolbar_height=22,
        chat_side="above", pending_attachments=[], thought_strip_height=0.0,
        _answer_pending=False, _size_by_hand=False, _turn_typed=True,
        _exchange_focus=True, _cloud_resizing=False, chat_open=True,
        _chat_tween=None, _growth=None, _voice_session_open=lambda: False,
        _reduce_motion=lambda: False, _shows_process=lambda: False,
        _layout_chat_field=lambda: None, _chat_target_height=lambda: 257,
        _set_chat_height=lambda h: setattr(frame.size, "height", h),
        _turn_running=lambda: True, _approval_gates={}, _pi_progress_opened=False,
        transcript=tx.Transcript(), state="idle")
    def put(w, h):
        frame.size.width, frame.size.height = w, h
    host._set_chat_size = put
    host.chat_view.controller = host
    host.chat_doc.controller = host
    for name in ("_reading_size", "_waiting_for_answer", "resize_chat", "_tick_chat_growth"):
        setattr(host, name, getattr(app.PetController, name).__get__(host))
    return host


def answer(host, body):
    host.chat_visible_events = [dict(kind="user", text="What can I remove?", done=True),
                                dict(kind="reply", text=body, done=True)]
    host.resize_chat()


def settle(host):
    now = time.time()
    for i in range(90):
        host._tick_chat_growth(now + i / 60)
    assert host._growth is None
    return host.chat_window.frame().size


def test_typed_reply_animates_beyond_pin_then_shrinks(reader):
    answer(reader, "\n".join(f"- **Item {n}** — remove this shortcut." for n in range(13)))
    assert reader.chat_window.frame().size.height == 257
    reader._tick_chat_growth(time.time() + .03)
    middle = reader.chat_window.frame().size.height
    height = settle(reader).height
    assert 257 < middle < height
    assert height >= reader.chat_doc.content_height_for(reader.chat_visible_events, 507) + 80
    answer(reader, "Yes.")
    assert reader.chat_window.frame().size.height == height
    reader._tick_chat_growth(time.time() + .03)
    middle = reader.chat_window.frame().size.height
    assert settle(reader).height < middle < height


def test_limited_space_uses_extra_width_then_returns_to_preferred_width(reader):
    answer(reader, "Keep this file. " * 220)
    size = settle(reader)
    assert 508 < size.width <= 1326 and size.height <= 760
    answer(reader, "Done.")
    assert settle(reader).width == 508


def test_reduce_motion_is_instant_and_manual_size_is_respected(reader):
    reader._reduce_motion = lambda: True
    answer(reader, "Take a look.\n" * 24)
    assert reader._growth is None and reader.chat_window.frame().size.height > 257
    reader._size_by_hand = True
    assert reader._reading_size() is None


def test_waiting_dots_are_not_chat_text_or_approval_prompts(reader):
    reader._answer_pending = True
    assert reader._waiting_for_answer()
    assert not reader.transcript.events
    reader._approval_gates["call"] = True
    assert not reader._waiting_for_answer()
    parent = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, 320, 180))
    dots = transcript_view.WaitingDots(parent)
    dots.place(10, 50, True, False)
    assert not dots.view.isHidden() and dots.layers[0].animationForKey_("pulse")
    dots.place(10, 50, True, True)
    assert dots.layers[0].animationForKey_("pulse") is None
    dots.place(10, 50, False, False)
    assert dots.view.isHidden()
