#!/usr/bin/env python3
"""The pet's conversation, kept across restarts (2026-10-14).

Until then every pet run started empty: a restart was the only way a
conversation ended, and the model forgot it. The rows are now saved as JSON
and restored at start. The debug log (~/.ayra/pet-chat-transcript.jsonl) is
no substitute: it records every streamed delta and was test-polluted until
2026-10-11.

The controller saves after a turn ends and between turns — never mid-turn, so
a half-written turn is never restored. The pet has no SIGTERM handler: what a
restart interrupts, settle() closes. Stdlib only.
"""
import json
import os
import tempfile
import time

PATH = os.path.expanduser(os.environ.get("AYRA_PET_CONVERSATION")
                          or "~/.ayra/pet-conversation.json")
VERSION = 1
MAX_ROWS = 600
MAX_BYTES = 2_000_000
INTERRUPTED = "interrupted — the pet restarted"
RESOLVED = ("ok", "error")


def _path(path):
    return os.path.expanduser(path or PATH)


def _size(rows):
    return len(json.dumps(rows, ensure_ascii=False).encode("utf-8"))


def trim(events, max_rows=MAX_ROWS, max_bytes=MAX_BYTES):
    """The newest rows that fit. A cut always lands before a user row, so no
    turn is split; the summary rows of compaction may be cut like any other."""
    rows = list(events)
    cut = max(0, len(rows) - max_rows)
    while cut < len(rows) and _size(rows[cut:]) > max_bytes:
        cut += max(1, (len(rows) - cut) // 4)
    if cut == 0:
        return rows
    while cut < len(rows) and rows[cut].get("kind") != "user":
        cut += 1
    return rows[cut:]


def settle(events):
    """Copies of the rows with what a restart interrupted closed: a tool call
    that never resolved becomes an error, an open thinking or reply row ends."""
    out = []
    for event in events:
        event = dict(event)
        if event.get("kind") == "tool" and event.get("status") not in RESOLVED:
            event.update(status="error", error=INTERRUPTED, done=True)
        elif not event.get("done", True):
            event["done"] = True
        out.append(event)
    return out


def save(events, path=None, max_rows=MAX_ROWS, max_bytes=MAX_BYTES):
    """Write the conversation atomically (owner-only); returns the rows kept."""
    path = _path(path)
    rows = trim(events, max_rows, max_bytes)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".pet-conversation-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"version": VERSION, "saved_at": time.time(), "events": rows},
                      handle, ensure_ascii=False)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return len(rows)


def load(path=None):
    """The saved rows, or [] — a file that cannot be read as a conversation is
    moved aside (….corrupt-<time>) rather than lost or retried forever."""
    path = _path(path)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict) or data.get("version") != VERSION \
                or not isinstance(data.get("events"), list):
            raise ValueError("not a saved conversation")
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:          # JSONDecodeError is a ValueError
        print(f"[ayra-pet] conversation file set aside: {exc}", flush=True)
        try:
            # Reserve a distinct path even when two failures share a timestamp.
            stamp = time.strftime("%Y%m%d-%H%M%S")
            prefix = f"{os.path.basename(path)}.corrupt-{stamp}-"
            with tempfile.NamedTemporaryFile(dir=os.path.dirname(path) or ".",
                                             prefix=prefix, delete=False) as backup:
                pass
            try:
                os.replace(path, backup.name)
            except OSError:
                os.unlink(backup.name)
        except OSError:
            pass
        return []
    return [event for event in data["events"] if isinstance(event, dict) and "kind" in event]


def signature(events):
    """A cheap fingerprint that changes when a row is added or the last row
    changes — enough to tell an autosave whether there is anything to write."""
    if not events:
        return (0,)
    last = events[-1]
    return (len(events), last.get("kind"), last.get("status"), bool(last.get("done")),
            str(last.get("text") or ""), str(last.get("result") or ""))
