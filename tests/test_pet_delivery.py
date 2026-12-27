"""The local shortcut never reaches a model, tool, real sound or notification."""
from types import SimpleNamespace
import pytest
import ayra_pet_mac as app
import mac_reminders
from pet_reminders import Reminders
from transcript import Transcript


@pytest.mark.parametrize("source", ["typed", "voice"])
def test_direct_turn_and_delivery_even_during_another_turn(source, tmp_path, monkeypatch):
    chimes, alerts, opens = [], [], []
    clock = [1000.0]
    import pet_reminders
    monkeypatch.setattr(pet_reminders, "time", SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(mac_reminders, "chime", lambda: chimes.append(clock[0]))
    monkeypatch.setattr(app, "notify_user", lambda title, text: alerts.append(text))
    request = "remind me in an hour to clean the windows"
    busy = [False]
    host = SimpleNamespace(
        _turn_route="legacy", _turn_typed=source == "typed", _reminder_request=request,
        _reminders=Reminders(tmp_path / "test.sqlite3"), _reminder_notes=[],
        transcript=Transcript(), chat_state=app.chat_bubble.ChatState(), chat_open=False,
        _run_local=lambda: pytest.fail("unexpected model call"),
        finish_chat_turn=lambda: None, _voice_turn_finished=lambda: None,
        _agent_busy=lambda: busy[0], mark_transcript_dirty=lambda: None,
        open_chat=lambda focus: opens.append(focus))
    host.transcript.add_user(request)
    app.PetController._run_agent(host)
    assert "clean the windows" in host.transcript.events[-1]["text"]
    assert host.transcript.events[-1]["done"]
    app.PetController._deliver_reminders(host, 4599)
    assert not chimes
    clock[0] = 4600
    busy[0] = True
    app.PetController._deliver_reminders(host, 4600)
    assert chimes == [4600] and alerts == ["clean the windows"]
    assert not host.transcript.events[-1].get("note")
    busy[0] = False
    app.PetController._deliver_reminders(host, 4601)
    app.PetController._deliver_reminders(host, 4602)
    assert host.transcript.events[-1]["note"] and opens == [False]
    assert len(chimes) == len(alerts) == 1


def test_native_request_is_one_shot_with_sound(tmp_path, monkeypatch):
    un = pytest.importorskip("UserNotifications")
    recorded = []
    center = SimpleNamespace(
        requestAuthorizationWithOptions_completionHandler_=lambda opts, cb: cb(True, None),
        addNotificationRequest_withCompletionHandler_=lambda req, cb: (recorded.append(req), cb(None)))
    store = Reminders(tmp_path / "test.sqlite3", mac_reminders.NativeAlerts(un, center))
    monkeypatch.setattr(mac_reminders, "time", SimpleNamespace(time=lambda: 1000))
    store.handle("remind me in 1 hour to clean the windows", now=1000)
    req, = recorded
    assert req.content().body() == "clean the windows"
    assert req.content().sound()
    assert not req.trigger().repeats() and req.trigger().timeInterval() == 3600
    assert store.due(4600)[0].native


def test_cancel_before_authorization_removes_late_alert(tmp_path, monkeypatch):
    un = pytest.importorskip("UserNotifications")
    waiting, removed = [], []
    center = SimpleNamespace(
        requestAuthorizationWithOptions_completionHandler_=lambda opts, cb: waiting.append(cb),
        addNotificationRequest_withCompletionHandler_=lambda req, cb: cb(None),
        removePendingNotificationRequestsWithIdentifiers_=lambda ids: removed.extend(ids))
    store = Reminders(tmp_path / "test.sqlite3", mac_reminders.NativeAlerts(un, center))
    monkeypatch.setattr(mac_reminders, "time", SimpleNamespace(time=lambda: 1000))
    store.handle("remind me in an hour to eat", now=1000)
    store.handle("cancel reminder #1", now=1001)
    waiting[0](True, None)
    assert removed == [mac_reminders.notification_id(1)] * 2
    assert not store.due(4600)


def test_fallback_uses_a_system_chime(monkeypatch):
    calls = []
    def sound_named(name):
        return SimpleNamespace(play=lambda: calls.append(name) or True)
    monkeypatch.setattr(mac_reminders, "NSSound", SimpleNamespace(soundNamed_=sound_named))
    mac_reminders.chime()
    assert calls == ["Glass"]
