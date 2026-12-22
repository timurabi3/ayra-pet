"""The Mac Pet's microphone and its speech playback, and the audio they own.

The Pet owns one voice session at a time. This module is the only place that
talks to Apple's Speech and AVFoundation frameworks, and it is deliberately
narrow: it captures spoken audio, declares locale support, delivers partial and
final transcripts, speaks settled reply text, and gives every resource back when
it is finished with it. Conversation state, permissions policy, the transcript
and what may be said are the caller's business.

What this module does NOT do, by design:

* Never changes system-wide input mute settings. The microphone is opened per capture.
* Delivers PyObjC delegate callbacks directly on the main runloop.
* Reports unavailable locale or missing permission cleanly via `on_error`.
"""
from __future__ import annotations

import threading
import time
from typing import Protocol, runtime_checkable

DEFAULT_LOCALE = "en-US"

SUPPORTED_LOCALES = (
    "auto", "en-US", "de-DE", "tr-TR", "pl-PL", "fr-FR", "es-ES", "it-IT",
    "pt-BR", "nl-NL", "ru-RU", "uk-UA", "ar-SA", "zh-CN", "ja-JP", "ko-KR",
    "hi-IN", "sv-SE", "da-DK", "nb-NO", "fi-FI", "cs-CZ", "ro-RO", "hu-HU",
    "el-GR", "he-IL", "id-ID", "vi-VN", "th-TH",
)


def detect_reply_locale(text, fallback="en-US"):
    """Lightweight stdlib locale guesser for auto-mode TTS voice selection."""
    import re
    s = str(text or "")
    low = s.lower()
    if re.search(r"[\u0600-\u06ff]", s):
        return "ar-SA"
    if re.search(r"[\u0590-\u05ff]", s):
        return "he-IL"
    if re.search(r"[\u0400-\u04ff]", s):
        return "ru-RU"
    if re.search(r"[\u3040-\u30ff]", s):
        return "ja-JP"
    if re.search(r"[\uac00-\ud7af]", s):
        return "ko-KR"
    if re.search(r"[\u4e00-\u9fff]", s):
        return "zh-CN"
    if re.search(r"[\u0900-\u097f]", s):
        return "hi-IN"
    if re.search(r"[\u0e00-\u0e7f]", s):
        return "th-TH"
    if re.search(r"[ğĞıİşŞ]", s):
        return "tr-TR"
    if re.search(r"[ąćęłńśźżĄĆĘŁŃÓŚŹŻ]", s):
        return "pl-PL"
    if re.search(r"[äßÄÖÜ]", s):
        return "de-DE"
    words = set(re.findall(r"[a-z]+", low))
    de_hits = len(words & {"ich", "nicht", "bitte", "und", "das", "die", "der", "ist", "ein", "eine", "danke", "licht", "lampe", "schalte", "mach", "aus", "jetzt", "heute", "morgen"})
    tr_hits = len(words & {"bir", "ben", "sen", "evet", "hayir", "tamam", "merhaba", "selam", "icin", "lutfen", "tesekkur", "ac", "kapat"})
    pl_hits = len(words & {"tak", "nie", "jest", "bardzo", "dziekuje", "prosze", "wlacz", "wylacz", "swiatlo", "dzisiaj", "jutro"})
    fr_hits = len(words & {"bonjour", "merci", "oui", "non", "avec", "pour", "dans", "est", "les", "des"})
    es_hits = len(words & {"hola", "gracias", "si", "pero", "para", "con", "esta", "una", "las", "los"})
    en_hits = len(words & {"the", "and", "is", "are", "turn", "light", "lights", "on", "off", "yes", "sure", "okay", "done", "your", "you", "have", "that", "this", "what", "when", "with"})
    scored = [("de-DE", de_hits), ("tr-TR", tr_hits), ("pl-PL", pl_hits), ("fr-FR", fr_hits), ("es-ES", es_hits), ("en-US", en_hits)]
    lang, score = max(scored, key=lambda kv: kv[1])
    if score == 0:
        return "en-US" if normalise_locale(fallback) == "auto" else fallback
    return lang

# Vocabulary of the one native seam below, shared with its test fake.
AUTHORIZED = "authorized"
DENIED = "denied"
RESTRICTED = "restricted"
NOT_DETERMINED = "not_determined"

# SFSpeechRecognizerAuthorizationStatus / AVAuthorizationStatus, in their own
# orders: speech counts denied before restricted, the microphone the reverse.
_SPEECH_STATUS = {0: NOT_DETERMINED, 1: DENIED, 2: RESTRICTED, 3: AUTHORIZED}
_MICROPHONE_STATUS = {0: NOT_DETERMINED, 1: RESTRICTED, 2: DENIED, 3: AUTHORIZED}

# 1024 frames is ~21 ms at the 48 kHz mono format this Mac's input node reports:
# short enough that a partial hypothesis is not held back by the buffer.
_TAP_BUFFER_FRAMES = 1024

# Apple's guidance for SFSpeechRecognitionRequest.contextualStrings is "about a
# hundred" phrases; more only dilutes the bias.
MAX_VOCABULARY = 100

# How Apple ends a capture in which nobody spoke. It is silence, not a failure.
_NO_SPEECH_ERRORS = {("kAFAssistantErrorDomain", 1110), ("kLSRErrorDomain", 1110)}

# The first recognition request in a process waited ~2 s for its first partial
# (measured on this Mac, 2026-09-26); every later one answered in tens of ms.
# prewarm() pays that with half a second of silence, at most this often.
PREWARM_SECONDS = 600.0
_WARM_UP_FRAMES = 8000              # 0.5 s at 16 kHz


class SpeechError(RuntimeError):
    """A speech operation failed and this module said so out loud."""


class SpeechUnavailable(SpeechError):
    """This Mac or this interpreter has no usable speech resource.

    Raised when PyObjC is missing, the recognizer is unavailable, a permission is
    refused, or the audio engine will not start.
    """


class UnsupportedLocale(SpeechError):
    """No recognizer or no voice exists for the requested language."""


def _unavailable(error):
    return SpeechUnavailable(
        "PyObjC's Speech/AVFoundation is not available to this Python: %s" % (error,))


def _ignore(*_args):
    """The default callback: a caller may watch only the events it cares about."""


def normalise_locale(identifier):
    """`de-DE`, `de_DE` and `TR-tr` compare equal; None and "" become "".

    Speech reports identifiers as `de-DE` while ``NSLocale`` spells the same
    language `de_DE`, and a settings file may be either; every comparison in
    this module goes through this function.
    """
    if identifier is None:
        return ""
    return str(identifier).strip().replace("_", "-").lower()


def transcription_text(value):
    """The plain text of an Apple transcription value, or "" when there is none.

    Accepts an ``SFTranscription`` (``formattedString``), an
    ``SFSpeechRecognitionResult`` (``bestTranscription``) or a plain string, and
    returns "" for anything else: an object's repr would otherwise be handed
    downstream as if it had been spoken.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    best = getattr(value, "bestTranscription", None)
    if callable(best):
        value = best()
        if value is None:
            return ""
    formatted = getattr(value, "formattedString", None)
    if callable(formatted):
        text = formatted()
        return "" if text is None else str(text)
    return ""


def _detail(error):
    """A bounded, human-readable suffix for a platform error, or ""."""
    if error is None:
        return ""
    description = getattr(error, "localizedDescription", None)
    if callable(description):
        description = description()
    if not description:
        description = str(error)
    description = " ".join(str(description).split())
    return ": " + description[:200] if description else ""


@runtime_checkable
class SpeechInput(Protocol):
    """What the Pet controller needs from a microphone adapter."""

    def start(self, on_partial, on_final, on_error):
        """Begin one capture; the callbacks are in arrival order."""

    def stop(self):
        """End the capture and give its resources back; safe to repeat."""

    def close(self):
        """Release the recognizer and the audio engine for good."""


@runtime_checkable
class SpeechOutput(Protocol):
    """What the Pet controller needs from a speech output adapter."""

    def speak(self, text, on_done):
        """Speak one reply; ``on_done`` reports the end of that playback."""

    def stop(self):
        """Interrupt playback; safe to repeat."""


class _NativeBackends:
    """The one seam through which Speech, AVFoundation and Foundation are reached.

    Every method imports its framework here, on first use, so importing this
    module imports nothing Apple. Tests replace this whole object with a fake;
    the adapter never imports a framework itself.
    """

    def supported_locales(self):
        from Speech import SFSpeechRecognizer

        return tuple(str(locale.identifier())
                     for locale in SFSpeechRecognizer.supportedLocales())

    def speech_authorization(self):
        from Speech import SFSpeechRecognizer

        return _SPEECH_STATUS.get(int(SFSpeechRecognizer.authorizationStatus()),
                                  NOT_DETERMINED)

    def microphone_authorization(self):
        import AVFoundation

        return _MICROPHONE_STATUS.get(
            int(AVFoundation.AVCaptureDevice.authorizationStatusForMediaType_(
                AVFoundation.AVMediaTypeAudio)), NOT_DETERMINED)

    def request_speech_authorization(self, callback):
        """Ask Apple for speech permission; ``callback(granted)`` runs on the main queue.

        The platform answers on its own queue, and the rest of this module
        assumes the main thread, so the hop happens here rather than in the
        adapter.
        """
        from Foundation import NSOperationQueue
        from Speech import SFSpeechRecognizer

        def answer(status):
            NSOperationQueue.mainQueue().addOperationWithBlock_(
                lambda: callback(int(status) == 3))

        SFSpeechRecognizer.requestAuthorization_(answer)

    def request_microphone_authorization(self, callback):
        """Prompt only after a mic gesture and return the decision on AppKit's queue."""
        import AVFoundation
        from Foundation import NSOperationQueue

        def answer(granted):
            NSOperationQueue.mainQueue().addOperationWithBlock_(
                lambda: callback(bool(granted)))

        AVFoundation.AVCaptureDevice.requestAccessForMediaType_completionHandler_(
            AVFoundation.AVMediaTypeAudio, answer)

    def make_recognizer(self, locale):
        from Foundation import NSLocale
        from Speech import SFSpeechRecognizer

        recognizer = SFSpeechRecognizer.alloc().initWithLocale_(
            NSLocale.localeWithLocaleIdentifier_(locale))
        if recognizer is None:
            raise UnsupportedLocale("macOS has no speech recognizer for %r" % (locale,))
        return recognizer

    def make_request(self):
        from Speech import SFSpeechAudioBufferRecognitionRequest

        return SFSpeechAudioBufferRecognitionRequest.alloc().init()

    def make_engine(self):
        import AVFoundation

        return AVFoundation.AVAudioEngine.alloc().init()

    def make_synthesizer(self):
        import AVFoundation

        return AVFoundation.AVSpeechSynthesizer.alloc().init()

    def voice_for_locale(self, locale):
        import AVFoundation

        return AVFoundation.AVSpeechSynthesisVoice.voiceWithLanguage_(locale)

    def make_utterance(self, text):
        import AVFoundation

        return AVFoundation.AVSpeechUtterance.alloc().initWithString_(text)

    def stop_speaking(self, synthesizer):
        import AVFoundation

        synthesizer.stopSpeakingAtBoundary_(AVFoundation.AVSpeechBoundaryImmediate)

    def warm_up(self, locale, on_device):
        """Half a second of silence through a throwaway recognizer and request.

        Loads the speech service connection and the language model for this
        process — the cost is per process, not per recognizer (a fresh
        recognizer in a warm process answers in tens of ms), so the capture's
        own recognizer is never touched from this thread. No microphone and no
        audio device are involved; the handle keeps the request alive until it
        has run out.
        """
        import AVFoundation
        from Speech import SFSpeechAudioBufferRecognitionRequest

        recognizer = self.make_recognizer(locale)
        request = SFSpeechAudioBufferRecognitionRequest.alloc().init()
        request.setShouldReportPartialResults_(False)
        if on_device and recognizer.supportsOnDeviceRecognition():
            request.setRequiresOnDeviceRecognition_(True)
        silence_format = AVFoundation.AVAudioFormat.alloc(
        ).initStandardFormatWithSampleRate_channels_(16000.0, 1)
        silence = AVFoundation.AVAudioPCMBuffer.alloc().initWithPCMFormat_frameCapacity_(
            silence_format, _WARM_UP_FRAMES)
        silence.setFrameLength_(_WARM_UP_FRAMES)

        def finished(_result, _error):
            pass                        # nothing to hear: the load was the point

        task = recognizer.recognitionTaskWithRequest_resultHandler_(request, finished)
        request.appendAudioPCMBuffer_(silence)
        request.endAudio()
        return (recognizer, request, task, finished)


def _background(fn):
    threading.Thread(target=fn, name="ayra-speech-warm-up", daemon=True).start()


def _native_or_none(builder):
    """The Objective-C delegate class, or None when this interpreter has no PyObjC."""
    try:
        return builder()
    except SpeechUnavailable:
        return None


class MacSpeechInput:
    """One microphone capture at a time, over ``SFSpeechRecognizer``.

    ``output`` is the playback adapter whose reply must not be transcribed back
    into the microphone: if it is set, every ``start()`` stops it before the tap
    goes in. ``backends`` is the native seam and defaults to the real frameworks.

    Lifecycle: ``start()`` installs the audio tap and begins recognition,
    ``stop()`` removes the tap, ends recognition and releases the request, and
    ``close()`` tears the recognizer and the audio engine down for good. A
    session ends itself when the recognizer delivers a final result or fails;
    ``stop()`` after that is a no-op, and so is a second ``stop()``. A late
    callback from a settled session cannot reach the callbacks, because a
    released session has none.
    """

    def __new__(cls, *args, **kwargs):
        # The adapter is its own delegate, so an instance must be an
        # Objective-C object where PyObjC exists. The class cannot be a
        # module-level subclass: pyobjc would need NSObject first in the bases
        # and would import Foundation at module import time.
        if cls is MacSpeechInput:
            native = _native_or_none(_native_input_class)
            if native is not None:
                return native.alloc().init()
        return object.__new__(cls)

    def __init__(self, locale=DEFAULT_LOCALE, output=None, backends=None, on_device=True,
                 clock=time.monotonic, spawn=None):
        self.locale = DEFAULT_LOCALE if not locale else str(locale)
        self._output = output
        self._backends = backends if backends is not None else _NativeBackends()
        self._clock = clock
        self._spawn = spawn if spawn is not None else _background
        self._warmed_at = None
        self._warm_handle = None
        # Prefer the Mac's own recognizer when its language model is installed:
        # partials arrive in tens of milliseconds, nothing leaves the Mac, and
        # the server's one-minute cap on a request does not apply.
        self._on_device = bool(on_device)
        self._vocabulary = ()
        self._callbacks = None
        self._recognizer = None
        self._engine = None
        self._request = None
        self._task = None
        self._tap_block = None
        self._tapped = False
        self._running = False
        self._session = 0
        self._active = False
        self._closed = False

    @property
    def active(self):
        """Whether a capture is running right now."""
        return self._active

    @property
    def closed(self):
        """Whether ``close()`` has released this adapter for good."""
        return self._closed

    def set_vocabulary(self, phrases):
        """Words the recognizer should bias toward (installed app names)."""
        kept, seen = [], set()
        for phrase in phrases or ():
            if not isinstance(phrase, str) or not phrase.strip():
                continue
            if phrase.casefold() in seen:
                continue
            seen.add(phrase.casefold())
            kept.append(phrase.strip())
            if len(kept) >= MAX_VOCABULARY:
                break
        self._vocabulary = tuple(kept)

    def prewarm(self):
        """Load the recognizer before the first capture — silently.

        The first request in a process is slow (see PREWARM_SECONDS); this
        pays for it with a throwaway request on half a second of silence, so
        the first spoken "open Chrome" is as fast as every later one. It never
        asks for a permission, never opens the microphone, does nothing during
        a capture or after close(), and never raises: it is an optimisation.
        """
        if self._closed or self._active:
            return
        now = self._clock()
        if self._warmed_at is not None and now - self._warmed_at < PREWARM_SECONDS:
            return
        try:
            if self._backends.speech_authorization() != AUTHORIZED:
                return
        except Exception:
            return
        norm = normalise_locale(self.locale)
        if norm != "auto" and norm not in {
                normalise_locale(name) for name in SUPPORTED_LOCALES}:
            return
        self._warmed_at = now
        eff_locale = "en-US" if norm == "auto" else self.locale
        backends, locale, on_device = self._backends, eff_locale, self._on_device

        def warm():
            # Off the caller's thread: a cold warm-up blocked for 187 ms and a
            # second one for 862 ms (2026-09-26) — the pet calls this from the
            # main thread whenever its cloud opens.
            try:
                self._warm_handle = backends.warm_up(locale, on_device)
            except Exception:
                pass

        self._spawn(warm)

    def start(self, on_partial=None, on_final=None, on_error=None):
        """Begin one capture, replacing any capture that is still running.

        A failure before the capture starts is reported through ``on_error`` and
        raised, so no caller can mistake a refused microphone, an unavailable
        recognizer or an unsupported language for a live session.
        """
        if self._closed:
            raise SpeechError("this speech input is closed")
        if self._active:
            self._release("replaced")
        self._callbacks = (on_partial or _ignore, on_final or _ignore,
                           on_error or _ignore)
        self._session += 1
        self._active = True
        if self._output is not None:
            # Ayra's own reply must not be transcribed back into the Pet.
            self._output.stop()
        try:
            self._begin(self._session)
        except SpeechError as error:
            self._fail(error)
            raise

    def stop(self):
        """Remove the tap and end recognition; a second call does nothing."""
        self._release("stopped")

    def close(self):
        """Release the capture, then drop the recognizer and the audio engine."""
        if self._closed:
            return
        self._release("closed")
        self._closed = True
        self._recognizer = None
        self._engine = None

    def _begin(self, session):
        try:
            self._begin_native(session)
        except ImportError as error:
            raise _unavailable(error) from error
        except SpeechError:
            raise
        except Exception as error:
            # An AVAudioEngine/Speech NSException (a stale input format after an
            # audio route change, say) is a failed start like any other: say so.
            raise SpeechUnavailable("the microphone could not start: %s" % (error,)) from error

    def _begin_native(self, session):
        backends = self._backends
        locale = normalise_locale(self.locale)
        mac_supported = {normalise_locale(name) for name in backends.supported_locales()}
        if locale == "auto":
            eff_locale = "en-US" if "en-us" in mac_supported else ("de-DE" if "de-de" in mac_supported else self.locale)
            eff_norm = normalise_locale(eff_locale)
            if eff_norm not in mac_supported:
                raise UnsupportedLocale(
                    "macOS Speech has no recognizer for auto fallback %r" % (eff_locale,))
        else:
            eff_locale = self.locale
            if locale not in {normalise_locale(name) for name in SUPPORTED_LOCALES} and locale not in mac_supported:
                raise UnsupportedLocale(
                    "voice locale %r is not one of %s"
                    % (self.locale, ", ".join(SUPPORTED_LOCALES)))
            if locale not in mac_supported:
                raise UnsupportedLocale(
                    "macOS Speech has no recognizer for the voice locale %r" % (self.locale,))
        recognizer = self._recognizer
        if recognizer is None:
            recognizer = self._recognizer = backends.make_recognizer(eff_locale)
        if not recognizer.isAvailable():
            raise SpeechUnavailable(
                "the speech recognizer for %r is not available on this Mac"
                % (self.locale,))
        permission = backends.speech_authorization()
        if permission in (DENIED, RESTRICTED):
            raise SpeechUnavailable("speech recognition permission is %s" % permission)
        if permission == NOT_DETERMINED:
            # The user has not answered yet: the capture begins with the answer.
            backends.request_speech_authorization(
                lambda granted, asked=session: self._permission_answer(asked, granted))
            return
        self._capture()

    def _permission_answer(self, session, granted):
        """The speech-permission answer, already hopped to the main queue."""
        if not self._active or session != self._session:
            return                      # stopped or replaced while the user decided
        if not granted:
            self._fail(SpeechUnavailable("speech recognition permission was declined"))
            return
        try:
            self._capture()
        except SpeechError as error:
            self._fail(error)
        except Exception as error:
            self._fail(SpeechUnavailable("the microphone could not start: %s" % (error,)))

    def _capture(self):
        backends = self._backends
        permission = backends.microphone_authorization()
        if permission in (DENIED, RESTRICTED):
            raise SpeechUnavailable("microphone permission is %s" % permission)
        if permission == NOT_DETERMINED:
            backends.request_microphone_authorization(
                lambda granted, asked=self._session: self._microphone_answer(asked, granted))
            return
        self._capture_authorized()

    def _microphone_answer(self, session, granted):
        if not self._active or session != self._session:
            return
        if not granted:
            self._fail(SpeechUnavailable("microphone permission was declined"))
            return
        try:
            self._capture_authorized()
        except SpeechError as error:
            self._fail(error)
        except Exception as error:
            self._fail(SpeechUnavailable("the microphone could not start: %s" % (error,)))

    def _capture_authorized(self):
        backends = self._backends
        request = self._request = backends.make_request()
        request.setShouldReportPartialResults_(True)
        if self._on_device and self._recognizer.supportsOnDeviceRecognition():
            request.setRequiresOnDeviceRecognition_(True)
        if self._vocabulary:
            request.setContextualStrings_(list(self._vocabulary))
        self._task = self._recognizer.recognitionTaskWithRequest_delegate_(request, self)
        engine = self._engine
        if engine is None:
            engine = self._engine = backends.make_engine()
        node = engine.inputNode()

        def feed(buffer, _when):
            request.appendAudioPCMBuffer_(buffer)

        self._tap_block = feed
        node.installTapOnBus_bufferSize_format_block_(
            0, _TAP_BUFFER_FRAMES, node.outputFormatForBus_(0), feed)
        self._tapped = True
        started, error = engine.startAndReturnError_(None)
        if not started:
            raise SpeechUnavailable("the microphone engine refused to start%s"
                                    % _detail(error))
        self._running = True

    def _release(self, reason):
        """Give back exactly the resources this session acquired, once.

        The tap goes first, then recognition ends and the request is dropped:
        after this the session has no callbacks, so a late delegate callback
        from it cannot be delivered anywhere.
        """
        if not self._active:
            return
        self._active = False
        self._callbacks = None
        engine, request, task = self._engine, self._request, self._task
        # Every capture gets a fresh engine: one reused across an audio route
        # change (AirPods in or out) keeps a stale input format, and its next
        # installTap/start throws (review 2026-09-26).
        self._engine = None
        self._request = self._task = self._tap_block = None
        if engine is not None:
            if self._running:
                self._running = False
                engine.stop()
            if self._tapped:
                self._tapped = False
                engine.inputNode().removeTapOnBus_(0)
        if request is not None:
            request.endAudio()
        if task is not None:
            task.cancel()

    def _partial(self, text):
        if self._callbacks is not None:
            self._callbacks[0](text)

    def _fail(self, error):
        """Release the capture exactly once, then report the failure."""
        self._settle(2, error, "failed")

    def _settle(self, index, value, reason):
        """Release this capture, THEN deliver its last event.

        The receiver may open the next capture from inside the callback (the
        controller re-arms the microphone after an action or an empty capture).
        By then this capture must be fully released — the old order (deliver,
        then release) let the old capture's tail release tear the NEW capture
        down, leaving a "listening" Pet with a dead microphone.
        """
        callbacks = self._callbacks
        self._release(reason)
        if callbacks is not None:
            callbacks[index](value)

    # -- SFSpeechRecognitionTaskDelegate (main thread) ------------------------
    #
    # These are the selectors the recognizer calls. The native subclass built by
    # _native_input_class repeats them as one-line forwards because pyobjc
    # registers only the methods that appear in an Objective-C class body.

    def speechRecognitionTask_didHypothesizeTranscription_(self, task, transcription):
        """A partial hypothesis; the session layer decides if it is stable."""
        if not self._active or (task is not None and task != self._task):
            return
        text = transcription_text(transcription)
        if not text:
            return                  # nothing was heard yet, and no repr to show
        self._partial(text)

    def speechRecognitionTask_didFinishRecognition_(self, task, result):
        """The final transcription of this session; it ends the session."""
        if not self._active or (task is not None and task != self._task):
            return
        self._settle(1, transcription_text(result), "final")

    def speechRecognitionTask_didFinishSuccessfully_(self, task, successfully):
        """The task ended: unsuccessful is an error, a wordless success is empty."""
        if not self._active or (task is not None and task != self._task):
            return
        if successfully:
            self._settle(1, "", "finished")
            return
        error = _task_error(task)
        if _is_no_speech(error):
            self._settle(1, "", "no speech")   # nobody spoke: silence, not a failure
            return
        self._fail(SpeechError("speech recognition failed%s" % _detail(error)))


def _task_error(task):
    """The NSError a finished recognition task carries, or None."""
    if task is None:
        return None
    error = getattr(task, "error", None)
    return error() if callable(error) else None


def _is_no_speech(error):
    """Whether ``error`` is Apple's "No speech detected" end of a silent capture."""
    if error is None:
        return False
    try:
        domain, code = error.domain(), int(error.code())
    except Exception:
        domain, code = None, None
    if (str(domain), code) in _NO_SPEECH_ERRORS:
        return True
    return "no speech detected" in _detail(error).lower()


class MacSpeechOutput:
    """Speaks reply text once, over ``AVSpeechSynthesizer``.

    ``speak()`` reports the end of that playback through ``on_done`` exactly
    once: when the utterance finishes, when the platform cancels it, and when
    ``stop()`` interrupts it. A callback for an utterance that was already
    settled is ignored, so a late platform cancel cannot report a newer reply as
    done. Two replies never overlap: a new ``speak()`` interrupts the previous
    one first. Blank text is reported done without waking the synthesizer.

    ``speak()`` raises ``UnsupportedLocale`` when the session's language has no
    installed voice, rather than speaking the reply in another language; a call
    that raises delivers no ``on_done``, and the caller treats the raise as the
    terminal event.
    """

    def __new__(cls, *args, **kwargs):
        if cls is MacSpeechOutput:
            native = _native_or_none(_native_output_class)
            if native is not None:
                return native.alloc().init()
        return object.__new__(cls)

    def __init__(self, locale=DEFAULT_LOCALE, backends=None):
        self.locale = DEFAULT_LOCALE if not locale else str(locale)
        self._backends = backends if backends is not None else _NativeBackends()
        self._synthesizer = None
        self._pending = None
        self._closed = False

    @property
    def speaking(self):
        """Whether an utterance is still awaiting its terminal callback."""
        return self._pending is not None

    @property
    def closed(self):
        """Whether ``close()`` has released this adapter for good."""
        return self._closed

    def speak(self, text, on_done=None):
        """Speak one reply and report its end once through ``on_done``."""
        if self._closed:
            raise SpeechError("this speech output is closed")
        done = on_done or _ignore
        text = "" if text is None else str(text)
        if not text.strip():
            done()                  # nothing to say, but the caller is settled
            return
        if self._pending is not None:
            self.stop()             # the newest reply interrupts the older one
        try:
            target_locale = detect_reply_locale(text) if normalise_locale(self.locale) == "auto" else self.locale
            voice = self._backends.voice_for_locale(target_locale)
            if voice is None and normalise_locale(self.locale) == "auto":
                voice = self._backends.voice_for_locale("en-US")
            if voice is None:
                raise UnsupportedLocale(
                    "macOS has no speech voice for %r" % (target_locale,))
            utterance = self._backends.make_utterance(text)
            utterance.setVoice_(voice)
            synthesizer = self._synthesizer_now()
        except ImportError as error:
            raise _unavailable(error) from error
        self._pending = {"utterance": utterance, "on_done": done}
        synthesizer.speakUtterance_(utterance)

    def stop(self):
        """Interrupt playback; the pending utterance reports done exactly once.

        The platform may deliver its own cancel callback while the synthesizer
        is being silenced; whichever arrives first settles the utterance and the
        other one finds nothing to settle.
        """
        if self._synthesizer is not None:
            self._backends.stop_speaking(self._synthesizer)
        self._settle()

    def close(self):
        """Stop playback and release the synthesizer."""
        if self._closed:
            return
        self.stop()
        self._closed = True
        self._synthesizer = None

    def _synthesizer_now(self):
        """The synthesizer, created on first use, with this adapter as delegate."""
        if self._synthesizer is None:
            synthesizer = self._backends.make_synthesizer()
            synthesizer.setDelegate_(self)
            self._synthesizer = synthesizer
        return self._synthesizer

    def _settle(self, utterance=None):
        """Report the pending utterance done once; ignore anything else."""
        pending = self._pending
        if pending is None:
            return
        if utterance is not None and utterance is not pending["utterance"]:
            return                  # a callback for an already settled utterance
        self._pending = None
        pending["on_done"]()

    # -- AVSpeechSynthesizerDelegate (main thread) ----------------------------

    def speechSynthesizer_didFinishSpeechUtterance_(self, synthesizer, utterance):
        """Playback reached the end of the utterance."""
        self._settle(utterance)

    def speechSynthesizer_didCancelSpeechUtterance_(self, synthesizer, utterance):
        """Playback was interrupted."""
        self._settle(utterance)


_INPUT_CLASS = None
_OUTPUT_CLASS = None


def _native_input_class():
    """The Speech delegate class, built once per process.

    Two measured pyobjc constraints shape this: an Objective-C class needs
    ``NSObject`` as its first base, and pyobjc registers only the methods that
    appear in the class body of an Objective-C class — a plain-Python mixin's
    methods stay invisible to the runtime. The body below therefore repeats the
    three recognition selectors as one-line forwards into the adapter. The class
    is cached because pyobjc refuses to build the same class name twice in one
    process, and the body deliberately defines no ``__init__``: the adapter's own
    ``__init__`` must stay the one that runs.

    Speech is imported BEFORE the class body on purpose: pyobjc fixes each
    selector's Objective-C signature when the class is built, and without the
    framework's metadata it types every argument as an object. Speech calls
    ``speechRecognitionTask:didFinishSuccessfully:`` with a C BOOL, so YES
    (0x1) was dereferenced as a pointer and the Pet segfaulted at the end of
    its first recognition (live, 2026-09-26 03:47:09).
    """
    global _INPUT_CLASS
    if _INPUT_CLASS is not None:
        return _INPUT_CLASS
    try:
        import Speech  # noqa: F401 — loads the delegate metadata (see above)
        from Foundation import NSObject
    except ImportError as error:
        raise _unavailable(error) from error

    class _AyraMacSpeechInput(NSObject, MacSpeechInput):
        """The adapter itself, wearing the Objective-C delegate surface."""

        def speechRecognitionTask_didHypothesizeTranscription_(self, task, transcription):
            MacSpeechInput.speechRecognitionTask_didHypothesizeTranscription_(
                self, task, transcription)

        def speechRecognitionTask_didFinishRecognition_(self, task, result):
            MacSpeechInput.speechRecognitionTask_didFinishRecognition_(self, task, result)

        def speechRecognitionTask_didFinishSuccessfully_(self, task, successfully):
            MacSpeechInput.speechRecognitionTask_didFinishSuccessfully_(
                self, task, successfully)

    _INPUT_CLASS = _AyraMacSpeechInput
    return _INPUT_CLASS


def _native_output_class():
    """The AVSpeechSynthesizerDelegate class, built once per process.

    Same shape and same reasons as ``_native_input_class``.
    """
    global _OUTPUT_CLASS
    if _OUTPUT_CLASS is not None:
        return _OUTPUT_CLASS
    try:
        from Foundation import NSObject
    except ImportError as error:
        raise _unavailable(error) from error

    class _AyraMacSpeechOutput(NSObject, MacSpeechOutput):
        """The adapter itself, wearing the Objective-C delegate surface."""

        def speechSynthesizer_didFinishSpeechUtterance_(self, synthesizer, utterance):
            MacSpeechOutput.speechSynthesizer_didFinishSpeechUtterance_(
                self, synthesizer, utterance)

        def speechSynthesizer_didCancelSpeechUtterance_(self, synthesizer, utterance):
            MacSpeechOutput.speechSynthesizer_didCancelSpeechUtterance_(
                self, synthesizer, utterance)

    _OUTPUT_CLASS = _AyraMacSpeechOutput
    return _OUTPUT_CLASS


def available_locales(backends=None):
    """The normalised locales this Mac's recognizer accepts.

    The settings screen offers the intersection of this with
    ``SUPPORTED_LOCALES``; ``start()`` refuses anything outside both.
    """
    backends = backends if backends is not None else _NativeBackends()
    try:
        return tuple(sorted({normalise_locale(name) for name in backends.supported_locales()}))
    except ImportError as error:
        raise _unavailable(error) from error
