#!/usr/bin/env python3
"""Voice mode controller for Ayra Pet on macOS.

Coordinates `mac_speech` (microphone + speech output), `voice_session`
(state machine and utterance deduplication), `voice_commands` (instant
local "open <app>" matching on partial transcripts), and the pet controller.
"""
from __future__ import annotations

import re
import threading
import time
import uuid

import voice_commands
import voice_session
from voice_session import VoiceEvent, VoiceSession

FACE_BY_STATE = {"listening": "listening", "thinking": "thinking",
                 "speaking": "talking", "error": "error"}

PREVIEW_SECONDS = 3.0
ENDPOINT_SECONDS = 0.85
IDLE_SECONDS = 12.0
CATALOG_SECONDS = 60.0

NOTE_BODY = re.compile(
    r"^\s*(?:notiz|note|not|notiere|notier|"
    r"(?:erstell\w*|schreib\w*|create|write)\s+(?:(?:eine?|a)\s+)?(?:notiz|note)|"
    r"(?:open|öffne|oeffne)\s+notes\s+(?:and|und)\s+"
    r"(?:create|erstell\w*)\s+(?:(?:eine?|a)\s+)?(?:notiz|note))"
    r"\s*[:：-]\s*(\S.*)$", re.IGNORECASE)

_EMPTY_CATALOG = voice_commands.AppCatalog(())


def looks_like_note_request(text):
    return note_body(text) is not None


def note_body(text):
    match = NOTE_BODY.match(str(text or ""))
    return match.group(1).strip() if match else None


def _clip(text, limit=80):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + "…"


class VoiceController:
    """One local voice conversation: phase machine, turn delivery, app commands."""

    def __init__(self, host, *, settings=None, session=None, speech_in=None,
                 speech_out=None, desktop=None, spawn=None,
                 approve=None, clock=time.monotonic, log=print):
        self.host = host
        self._settings_fn = settings if settings is not None else host.voice_settings
        self.session = session if session is not None else VoiceSession(clock=clock)
        self.speech_in = speech_in
        self.speech_out = speech_out
        self.desktop = desktop
        self._spawn = spawn if spawn is not None else self._thread
        self._approve = approve if approve is not None else host.voice_approve
        self._clock = clock
        self._log = log
        self._utterance = ""
        self._generation = 0
        self._partial_text = ""
        self._partial_at = None
        self._speech_began = None
        self._idle_deadline = None
        self._commands = {}
        self._heard = {}
        self._opened = {}
        self._settled = set()
        self._action_lock = threading.RLock()
        self._catalog_cache = None
        self._catalog_building = False
        self._bundle_names = {}
        self._speak_gen = 0
        self._held_speech = None

    # ---------- status queries ----------
    def settings(self):
        return dict(self._settings_fn() or {})

    def enabled(self):
        return bool(self.settings().get("enabled"))

    def active(self):
        return self.session.state != voice_session.OFF

    @property
    def state(self):
        return self.session.state

    def face_state(self):
        """Return the face state owned by this session, or None when idle/off."""
        if not self.enabled():
            return None
        return FACE_BY_STATE.get(self.state)

    # ---------- session control ----------
    def toggle(self):
        if self.active():
            self.stop("stopped from the mic control")
        else:
            self.start()

    def start(self):
        if not self.enabled():
            self.host.voice_notice(
                "Voice mode is off - enable it with the Voice mode menu item.")
            return False
        if self.speech_in is None:
            self.host.voice_notice("Voice mode has no microphone adapter in this build.")
            return False
        self._speak_gen += 1
        self.stop_playback()
        self._prewarm_catalog()
        self._arm(listen_for=self._idle_seconds())
        return True

    def stop(self, reason="stopped"):
        with self._action_lock:
            self._utterance = ""
            self._generation += 1
        self._speak_gen += 1
        self._held_speech = None
        self._forget_utterance()
        self._idle_deadline = None
        self._settle_heard_rows()
        self.session.stop()
        try:
            if self.speech_in is not None:
                self.speech_in.stop()
        except Exception as exc:
            self._log(f"[ayra-pet] voice capture stop failed: {exc}")
        self.stop_playback()
        self.host.voice_partial("")
        self.host.voice_repaint()
        self._log(f"[ayra-pet] voice {reason}")

    def stop_playback(self):
        try:
            if self.speech_out is not None:
                self.speech_out.stop()
        except Exception as exc:
            self._log(f"[ayra-pet] voice playback stop failed: {exc}")

    def close(self):
        self.stop("closing")
        for adapter in (self.speech_in, self.speech_out):
            try:
                if adapter is not None:
                    adapter.close()
            except Exception:
                pass

    def _arm(self, listen_for=None):
        self._utterance = uuid.uuid4().hex
        self._forget_utterance()
        self._settle_heard_rows()
        if listen_for is not None:
            self._idle_deadline = self._clock() + listen_for
        self._opened.clear()
        self._commands.clear()
        self._settled.clear()
        self.session.start()
        self.host.voice_repaint()
        try:
            self.speech_in.start(self.on_partial, self.on_final, self.on_error)
        except Exception as exc:
            self._log(f"[ayra-pet] voice capture did not start: {exc}")

    def _forget_utterance(self):
        self._partial_text = ""
        self._partial_at = None
        self._speech_began = None

    def _settle_heard_rows(self):
        rows, self._heard = self._heard, {}
        for row in rows.values():
            self.host.voice_heard_final(row, row.get("text", ""))

    # ---------- polling clock ----------
    def poll(self):
        if self.speech_in is None:
            return
        if self.session.state != voice_session.LISTENING:
            return
        now = self._clock()
        if self._partial_text:
            if self._partial_at is not None and now - self._partial_at >= self._endpoint_seconds():
                self._end_utterance()
            return
        if self._idle_deadline is not None and now >= self._idle_deadline:
            self.stop("heard nothing - microphone off")

    def _end_utterance(self):
        text = self._partial_text
        began = self._speech_began
        self._forget_utterance()
        try:
            self.speech_in.stop()
        except Exception as exc:
            self._log(f"[ayra-pet] voice capture stop failed: {exc}")
        spoken_ms = 0 if began is None else int((self._clock() - began) * 1000)
        self._log(f"[ayra-pet] voice heard {_clip(text)!r} ({spoken_ms} ms, ended by silence)")
        self.on_final(text)

    # ---------- speech callbacks ----------
    def on_partial(self, text):
        utterance = self._utterance
        text = str(text or "")
        self.session.accept(VoiceEvent("partial", utterance, text))
        if (not utterance or not text.strip()
                or self.session.state != voice_session.LISTENING):
            return
        if text != self._partial_text:
            now = self._clock()
            if self._speech_began is None:
                self._speech_began = now
            self._partial_text = text
            self._partial_at = now
            self.host.voice_partial(text)
        if self._commands_on() and utterance not in self._commands:
            command = voice_commands.match_open(text, self._catalog())
            if command is not None:
                self._run_command(command, utterance, text)

    def on_final(self, text):
        utterance = self._utterance
        text = str(text or "")
        self._forget_utterance()
        accepted = self.session.accept(VoiceEvent("final", utterance, text))
        if accepted is None:
            if (not text.strip() and utterance
                    and self.session.state == voice_session.LISTENING):
                self._arm()
            return
        self.session.begin_thinking()
        self.host.voice_repaint()
        command = self._commands.get(utterance)
        if command is None and self._commands_on():
            found = voice_commands.match_open(accepted, self._catalog(), final=True)
            if found is not None:
                self._run_command(found, utterance, accepted)
                command = self._commands.get(utterance)
        if command is not None:
            self._finish_command(accepted, command, utterance)
            return
        self._route_chat(accepted, utterance)

    def on_error(self, error):
        self._forget_utterance()
        self._settle_heard_rows()
        self.session.fail()
        self.host.voice_notice(f"Voice error: {error}")
        self.host.voice_repaint()
        self._log(f"[ayra-pet] voice error: {error}")

    # ---------- local command execution ----------
    def _run_command(self, command, utterance, spoken):
        with self._action_lock:
            if utterance in self._commands or utterance in self._settled:
                return
            self._commands[utterance] = command
            generation = self._generation
        self._heard[utterance] = self.host.voice_heard(spoken, done=False)
        call_id = f"voice:{utterance}:open"
        self.host.voice_action_open(call_id, "voice.open_app", {"app": command.app.display})
        into = ("" if self._speech_began is None
                else f" {int((self._clock() - self._speech_began) * 1000)} ms into speech")
        self._log(f"[ayra-pet] voice command: open {command.app.display} "
                  f"(heard {command.heard!r}){into}")
        self._spawn(lambda: self._open_worker(command, utterance, call_id, generation),
                    "ayra-voice-open")

    def _open_worker(self, command, utterance, call_id, generation):
        with self._action_lock:
            stopped = generation != self._generation
            if not stopped:
                if utterance in self._opened:
                    return
                receipt = {"name": command.app.display,
                           "bundle": command.app.bundle_id, "status": "running"}
                self._opened[utterance] = receipt
        if stopped:
            self._to_main(lambda: self.host.voice_action_update(
                call_id, status="error", error="Stopped before the app was opened.",
                done=True))
            return
        started = self._clock()
        result = self._run("open_app", command.app.bundle_id)
        receipt["status"] = result.status
        self._log(f"[ayra-pet] voice open {command.app.display}: {result.status} "
                  f"after {int((self._clock() - started) * 1000)} ms")
        self._to_main(lambda: self._action_receipt(call_id, result))

    def _finish_command(self, text, command, utterance):
        row = self._heard.pop(utterance, None)
        if row is not None:
            self.host.voice_heard_final(row, text)
        else:
            self.host.voice_heard(text)
        rest = voice_commands.remainder(text, command)
        if rest:
            with self._action_lock:
                self._settled.add(utterance)
            self._log(f"[ayra-pet] voice: the rest goes to Ayra: {_clip(rest)!r}")
            self._deliver(rest, utterance)
            return
        self.host.voice_partial("")
        self._finish_local(utterance)

    # ---------- chat turn handoff ----------
    def _current(self, utterance):
        return bool(utterance and utterance == self._utterance
                    and self.session.state not in (voice_session.OFF, voice_session.ERROR))

    def _deliver(self, text, utterance):
        def deliver():
            if not self._current(utterance):
                return
            if not self.host.voice_deliver(text):
                self.session.begin_listening()
                self._rearm()
            self.host.voice_repaint()
        self._to_main(deliver)

    def _route_chat(self, text, utterance):
        with self._action_lock:
            if not self._current(utterance) or utterance in self._settled:
                return
            if utterance in self._opened:
                self._finish_local(utterance)
                return
            self._settled.add(utterance)
        self._deliver(text, utterance)

    def _run(self, operation, argument):
        try:
            if operation == "open_app":
                return self.desktop.open_app(argument)
            return self.desktop.create_note(argument)
        except Exception as exc:
            return _Failed(f"{operation} failed: {exc}")

    def _action_receipt(self, call_id, result):
        ok = result.status == "succeeded"
        self.host.voice_action_update(
            call_id, status="ok" if ok else "error",
            result=result.evidence if ok else "",
            error="" if ok else result.evidence, done=True)

    def _finish_local(self, utterance):
        with self._action_lock:
            self._settled.add(utterance)
        self._to_main(lambda: self._rearm() if self._current(utterance) else None)

    # ---------- speaking replies ----------
    def turn_finished(self, reply_text=""):
        if not self.enabled() or self.session.state != voice_session.THINKING:
            return
        text = str(reply_text or "").strip()
        if self.host.voice_reply_pending_approval():
            self._held_speech = text
            return
        self._speak_or_rearm(text)

    def approval_resolved(self):
        if self._held_speech is None:
            return
        text, self._held_speech = self._held_speech, None
        if not self.enabled() or self.session.state != voice_session.THINKING:
            return
        self._speak_or_rearm(text)

    def _speak_or_rearm(self, text):
        if text and self.settings().get("speak_replies", True) and self.speech_out is not None:
            self.session.begin_speaking()
            self.host.voice_repaint()
            self._speak_gen += 1
            generation = self._speak_gen
            try:
                self.speech_out.speak(text, on_done=lambda: self._speech_done(generation))
                return
            except Exception as exc:
                self._log(f"[ayra-pet] voice playback failed: {exc}")
        self._rearm()

    def _speech_done(self, generation):
        if generation != self._speak_gen:
            return
        if not self.enabled():
            return
        self.session.begin_listening()
        self._rearm()

    def _rearm(self):
        self._speak_gen += 1
        if not self.enabled() or self.speech_in is None:
            return
        if self.session.state in (voice_session.OFF, voice_session.ERROR):
            return
        self._arm(listen_for=self._idle_seconds())

    # ---------- app catalog for voice open_app ----------
    def prewarm(self):
        if self.session.state == voice_session.OFF:
            warm = getattr(self.speech_in, "prewarm", None)
            if callable(warm):
                try:
                    warm()
                except Exception as exc:
                    self._log(f"[ayra-pet] voice warm-up failed: {exc}")
        self._prewarm_catalog()

    def _prewarm_catalog(self):
        if self.desktop is None or self._catalog_building:
            return
        cache = self._catalog_cache
        if cache is not None and self._clock() - cache[0] < CATALOG_SECONDS:
            return
        self._catalog_building = True
        self._spawn(self._build_catalog_worker, "ayra-voice-catalog")

    def _catalog(self):
        cache = self._catalog_cache
        if cache is not None:
            if self._clock() - cache[0] >= CATALOG_SECONDS:
                self._prewarm_catalog()
            return cache[1]
        if self._catalog_building or self.desktop is None:
            return _EMPTY_CATALOG
        return self._build_catalog()

    def _build_catalog_worker(self):
        try:
            self._build_catalog()
        finally:
            self._catalog_building = False

    def _build_catalog(self):
        try:
            reader = getattr(self.desktop, "app_inventory", None)
            if callable(reader):
                inventory = reader()
            else:
                inventory = {name: (bundle, "")
                             for name, bundle in (self.desktop.installed_apps() or {}).items()}
        except Exception as exc:
            self._log(f"[ayra-pet] installed-app scan failed: {exc}")
            inventory = {}
        started = self._clock()
        catalog = voice_commands.AppCatalog.from_inventory(inventory,
                                                           read_names=self._names_for)
        self._catalog_cache = (self._clock(), catalog)
        self._log(f"[ayra-pet] voice: {len(catalog)} apps ready for spoken commands "
                  f"({int((self._clock() - started) * 1000)} ms)")
        set_vocabulary = getattr(self.speech_in, "set_vocabulary", None)
        if callable(set_vocabulary):
            try:
                set_vocabulary(catalog.contextual_strings())
            except Exception as exc:
                self._log(f"[ayra-pet] voice vocabulary failed: {exc}")
        return catalog

    def _names_for(self, path):
        names = self._bundle_names.get(path)
        if names is None:
            names = self._bundle_names[path] = voice_commands.bundle_names(path)
        return names

    def _commands_on(self):
        return bool(self.settings().get("open_apps", True)) and self.desktop is not None

    def _endpoint_seconds(self):
        return _seconds(self.settings().get("endpoint_ms"), 1000.0, ENDPOINT_SECONDS, 0.3)

    def _idle_seconds(self):
        return _seconds(self.settings().get("idle_seconds"), 1.0, IDLE_SECONDS, 3.0)

    def _to_main(self, fn):
        if threading.current_thread() is threading.main_thread():
            fn()
            return
        self.host.voice_queue_call(fn)

    @staticmethod
    def _thread(fn, name):
        thread = threading.Thread(target=fn, name=name, daemon=True)
        thread.start()
        return thread


def _seconds(value, per_unit, default, floor):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(floor, float(value) / per_unit)


class _Failed:
    status = "failed"

    def __init__(self, evidence):
        self.evidence = str(evidence)
