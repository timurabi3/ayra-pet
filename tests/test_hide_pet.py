"""Tests for Hide pet / Show pet menu item, menu-bar status item, and reopen."""
import shutil
import time

import pytest
from AppKit import NSApplication, NSMenu

import ayra_pet_mac


class FakeStatusButton:
    def __init__(self):
        self.image = None
        self.title = ""
        self.tooltip = ""

    def setImage_(self, image):
        self.image = image

    def setTitle_(self, title):
        self.title = title

    def setToolTip_(self, tip):
        self.tooltip = tip


class FakeStatusItem:
    def __init__(self):
        self._button = FakeStatusButton()
        self.menu = None

    def button(self):
        return self._button

    def setMenu_(self, menu):
        self.menu = menu


class FakeStatusBar:
    def __init__(self):
        self.items = []
        self.removed = []

    def statusItemWithLength_(self, length):
        item = FakeStatusItem()
        self.items.append((length, item))
        return item

    def removeStatusItem_(self, item):
        self.removed.append(item)


class FakeVoice:
    def __init__(self, active=True):
        self._active = active
        self.stopped = []

    def active(self):
        return self._active

    def stop(self, reason):
        self.stopped.append(reason)
        self._active = False


@pytest.fixture(scope="module")
def controller(tmp_path_factory):
    NSApplication.sharedApplication()
    tmp_cfg = tmp_path_factory.mktemp("cfg") / "pet-behaviour.json"
    shutil.copy(ayra_pet_mac.CONFIG_PATH, tmp_cfg)
    cfg = ayra_pet_mac.Config(str(tmp_cfg))
    return ayra_pet_mac.PetController.alloc().initWithConfig_(cfg)


@pytest.fixture(autouse=True)
def reset_visibility(controller):
    bar = FakeStatusBar()
    controller._status_bar_override = bar
    controller._status_item = None
    controller.pet_hidden = False
    controller.snoozed_until = 0.0
    controller._bubble_confirm_until = 0.0
    yield bar
    controller.pet_hidden = False
    controller.snoozed_until = 0.0
    controller._status_item = None
    controller._status_bar_override = None


def _menu_titles(menu):
    return [
        str(menu.itemAtIndex_(i).title())
        for i in range(menu.numberOfItems())
        if not menu.itemAtIndex_(i).isSeparatorItem()
    ]


def test_show_menu_places_hide_pet_right_after_snooze(controller, monkeypatch):
    captured = []
    real_menu_cls = ayra_pet_mac.NSMenu

    class FakeMenuCls:
        @staticmethod
        def alloc():
            return real_menu_cls.alloc()

        @staticmethod
        def popUpContextMenu_withEvent_forView_(menu, event, view):
            captured.append(menu)

    monkeypatch.setattr(ayra_pet_mac, "NSMenu", FakeMenuCls)
    controller.show_menu(None, controller.pet_view)
    assert len(captured) == 1
    titles = _menu_titles(captured[0])
    snooze_idx = titles.index(f"Snooze {ayra_pet_mac.SNOOZE_SECONDS // 60} min")
    assert titles[snooze_idx + 1] == "Hide pet"
    hide_idx = next(
        i for i in range(captured[0].numberOfItems())
        if str(captured[0].itemAtIndex_(i).title()) == "Hide pet"
    )
    assert str(captured[0].itemAtIndex_(hide_idx).action()) == "hidePet:"


def test_augment_text_context_menu_includes_hide_pet(controller):
    base = NSMenu.alloc().init()
    base.addItemWithTitle_action_keyEquivalent_("Paste", b"paste:", "v")
    menu = controller.augment_text_context_menu(base)
    assert "Hide pet" in _menu_titles(menu)


def test_hide_pet_hides_windows_stops_voice_and_adds_status_item(
    controller, reset_visibility, monkeypatch
):
    bar = reset_visibility
    voice = FakeVoice(active=True)
    monkeypatch.setattr(controller, "voice", voice)
    controller.chat_open = True
    controller.chat_window.orderFrontRegardless()
    controller.pet_window.orderFrontRegardless()
    controller.bubble_window.orderFrontRegardless()

    controller.hidePet_(None)

    assert controller.pet_hidden is True
    assert voice.stopped == ["hidden"]
    assert controller.chat_open is False
    assert not controller.chat_window.isVisible()
    assert not controller.pet_window.isVisible()
    assert not controller.bubble_window.isVisible()
    assert len(bar.items) == 1
    status_item = bar.items[0][1]
    assert controller._status_item is status_item
    assert "Show pet" in _menu_titles(status_item.menu)
    assert controller.bubble_visible() is False
    assert controller._needs_fast_tick() is False

    controller.open_chat()
    assert controller.chat_open is False


def test_show_pet_restores_windows_and_removes_status_item(controller, reset_visibility):
    bar = reset_visibility
    controller.hidePet_(None)
    status_item = controller._status_item
    assert status_item is not None

    controller.showPet_(None)

    assert controller.pet_hidden is False
    assert controller.snoozed_until == 0.0
    assert controller.pet_window.isVisible()
    assert bar.removed == [status_item]
    assert controller._status_item is None


def test_snooze_expiry_stays_hidden_when_pet_hidden(controller, reset_visibility):
    controller.snoozeNow_(None)
    assert controller.snoozed_until > 0
    assert controller._status_item is not None

    controller.hidePet_(None)
    controller.snoozed_until = time.time() - 1.0
    controller.tick_(None)

    assert controller.snoozed_until == 0.0
    assert controller.pet_hidden is True
    assert not controller.pet_window.isVisible()
    assert controller._status_item is not None


def test_reopen_delegate_shows_hidden_pet(controller, reset_visibility):
    bar = reset_visibility
    controller.hidePet_(None)
    status_item = controller._status_item

    assert controller.applicationShouldHandleReopen_hasVisibleWindows_(None, False) is True
    assert controller.pet_hidden is False
    assert controller.pet_window.isVisible()
    assert bar.removed == [status_item]
