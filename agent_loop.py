#!/usr/bin/env python3
"""The agent cycle: ask the model, run what it asks for, ask again.

    send(messages) -> stream of (kind, payload) events
      -> thinking/reply deltas go straight into the transcript
      -> tool calls are permission-gated, executed, and their results appended
      -> repeat until the model answers with text instead of a tool call

Everything external is injected — `send`, `run_tool`, `danger_of`, `ask` — so
tests drive the whole cycle with fakes and this module stays free of network,
subprocess and AppKit. It runs on the pet's existing background chat thread;
`on_change` is how it tells the main thread to repaint.
"""
import permissions


def run_turn(transcript, send, *, run_tool, danger_of, mode="auto", ask=None,
             on_change=None, max_iterations=None, is_cancelled=None, messages_for=None,
             allowed=None):
    """Drive one user turn to completion, mutating `transcript` as it goes.

    `max_iterations` defaults to None = no cap: a turn only ends when the model
    answers with text, every round fails closed, or `is_cancelled` fires.
    `messages_for` returns the messages of the next request; by default that is
    the whole transcript, agent_runner passes a version fitted to the window.
    """
    changed = on_change or (lambda: None)
    cancelled = is_cancelled or (lambda: False)
    build = messages_for or transcript.to_messages
    rounds = 0

    while max_iterations is None or rounds < max_iterations:
        if cancelled():
            transcript.add_error("Cancelled.")
            changed()
            return

        calls, answered, cut_off = _consume_stream(transcript, send, changed, cancelled,
                                                   build)
        transcript.finish("thinking")
        transcript.finish("reply")
        changed()

        if cancelled():
            transcript.add_error("Cancelled.")
            changed()
            return
        if not calls:
            # No tool call ends the turn, but "no tool call" is not the same as
            # "answered": a round cut off by the length limit, or one that wrote
            # nothing, is said out loud. Silence looks like still running.
            note = _unanswered_note(transcript, answered, cut_off)
            if note:
                transcript.add_error(note)
                changed()
            return

        for call in calls:
            _handle_call(transcript, call, run_tool=run_tool, danger_of=danger_of,
                         mode=mode, ask=ask, changed=changed, allowed=allowed)
            if cancelled():
                break
        rounds += 1

    # Only reachable with a finite cap: the model asked for tools every round
    # without ever answering.
    transcript.add_error(
        f"Stopped after {max_iterations} tool rounds — the model kept going "
        f"without answering.")
    changed()


def _consume_stream(transcript, send, changed, cancelled, build):
    """Pour one model response into the transcript.

    Returns (tool calls, whether any reply text arrived, whether the provider
    cut the response off at its length limit).
    """
    calls = []
    answered = cut_off = False
    for kind, payload in send(build()):
        if cancelled():
            break
        if kind == "thinking":
            transcript.append_delta("thinking", payload)
            changed()
        elif kind == "text":
            transcript.append_delta("reply", payload)
            answered = answered or bool(str(payload).strip())
            changed()
        elif kind == "tool_call":
            calls.append(payload)
        elif kind == "error":
            transcript.add_error(payload)
            changed()
        elif kind == "truncated":
            cut_off = True
        # "done" needs nothing — the stream ending is the signal
    return calls, answered, cut_off


def _unanswered_note(transcript, answered, cut_off):
    """Return a status note when a round ends without a tool call or reply."""
    if cut_off:
        if answered:
            return "Cut off by the model's length limit — the answer above is incomplete."
        return ("Stopped by the model's length limit while it was still thinking, "
                "so no answer was written.")
    if answered:
        return None
    last = transcript.events[-1] if transcript.events else None
    if last is not None and last["kind"] == "error":
        return None                      # the provider already said what went wrong
    return "The model ended its turn without writing an answer."


NOT_IN_NORMAL_MODE = "Refused: Normal mode has no tools — switch to Agent mode"


def _handle_call(transcript, call, *, run_tool, danger_of, mode, ask, changed,
                 allowed=None):
    call_id = call.get("id") or "call"
    name = call.get("name") or ""
    args = call.get("args") or {}
    transcript.add_tool(call_id, name, args, call.get("arguments"))
    changed()

    # Arguments the model produced but never closed. Reported, never executed —
    # running a half-parsed command is exactly the wrong recovery.
    if call.get("parse_error"):
        transcript.update_tool(call_id, status="error", error=call["parse_error"])
        changed()
        return

    # A name the turn never offered is refused, never run — a model may call
    # a tool from an earlier Agent-mode turn it still sees (2026-11-18).
    if allowed is not None and name not in allowed:
        transcript.update_tool(call_id, status="error", error=NOT_IN_NORMAL_MODE)
        changed()
        return

    grants = getattr(transcript, "grants", None)
    decision = permissions.decide(mode, danger_of(name), name, args,
                                  grants=grants if grants is not None else ())
    if decision.action == "deny":
        transcript.update_tool(call_id, status="error",
                               error=f"Refused: {decision.reason}")
        changed()
        return
    if decision.action == "ask":
        if decision.grant:
            transcript.events[-1]["consent"] = decision.grant   # the row says what Run grants
            transcript.events[-1]["consent_reason"] = decision.reason
        transcript.update_tool(call_id, status="awaiting")
        changed()
        if not (ask and ask(transcript.events[-1])):
            transcript.update_tool(call_id, status="error", error="Skipped by user")
            changed()
            return
        if decision.grant and grants is not None:
            grants.add(decision.grant)

    transcript.update_tool(call_id, status="running")
    changed()
    permissions.set_call_grants(grants)          # delegate_cursors hands app grants on
    try:
        result = run_tool(name, args)
    except Exception as exc:                     # any tool failure is model-visible
        transcript.update_tool(call_id, status="error", error=str(exc))
    else:
        transcript.update_tool(call_id, status="ok",
                               result="" if result is None else str(result))
    changed()
