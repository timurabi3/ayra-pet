"""Offscreen AppKit forms. No activation, user settings or real credentials."""
from copy import deepcopy
from types import SimpleNamespace

import AppKit
import pytest

import model_ui
import providers
import settings_ui


@pytest.fixture(params=[settings_ui.SettingsWindow, model_ui.ModelWindow])
def form(request, monkeypatch):
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
    monkeypatch.setattr(providers, "key_for_editing", lambda provider: "")
    config = SimpleNamespace(data=deepcopy(request.param.DEFAULTS))
    editor = request.param.alloc().initWithConfig_onChange_(config, lambda: None)
    window = editor.window
    scroll = window.contentView()
    scroll.layoutSubtreeIfNeeded()
    yield editor, window, scroll
    assert not window.isVisible()
    window.close()


def test_form_starts_with_first_field(form):
    editor, _, scroll = form
    assert AppKit.NSContainsRect(scroll.documentVisibleRect(), editor.fields[0]["ctl"].frame())


def test_reopening_after_scrolling_starts_at_first_section(form, monkeypatch):
    editor, window, scroll = form
    scroll.documentView().scrollRectToVisible_(((0, 0), (1, 1)))
    quiet = SimpleNamespace(activateIgnoringOtherApps_=lambda flag: None)
    monkeypatch.setattr(settings_ui, "NSApplication", SimpleNamespace(sharedApplication=lambda: quiet))
    editor.window = SimpleNamespace(contentView=window.contentView, makeKeyAndOrderFront_=lambda sender: None)
    editor.show()
    assert AppKit.NSContainsRect(scroll.documentVisibleRect(), editor.fields[0]["ctl"].frame())


def test_actions_at_small_sizes_and_legacy_scroller(form):
    editor, window, scroll = form
    scroll.setScrollerStyle_(AppKit.NSScrollerStyleLegacy)
    minimum = window.contentMinSize()
    assert settings_ui.WIDTH <= minimum.width <= 640
    assert 100 <= minimum.height <= 400
    window.setContentSize_(minimum)
    scroll.layoutSubtreeIfNeeded()
    canvas = scroll.documentView()
    canvas.scrollRectToVisible_(((0, 0), (1, 1)))
    actions = [item for item in canvas.subviews() if isinstance(item, AppKit.NSButton)
               and item.title() and not isinstance(item, AppKit.NSPopUpButton)]
    assert "Save" in [item.title() for item in actions]
    status = editor.status_label if hasattr(editor, "status_label") else editor.test_status
    for control in actions + [status]:
        assert AppKit.NSContainsRect(scroll.documentVisibleRect(), control.frame())
    for button in actions:
        assert button.intrinsicContentSize().width <= button.frame().size.width

    # Programmatic resizing can bypass the minimum. The right edge must still scroll in.
    window.setContentSize_((402, 240))
    scroll.layoutSubtreeIfNeeded()
    assert scroll.hasHorizontalScroller()
    for button in actions:
        canvas.scrollRectToVisible_(button.frame())
        assert AppKit.NSContainsRect(scroll.documentVisibleRect(), button.frame())
