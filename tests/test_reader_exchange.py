"""Send through the real controller without showing a window or calling a provider."""
from pathlib import Path
import shutil
import threading
import time

from AppKit import NSApplication
import ayra_pet_mac as app
from pet_reminders import Reminders


def test_dock_exchange_and_local_reminder(tmp_path, monkeypatch):
    NSApplication.sharedApplication()
    config = tmp_path / "settings.json"
    shutil.copyfile(app.CONFIG_PATH, config)
    cfg = app.Config(str(config))
    cfg.data["chat"].update(width_pt=508, height_pt=257, show_process=False)
    cfg.data.setdefault("voice", {})["enabled"] = False
    monkeypatch.setattr(app.voice_controller.VoiceController, "prewarm", lambda self: None)
    monkeypatch.setattr(app.task_runner.TaskRunner, "start", lambda self: self)
    pet = app.PetController.alloc().initWithConfig_(cfg)
    pet._reminders = Reminders(tmp_path / "alarms.sqlite3")
    pet.chat_open = True
    pet.transcript.clear()
    pet.chat_hovering = False
    pet._set_chat_size(508, 257)
    monkeypatch.setattr(pet, "_reduce_motion", lambda: False)
    gate = threading.Event()
    calls = []

    def provider():
        calls.append(True)
        pet.transcript.append_delta("thinking", "internal words")
        pet.transcript.finish()
        gate.wait(3)
        body = "**Old shortcuts**\n" + "\n".join(
            f"- **App {n}** — the shortcut can go." for n in range(13))
        pet.transcript.append_delta("reply", body)
        pet.transcript.finish()

    monkeypatch.setattr(pet, "_run_local", provider)

    def finish():
        pet._agent_thread.join(4)
        assert not pet._agent_thread.is_alive()
        pet.refresh_transcript()
        now = time.time()
        for i in range(60):
            pet._tick_chat_growth(now + i / 60)
        assert pet._waiting_dots.view.isHidden()
        assert not pet._growth
        return pet.chat_window.frame().size.height

    try:
        pet.chat_field.setStringValue_("Which shortcuts can go?")
        pet.sendChat_(None)
        pet.refresh_transcript()
        assert not pet._waiting_dots.view.isHidden()
        assert "internal words" not in pet.chat_doc.string()
        gate.set()
        tall = finish()
        assert tall > 300
        assert "App 12" in pet.chat_doc.string()
        assert "**" not in pet.chat_doc.string()
        assert pet.chat_doc.frame().size.height <= pet.chat_scroll.contentView().bounds().size.height + 1
        pet.chat_field.setStringValue_("Remind me in an hour to clean the windows")
        pet.sendChat_(None)
        assert finish() < tall
        assert calls == [True]
        assert "clean the windows" in pet.chat_doc.string()
        assert "App 12" not in pet.chat_doc.string()
        assert cfg.data["chat"]["height_pt"] == 257
        assert len(pet._reminders.due(time.time() + 3601)) == 1
    finally:
        gate.set()
        pet.close_chat(immediate=True)
        pet.pet_window.orderOut_(None)
        pet.bubble_window.orderOut_(None)
