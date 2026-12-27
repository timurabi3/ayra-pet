#!/usr/bin/env python3
"""The chat conversation as typed events.

This replaces `PetController.chat_history`, which was a flat list of
`{"role", "content"}` strings and therefore could only ever render "You: …" and
"Ayra: …". Thinking and tool calls had nowhere to live, which is the whole
reason the bubble could not show them.

An event is one row in the transcript:

    {"kind": "user",     "text": str,  "done": True}
    {"kind": "thinking", "text": str,  "done": bool}
    {"kind": "reply",    "text": str,  "done": bool}
    {"kind": "tool",     "call_id": str, "name": str, "args": dict,
                         "arguments": str,          # raw JSON, as the model sent it
                         "status": "pending|awaiting|running|ok|error",
                         "result": str, "error": str, "done": bool}
    {"kind": "error",    "text": str,  "done": True}

Pure Python — no AppKit, no network — so the merging and conversion rules are
unit tested in tests/test_transcript.py rather than discovered on screen.
"""
import json
import os
import time

import attachments
import vision

STREAMED_KINDS = ("thinking", "reply")
TOOL_RESOLVED = ("ok", "error")

# Local voice rows shown in the cloud but never replayed into a model request.
NOT_REPLAYED = frozenset({"voice"})

# Every event is also appended here when a recorder is attached, so a turn that
# "went nuts" is readable as a file afterwards instead of only as a screenshot.
# One JSON object per line; rotate by hand, it is a debug aid, not a ledger.
TRANSCRIPT_LOG = os.path.expanduser("~/.ayra/pet-chat-transcript.jsonl")

# The first message of a compacted conversation (context.py decides when).
SUMMARY_PREFIX = "[Summary of the earlier conversation]\n"

# The screenshot tool ends its result with ⟦screen:<path>⟧. Only that tool's
# marker counts, and only for a file inside vision.SCREENS_DIR (screen_image).
SCREEN_MARK = "⟦screen:"
SCREEN_MARK_END = "⟧"
IMAGE_TOOLS = frozenset({"screenshot", "ui_inspect", "ui_zoom"})
CONSENT_TEXT = "lets Ayra see your screen for the rest of this conversation — Run or Skip"


def consent_text(event):
    """What Run grants, for the awaiting row: the screen, or one app for the cursor."""
    grant = str(event.get("consent") or "")
    if grant.startswith("ui:"):
        reason = event.get("consent_reason") or f"lets Ayra's cursor act in {grant[3:]}"
        return f"{reason} for the rest of this conversation — Run or Skip"
    return CONSENT_TEXT


class Transcript:
    def __init__(self, recorder=None, on_commit=None):
        self.events = []
        self.grants = set()          # consents given in this conversation
        self._recorder = recorder
        self._commit_cb = on_commit
        self.recording_enabled = True

    # ---------- writing ----------
    def add_user(self, text, attachments=None, done=True):
        """A user row. ``done=False`` opens it for `finish_event` to settle —
        a spoken request whose app opened mid-sentence gets its row before
        the receipt, and its final words when the sentence is over."""
        event = {"kind": "user", "text": str(text), "done": bool(done)}
        if attachments:
            event["attachments"] = [dict(att) for att in attachments]
        return self._append(event)

    def add_error(self, text):
        return self._append({"kind": "error", "text": str(text), "done": True})

    def append_delta(self, kind, text):
        """Grow the row already on screen, or start a new one.

        Streaming delivers a reply a token at a time. Without this merge the
        transcript would be one row per token; with it, a delta only starts a
        new event when the kind changes or the previous event of that kind was
        explicitly finished (a tool call between two replies, say).
        """
        last = self.events[-1] if self.events else None
        if last is not None and last["kind"] == kind and not last.get("done"):
            last["text"] += text
            return last
        return self._append({"kind": kind, "text": text, "done": False})

    def add_note(self, text):
        """A background note (scheduled task output, reminder). Marked `note`, so
        the settled fold never shows an older prompt above it."""
        event = self.append_delta("reply", text)
        event["note"] = True
        self.finish("reply")
        return event

    def finish(self, kind=None):
        """Close the newest open event, so the next delta starts a fresh row."""
        for event in reversed(self.events):
            if event.get("done"):
                continue
            if kind is None or event["kind"] == kind:
                event["done"] = True
                self._commit_event(event)
                return event
        return None

    def finish_event(self, event, **fields):
        """Settle one open row with its final fields; a settled row is left alone."""
        if (event is None or event.get("done")
                or not any(row is event for row in self.events)):
            return event            # settled already, or not a row of this transcript
        event.update(fields)
        event["done"] = True
        self._record(event)
        self._commit_event(event)
        return event

    def add_tool(self, call_id, name, args, arguments=None):
        if arguments is None:
            try:
                arguments = json.dumps(args or {})
            except (TypeError, ValueError):
                arguments = "{}"
        return self._append({
            "kind": "tool", "call_id": str(call_id), "name": str(name),
            "args": dict(args or {}), "arguments": arguments,
            "status": "pending", "result": "", "error": "", "done": False,
        })

    def update_tool(self, call_id, **fields):
        """Resolve a call by id. Silently ignores an unknown id: results arrive
        from the loop thread, and a late one for a call that is no longer here
        must not take the thread down."""
        for event in reversed(self.events):
            if event["kind"] == "tool" and event["call_id"] == str(call_id):
                event.update(fields)
                if event["status"] in TOOL_RESOLVED:
                    event["done"] = True
                    self._commit_event(event)
                self._record(event)
                return event
        return None

    def add_summary(self, text, index, turns=0):
        """Mark everything before `index` as summarised. The rows stay on
        screen; to_messages() starts at the newest summary. Not committed to
        the shared conversation — it is this surface's bookkeeping."""
        index = max(0, min(int(index), len(self.events)))
        stamp = self.events[index]["ts"] - 0.001 if index < len(self.events) else time.time()
        event = {"kind": "summary", "text": str(text), "turns": int(turns),
                 "done": True, "ts": stamp}
        self.events.insert(index, event)
        self._record(event)
        return event

    def summary_index(self):
        """Index of the newest summary row, or -1."""
        for index in range(len(self.events) - 1, -1, -1):
            if self.events[index]["kind"] == "summary":
                return index
        return -1

    def record(self, event):
        """Log a row that was added while recording was paused."""
        self._record(event)

    def clear(self):
        self.events = []
        self.grants = set()

    def restore(self, events):
        """Put back a saved conversation (conversation_store). Neither logged
        nor published again: both happened when the rows were first written."""
        self.events = list(events)

    def _append(self, event):
        event.setdefault("ts", time.time())      # merge key against remote rows
        self.events.append(event)
        self._record(event)
        if event.get("done"):
            self._commit_event(event)
        return event

    def _commit_event(self, event):
        """A row joins the shared conversation when it is FINAL.

        The recorder is called on every write (that is the debug log, and it
        wants the streamed deltas too). This hook fires once per finished row —
        a user line, a closed reply, a resolved tool call — which is exactly what
        belongs in the cross-surface transcript: broadcasting every delta would
        spam every other device with a partial sentence.
        """
        if self._commit_cb is None:
            return
        try:
            self._commit_cb(event)
        except Exception:
            pass                                  # a sync hook never breaks the chat

    def _record(self, event):
        """Write the event to the JSONL log if a recorder was attached.

        Recording failures are swallowed on purpose: a debug log must never be
        able to kill the chat that is being debugged.
        """
        if self._recorder is None or not self.recording_enabled:
            return
        try:
            self._recorder(event)
        except Exception:
            pass

    # ---------- reading ----------
    def open_event(self, kind):
        last = self.events[-1] if self.events else None
        if last is not None and last["kind"] == kind and not last.get("done"):
            return last
        return None

    def pending_tools(self):
        return [e for e in self.events
                if e["kind"] == "tool" and e["status"] not in TOOL_RESOLVED]

    # ---------- conversion back to provider messages ----------
    def to_messages(self, reasoning=False, images=False, pad=None):
        """The conversation in OpenAI-style message form, for the next request.

        Rules worth stating, because each is a wire error rather than a
        cosmetic choice:

        * **Thinking goes back only where the provider wants it**
          (`reasoning=True`), and a tool round that did not think carries
          `pad` — or no field when `pad` is None. DeepSeek's thinking mode
          requires `reasoning_content` on every earlier assistant message that
          carries tool calls: without the field it answers 400 unless it
          issued the call id itself moments ago (measured 2026-10-11), so a
          round with no thinking — one the local fallback answered — is padded
          with " " ("" passes deepseek-flash, deepseek-v4-pro rejects it). GLM
          gets the field only from a round that reasoned.
          agent_runner.REASONING_PADS says who gets what; no other provider
          is sent the field.
        * **One model response is one assistant message.** Text the model wrote
          before calling tools travels in the same message as the calls.
        * **An unresolved tool call is omitted entirely.** An assistant message
          carrying `tool_calls` with no matching `role:"tool"` reply is a hard
          400 on OpenAI-style APIs, so a call still awaiting approval or still
          running is left out — it reappears once it resolves.
        * **The newest summary row replaces everything before it.**
        * **Images go only where a model can see.** With `images=True` attached
          images and screenshots travel as image parts in user messages —
          DeepSeek takes them nowhere else (measured 2026-10-11).
        """
        events = self.events
        out = []
        # images="current" (GLM): pictures travel only from the newest user row
        # on — older ones were shown in their own turn and are only named now,
        # so a later request carries none and stays on the text model.
        image_from = 0
        if images == "current":
            image_from = next((i for i in range(len(events) - 1, -1, -1)
                               if events[i]["kind"] == "user"
                               and events[i].get("owner") not in NOT_REPLAYED), len(events))
        index = self.summary_index()
        if index >= 0:
            out.append({"role": "user", "content": SUMMARY_PREFIX + events[index]["text"]})
        index += 1
        thinking = ""                    # reasoning waiting for its assistant message
        open_reply = None                # this round's text message, if tools may follow
        while index < len(events):
            event = events[index]
            kind = event["kind"]

            # Neither Core-owned nor degraded text-only turns belong in the
            # legacy provider history. Both have different authority/context.
            if event.get("owner") in NOT_REPLAYED:
                index += 1
                continue

            if kind == "user":
                thinking, open_reply = "", None
                shown = bool(images) and index >= image_from
                out.append({"role": "user", "content": user_content(
                    event, images=shown, earlier=bool(images) and not shown)})
            elif kind == "thinking":
                open_reply = None
                if reasoning:
                    thinking += event.get("text") or ""
            elif kind == "reply":
                if event["text"].strip():        # an empty/aborted turn is not a message
                    open_reply = {"role": "assistant", "content": event["text"]}
                    if thinking:
                        open_reply["reasoning_content"], thinking = thinking, ""
                    out.append(open_reply)
            elif kind == "tool":
                run = []
                run_shown = bool(images) and index >= image_from
                while (index < len(events) and events[index]["kind"] == "tool"
                       and events[index].get("owner") not in NOT_REPLAYED):
                    run.append(events[index])
                    index += 1
                resolved = [t for t in run if t["status"] in TOOL_RESOLVED]
                if resolved:
                    calls = [{"id": t["call_id"], "type": "function",
                              "function": {"name": t["name"],
                                           "arguments": t["arguments"]}}
                             for t in resolved]
                    if open_reply is not None:
                        message = open_reply
                        message["tool_calls"] = calls
                    else:
                        message = {"role": "assistant", "content": None, "tool_calls": calls}
                        out.append(message)
                    if reasoning:
                        # A round that did not think is padded where the field
                        # must be there (DeepSeek: 400 for any call id it did
                        # not just issue) and left bare elsewhere (GLM).
                        if thinking:
                            message.setdefault("reasoning_content", thinking)
                        elif pad is not None:
                            message.setdefault("reasoning_content", pad)
                        thinking = ""
                    for tool in resolved:
                        out.append({"role": "tool", "tool_call_id": tool["call_id"],
                                    "content": _tool_content(
                                        tool, run_shown,
                                        earlier=bool(images) and not run_shown)})
                    shots = [path for path in map(screen_image, resolved) if path]
                    if run_shown and shots:
                        parts = []
                        for path in shots:
                            try:
                                parts.append(vision.image_part(path))
                            except vision.VisionError:
                                continue
                        if parts:
                            out.append({"role": "user", "content": [
                                {"type": "text", "text": "[The screenshot requested above]"}]
                                + parts})
                open_reply = None
                continue                          # index already advanced past the run
            # error and summary rows are display-only here
            index += 1
        return out


def user_content(event, images=False, earlier=False):
    """What a user event says to the model.

    The typed text goes through as-is. When files were attached, one line per
    attachment is appended (attachments.model_note) so the model knows the file
    exists, where it lives and what it may do with it. An image-only send has
    no text — the notes alone are the message. With `images=True` each image
    also travels itself, as an image part after the text: the content becomes a
    list instead of a string. `earlier` names an image that was shown in its
    own, earlier turn (to_messages' "current" scope).
    """
    text = str(event.get("text") or "")
    attached = event.get("attachments") or []
    clock = event.get("clock")
    recalled = [str(item) for item in (event.get("recalled") or []) if str(item).strip()]
    if not attached and not clock and not recalled:
        return text
    lines = [text] if text.strip() else []
    parts = []
    for att in attached:
        if images and att.get("kind") == "image":
            try:
                parts.append(vision.image_part(att["path"]))
                lines.append(attachments.model_note(att, shown=True))
                continue
            except vision.VisionError as exc:
                lines.append(f"{attachments.model_note(att)} (It could not be "
                             f"prepared for viewing: {exc})")
                continue
        lines.append(attachments.model_note(att, earlier=earlier))
    if recalled:
        # Stamped once, by agent_runner, when the turn started — like the clock,
        # so a replay is byte-identical and a later memory never rewrites it.
        lines.append("[From memory: " + " | ".join(recalled) + "]")
    if clock:
        # Stamped once, by agent_runner, when the turn started. On the user row
        # rather than in the system prompt, so the prefix of the conversation
        # never changes and the provider's prompt cache keeps hitting.
        lines.append(f"[{clock}]")
    joined = "\n".join(lines)
    return [{"type": "text", "text": joined}] + parts if parts else joined


PROMPT_CLIP_CHARS = 120     # the fold's prompt length when no width is known
CHAR_W = 6.6                # pt per character of the cloud's 11-pt monospaced font
PROMPT_LINES = 2


def prompt_clip_chars(text_width):
    """Characters of the user prompt that fit PROMPT_LINES lines of the folded
    cloud at `text_width` points; the 0.9 leaves room for word wrapping."""
    return max(24, int(PROMPT_LINES * float(text_width) / CHAR_W * 0.9))


def clip_text(text, limit):
    """`text` cut to at most `limit` characters at a word boundary, plus "…"."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > 0:
        cut = cut[:space]
    return cut.rstrip() + "…"


def _fold_prompt(events, prompt_chars):
    """The prompt the folded reply answers: the nearest earlier user row,
    clipped to `prompt_chars`. None for a note."""
    if events[-1].get("note"):
        return None
    for index in range(len(events) - 2, -1, -1):
        row = events[index]
        if row.get("kind") == "user":
            text = str(row.get("text") or "")
            clipped = clip_text(text, prompt_chars)
            return row if clipped == text else dict(row, text=clipped)
    return None


def answers(events, *, running=False):
    """Hide internal steps, keeping final answers, notes, errors and approvals."""
    shown = []
    announced, answered = running, False         # about what comes later in the exchange
    for event in reversed(events):
        kind = event["kind"]
        if kind == "user":
            announced = answered = False
        elif kind == "reply" and not event.get("note"):
            if announced or not str(event.get("text") or "").strip():
                continue
            answered = True
        elif kind == "error":
            announced = announced or answered
        elif kind == "tool" and event.get("owner") != "voice":
            announced = True
            if event.get("status") != "awaiting":
                continue
        elif kind in ("thinking", "summary"):
            continue
        shown.append(event)
    return shown[::-1]


def visible_when_settled(events, *, collapsed, hovering, prompt_chars=None):
    """The events shown once a turn settles (all rows on hover, or prompt + final reply)."""
    if not events:
        return []
    if not collapsed or hovering:
        return events
    last = events[-1]
    if (last["kind"] == "reply" and last.get("done")
            and str(last.get("text", "")).strip()):
        prompt = _fold_prompt(events, prompt_chars or PROMPT_CLIP_CHARS)
        return [prompt, last] if prompt is not None else [last]
    return events


def current_exchange(local):
    """Trim `local` events to the newest exchange starting from the latest user row."""
    local = list(local)
    start = next((index for index in range(len(local) - 1, -1, -1)
                  if local[index].get("kind") == "user"), None)
    if start is None:
        return local
    return local[start:]


def settle_transition(events, *, settled, hovering, shows_settled,
                      prompt_chars=None):
    """Return ('collapse', filtered) or ('expand', None) or None."""
    if settled and not hovering:
        if not shows_settled:
            filtered = visible_when_settled(events, collapsed=True,
                                            hovering=False,
                                            prompt_chars=prompt_chars)
            if filtered == events:
                return None
            return ("collapse", filtered)
    else:
        if shows_settled:
            return ("expand", None)
    return None


def default_log_path():
    """Where the JSONL log goes. `AYRA_PET_TRANSCRIPT_LOG` overrides the path:
    13 test modules build a real PetController, and without an override every
    one of them appended its fixture rows to the production log."""
    return os.environ.get("AYRA_PET_TRANSCRIPT_LOG") or TRANSCRIPT_LOG


def jsonl_recorder(path=None):
    """Build the recorder Transcript writes every event through.

    Tool results are clipped in the log exactly as the model sees them, so the
    file shows the turn as it actually happened, not as an unbounded dump.
    """
    path = path or default_log_path()

    def record(event):
        line = dict(event)
        for field in ("result", "error"):
            value = line.get(field) or ""
            if len(value) > 2000:
                line[field] = value[:2000] + "…"
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(
                {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **line},
                ensure_ascii=False) + "\n")
    return record


def screen_image(tool):
    """The screenshot a `screenshot` row points at, or None. Only that tool's own
    marker counts, and only for a file inside vision.SCREENS_DIR: a web page that
    prints a marker must not make the pet upload a picture from anywhere on disk."""
    if tool.get("name") not in IMAGE_TOOLS or tool.get("status") != "ok":
        return None
    text = tool.get("result") or ""
    start = text.find(SCREEN_MARK)
    end = text.find(SCREEN_MARK_END, start + 1) if start >= 0 else -1
    if end < 0:
        return None
    path = os.path.realpath(text[start + len(SCREEN_MARK):end].strip())
    root = os.path.realpath(vision.SCREENS_DIR)
    if not path.startswith(root.rstrip(os.sep) + os.sep) or not os.path.isfile(path):
        return None
    return path


def _tool_content(tool, images=False, earlier=False):
    if tool["status"] == "error":
        return f"Error: {tool['error']}"
    result = tool["result"] or "(no output)"
    start = result.find(SCREEN_MARK) if tool.get("name") in IMAGE_TOOLS else -1
    if start >= 0:
        end = result.find(SCREEN_MARK_END, start + 1)
        if images and screen_image(tool):
            note = "(the image follows in the next message)"
        elif earlier:
            note = "(the image was seen in an earlier turn)"
        else:
            note = "(this model cannot see images)"
        result = result[:start] + note + (result[end + 1:] if end >= 0 else "")
    return result


# ---------- display helpers ----------
# Pure, so what each row says is unit tested rather than eyeballed in a 300 pt
# bubble. The view does measurement and drawing; these decide the words.

STATUS_MARK = {"pending": "·", "awaiting": "?", "running": "…",
               "ok": "✓", "error": "✗"}
LABELS = {"user": "You", "reply": "Ayra", "thinking": "···",
          "tool": "", "error": "!", "summary": "≡"}
THINKING_COLLAPSED_LINES = 1
TOOL_COLLAPSED_LINES = 3


def row_label(event):
    """The left gutter label for an event."""
    if event["kind"] == "tool":
        return STATUS_MARK.get(event["status"], "·")
    return LABELS.get(event["kind"], "")


def format_args(args, limit=60):
    """A tool's arguments on one line. The full value is in the expanded row;
    this is the glanceable version, so it is truncated per value rather than
    showing `{...}` and telling the reader nothing."""
    if not args:
        return ""
    parts = []
    for key, value in args.items():
        text = str(value).replace("\n", " ")
        if len(text) > limit:
            text = text[:limit] + "…"
        parts.append(f"{key}={text}")
    return ", ".join(parts)


def row_parts(event, expanded=False):
    """(head, detail) for one event.

    They are split because a tool's *call* and its *output* are different kinds
    of thing: the view draws the call at full strength and dims the output, so a
    glance separates "what it did" from "what came back". Rendering both at the
    same weight made a tool row read as one undifferentiated block.
    """
    kind = event["kind"]
    if kind == "tool":
        head = f"{event['name']}({format_args(event['args'])})"
        if event["status"] == "awaiting":
            return head, (consent_text(event) if event.get("consent")
                          else "waiting for you: Run or Skip")
        detail = event["error"] if event["status"] == "error" else event["result"]
        if detail and event["name"] in IMAGE_TOOLS:
            detail = detail.split(SCREEN_MARK, 1)[0].rstrip()   # the path line says it
        if not detail:
            return head, ""
        return head, _clip_lines(detail, expanded, TOOL_COLLAPSED_LINES)
    if kind == "thinking":
        return _clip_lines(event["text"], expanded, THINKING_COLLAPSED_LINES,
                           from_end=not event.get("done")), ""
    if kind == "summary":
        turns = event.get("turns") or 0
        head = f"earlier conversation summarised ({turns} turn{'s' if turns != 1 else ''})"
        return head, (event["text"] if expanded else "")
    return event["text"], ""


def row_body(event, expanded=False):
    """Both parts as one string — for tests and anything that does not care
    about the two-tone rendering."""
    head, detail = row_parts(event, expanded)
    return head + ("\n" + detail if detail else "")


def _clip_lines(text, expanded, keep, from_end=False):
    """Collapsed rows show `keep` lines. While a thinking block is still
    streaming the interesting line is the newest one, so that view takes the
    tail; a finished block reads from the top like anything else."""
    lines = (text or "").splitlines() or [""]
    if expanded or len(lines) <= keep:
        return "\n".join(lines)
    shown = lines[-keep:] if from_end else lines[:keep]
    hidden = len(lines) - keep
    return "\n".join(shown) + f"  … +{hidden} more"


def is_expandable(event):
    kind = event["kind"]
    if kind == "thinking":
        return len((event["text"] or "").splitlines()) > THINKING_COLLAPSED_LINES
    if kind == "tool":
        detail = event["error"] if event["status"] == "error" else event["result"]
        return len((detail or "").splitlines()) > TOOL_COLLAPSED_LINES
    if kind == "summary":
        return True
    return False
