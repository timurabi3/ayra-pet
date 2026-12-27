"""Use a fake clock and a private store. No real notification or network."""
from datetime import datetime
import pytest


@pytest.mark.parametrize("request_text,seconds,body", [
    ("remind me in an hour to clean the windows", 3600, "clean the windows"),
    ("Please remind me in 5 minutes to call Ali.", 300, "call Ali."),
    ("Remind me in an hour and a half to call", 5400, "call"),
    ("Erinnere mich in 1 Stunde und 30 Minuten ans Kochen", 5400, "ans Kochen"),
    ("Remind me in 1h to bring water", 3600, "bring water"),
    ("Remind me in 20s to call", 20, "call"),
    ("Remind me to drink water in 15 min", 900, "drink water"),
    ("Erinnere mich in einer Stunde daran, die Fenster zu putzen", 3600, "die Fenster zu putzen"),
    ("Erinner mich bitte in 30 Minuten ans Lüften", 1800, "ans Lüften"),
    ("Erinnere mich in einer halben Stunde an den Ofen", 1800, "an den Ofen"),
    ("Remind me in 20 seconds to run `echo hi`", 20, "run `echo hi`"),
    ("Remind me at 4:30 pm to eat", 16200, "eat"),
    ("Erinnere mich morgen um 9 Uhr an das Meeting", 75600, "an das Meeting"),
])
def test_direct_reminders(request_text, seconds, body):
    import pet_reminders as reminders
    now = datetime(2026, 12, 21, 12).timestamp()
    request = reminders.parse(request_text, now)
    assert request.due == now + seconds and request.body == body


@pytest.mark.parametrize("text", [
    "What did you remind me about?", "Write an example: remind me in 1 hour to eat",
    "Don't remind me in an hour to clean the windows", "remind me how Python works",
    "Erinnere dich an die letzten zwei Stunden.", "Reminder: turn on your screen",
])
def test_no_accidental_alarms(text):
    import pet_reminders
    assert pet_reminders.parse(text, 1000) is None


@pytest.mark.parametrize("text", ["Remind me in 0 minutes to go", "Remind me in an hour",
                                  "Erinnere mich um 25:60 Uhr ans Essen"])
def test_clarify_invalid_requests(text):
    import pet_reminders
    with pytest.raises(ValueError):
        pet_reminders.parse(text, 1000)


def test_one_hour_restart_overdue_and_no_double_delivery(tmp_path):
    import pet_reminders as reminders
    store = tmp_path / "reminders.sqlite3"
    first = reminders.Reminders(store)
    assert first.handle("remind me in an hour to clean the windows", now=1000)
    second = reminders.Reminders(store)
    assert second.due(4599.99) == []
    fired = second.due(4600)
    assert [r.body for r in fired] == ["clean the windows"]
    assert not first.due(4601)
    first.handle("erinnere mich in 1 Minute an die Post", now=5000)
    assert reminders.Reminders(store).due(6000)[0].body == "an die Post"
    assert not reminders.Reminders(store).due(6010)


def test_multiple_reminders_and_cancel(tmp_path):
    import pet_reminders as reminders
    store = reminders.Reminders(tmp_path / "reminders.sqlite3")
    store.handle("remind me in an hour to eat", now=100)
    store.handle("remind me in an hour to sleep", now=100)
    assert "eat" in store.handle("list reminders", now=200)
    store.handle("cancel reminder #1", now=201)
    assert [r.body for r in store.due(3700)] == ["sleep"]


def test_failed_persistence_never_promises_a_reminder(tmp_path):
    import pet_reminders as reminders
    blocked = tmp_path / "file"
    blocked.write_text("test")
    store = reminders.Reminders(blocked / "reminders.sqlite3")
    assert "couldn’t" in store.handle("remind me in an hour to eat", now=100)
