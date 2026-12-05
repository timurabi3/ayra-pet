"""Regression coverage for stable, discoverable chat-bubble resizing."""
import chat_bubble
import cloud_controls


def test_resize_intent_is_captured_before_appkit_moves_the_clip():
    assert chat_bubble.resize_follows_tail(800.0, 800.0, True)
    assert not chat_bubble.resize_follows_tail(40.0, 800.0, True)
    assert not chat_bubble.resize_follows_tail(800.0, 800.0, False)


def test_explicit_scroll_intent_beats_appkit_clip_movement():
    assert chat_bubble.resize_follows_tail(
        66.0, 617.0, True, manually_scrolled=False)
    assert not chat_bubble.resize_follows_tail(
        66.0, 617.0, True, manually_scrolled=True)


def test_resize_follows_the_new_tail_after_text_rewraps():
    assert chat_bubble.resize_scroll_offset(800.0, True, 1400.0, 250.0) == 1150.0
    assert chat_bubble.resize_scroll_offset(800.0, True, 500.0, 250.0) == 250.0


def test_resize_preserves_an_earlier_reading_position():
    assert chat_bubble.resize_scroll_offset(40.0, False, 1400.0, 250.0) == 40.0
    assert chat_bubble.resize_scroll_offset(900.0, False, 500.0, 250.0) == 250.0


def test_side_edges_have_forgiving_resize_targets():
    body = (0.0, 0.0, 400.0, 300.0)
    assert cloud_controls.EDGE_PT >= 10.0
    assert cloud_controls.handle_at((8.0, 150.0), body, "above") == "left"
    assert cloud_controls.handle_at((392.0, 150.0), body, "above") == "right"
    assert cloud_controls.handle_at((200.0, 298.0), body, "above") is None
