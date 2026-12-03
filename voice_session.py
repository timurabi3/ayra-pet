"""Pure voice session state machine: phases, turn identity, and stable partials.

This module owns the legal phases of the Mac Pet's voice conversation and decides
which speech callback may start one conversational turn. It has no microphone, no
AppKit and no network: the speech adapter posts plain VoiceEvent values, and the
Pet controller drives the phases with start/stop and the begin_* calls. A final
transcript is returned here at most once per utterance ID, a stopped or failed
generation refuses late callbacks, and a partial that has settled across two
observed partials may expose an already-open app for the early open_app path.

Only the open_app intent may act on the canonical app name returned by
`stable_partial`, and only on the canonical name supplied by the caller in
`app_names`; this module never synthesizes text that was not spoken or supplied.
"""
from __future__ import annotations

import string
import time
from collections import deque
from dataclasses import dataclass

OFF = "off"
LISTENING = "listening"
THINKING = "thinking"
SPEAKING = "speaking"
ERROR = "error"

# Punctuation becomes a separator, then literal whitespace collapses, so
# "Open  Notes!" normalizes exactly like "open notes" and word boundaries hold.
_PUNCTUATION_SEPARATORS = str.maketrans({char: " " for char in string.punctuation})


@dataclass(frozen=True)
class VoiceEvent:
    """One speech callback: a partial hypothesis or a final transcript."""

    kind: str
    utterance_id: str
    text: str = ""


def normalize(text):
    """Lowercase, strip punctuation and collapse whitespace for comparisons."""
    return " ".join(str(text).lower().translate(_PUNCTUATION_SEPARATORS).split())


class VoiceSession:
    """The voice conversation's phases and at-most-once turn admission.

    `clock` is a monotonic seconds callable (injected in tests, never slept on),
    `stability_ms` is how far apart two successive identical partials must land
    before the candidate counts as stable, and `settled_limit` bounds the FIFO of
    remembered utterance IDs so the bound stays observable.
    """

    def __init__(self, clock=time.monotonic, stability_ms=250, settled_limit=64):
        self._clock = clock
        self._stability_s = stability_ms / 1000.0
        self._settled_limit = settled_limit
        self._state = OFF
        self._active = False
        self._settled_ids = deque()
        self._settled_seen = set()
        # utterance_id -> (previous normalized text, previous time, current text, current time)
        self._partials = {}
        self._latest_partial_utterance = None
        self._stable_fired = set()

    @property
    def state(self):
        """One of: "off", "listening", "thinking", "speaking", "error"."""
        return self._state

    def start(self):
        """Open a fresh listening generation, dropping the previous generation's partial memory."""
        self._active = True
        self._partials.clear()
        self._latest_partial_utterance = None
        self._stable_fired.clear()
        self._state = LISTENING

    def stop(self):
        """Stop and go off; the generation dies so late callbacks cannot send a turn."""
        self._active = False
        self._partials.clear()
        self._latest_partial_utterance = None
        self._stable_fired.clear()
        self._state = OFF

    def fail(self):
        """Enter the error phase and invalidate the generation; only start() recovers."""
        self._active = False
        self._partials.clear()
        self._latest_partial_utterance = None
        self._stable_fired.clear()
        self._state = ERROR

    def begin_thinking(self):
        self._set_phase(THINKING)

    def begin_speaking(self):
        self._set_phase(SPEAKING)

    def begin_listening(self):
        """Back to listening: an interruption, or reply playback finished."""
        self._set_phase(LISTENING)

    def _set_phase(self, phase):
        # A dead generation (off or failed) is never resurrected by a late callback.
        if self._active:
            self._state = phase

    def accept(self, event: VoiceEvent) -> str | None:
        """Return nonempty final text at most once per utterance ID; else None.

        Partials are only remembered for stable-candidate detection, an empty
        final is silence rather than a turn (it does not settle the ID), events
        while off or after fail() are refused, and a repeated utterance ID is a
        duplicate even if its text differs.
        """
        if not self._active:
            return None
        if event.kind == "partial":
            self._remember_partial(event)
            return None
        if event.kind != "final":
            return None
        text = event.text if isinstance(event.text, str) else ""
        if not text.strip():
            return None
        if event.utterance_id in self._settled_seen:
            return None
        self._settle(event.utterance_id)
        # The utterance is over: its partial history can no longer open anything.
        self._partials.pop(event.utterance_id, None)
        if self._latest_partial_utterance == event.utterance_id:
            self._latest_partial_utterance = None
        return text

    def stable_partial(self, app_names, now=None) -> str | None:
        """The canonical installed-app name once two successive partials agree.

        Returns an entry of `app_names` (the caller's own canonical name, never
        synthesized text) exactly once per utterance, only when the same
        normalized candidate was seen in two successive partials of that
        utterance at least `stability_ms` apart, and only when that candidate
        names one of `app_names` (matched as whole words, so "Open Notes"
        matches "Notes"). `now` may state the evaluation instant; the stability
        window itself is always measured between the two partials' arrival
        times, each stamped when accept() recorded it.

        Only the open_app intent may act on this result, and only on this
        canonical name: the module never synthesizes text, so the caller
        receives nothing but an entry of `app_names`.
        """
        if not self._active:
            return None
        utterance_id = self._latest_partial_utterance
        if utterance_id is None or utterance_id in self._stable_fired:
            return None
        entry = self._partials.get(utterance_id)
        if entry is None:
            return None
        previous_text, previous_time, current_text, current_time = entry
        if previous_text is None or previous_text != current_text:
            return None
        if current_time - previous_time < self._stability_s:
            return None
        canonical = _match_app(current_text, app_names)
        if canonical is None:
            return None
        self._stable_fired.add(utterance_id)
        return canonical

    def _remember_partial(self, event):
        normalized = normalize(event.text)
        stamped = self._clock()
        previous = self._partials.get(event.utterance_id)
        if previous is None:
            self._partials[event.utterance_id] = (None, None, normalized, stamped)
        else:
            self._partials[event.utterance_id] = (previous[2], previous[3], normalized, stamped)
        self._latest_partial_utterance = event.utterance_id

    def _settle(self, utterance_id):
        self._settled_seen.add(utterance_id)
        self._settled_ids.append(utterance_id)
        while len(self._settled_ids) > self._settled_limit:
            self._settled_seen.discard(self._settled_ids.popleft())


def _match_app(candidate, app_names):
    """The longest canonical entry of `app_names` whose whole words appear in `candidate`."""
    candidate_words = candidate.split()
    best, best_len = None, 0
    for name in app_names or ():
        if not isinstance(name, str):
            continue
        name_words = normalize(name).split()
        if not name_words or len(name_words) <= best_len:
            continue
        if _contains_run(candidate_words, name_words):
            best, best_len = name, len(name_words)
    return best


def _contains_run(words, run):
    size = len(run)
    return any(words[start:start + size] == run for start in range(len(words) - size + 1))
