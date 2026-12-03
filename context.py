#!/usr/bin/env python3
"""Keeping a conversation inside the model's window.

transcript.to_messages() replays everything, every round. That is fine for a
few turns and wrong for an agent: the local fallback has a 16K window of which
the tool list takes about 2K, and even a 1M-token window is paid for per token.

Pure functions over message lists and transcript rows: no network, no AppKit.
agent_runner decides when to call them and owns the model call that writes a
summary.
"""
import json

from transcript import NOT_REPLAYED

CHARS_PER_TOKEN = 3.0            # German text and JSON run denser than English prose
MESSAGE_OVERHEAD_TOKENS = 6
IMAGE_TOKENS = 1024          # DeepSeek's ceiling for one image
HOSTED_CONTEXT_TOKENS = 120000
LOCAL_CONTEXT_TOKENS = 16384
REPLY_RESERVE_TOKENS = 2048
COMPACT_AT = 0.85
KEEP_TURNS = 4
SUMMARY_CLIP_CHARS = 600
SUMMARY_INPUT_CHARS = 60000
MIN_TOOL_RESULT_CHARS = 600
OMITTED = "Earlier conversation omitted to fit the model's context ({turns} turns)."
SUMMARY_SYSTEM = (
    "You compress a conversation between the user and their assistant Ayra so the assistant "
    "can continue it. Write at most 300 words. Keep: what the user wants, decisions made, "
    "facts established, exact file paths, commands, names and numbers, and anything still "
    "unfinished. Leave out pleasantries and the wording of tool output. Write in the "
    "language the user uses.")


def estimate_tokens(messages, tool_schemas=None, system_prompt=""):
    """A deliberately pessimistic token count: characters / 3, plus a little
    per message for the role and separators."""
    chars = len(system_prompt or "")
    if tool_schemas:
        chars += len(json.dumps(tool_schemas))
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if part.get("type") == "image_url":
                    chars += IMAGE_TOKENS * CHARS_PER_TOKEN
                else:
                    chars += len(part.get("text") or "")
        chars += len(message.get("reasoning_content") or "")
        if message.get("tool_calls"):
            chars += len(json.dumps(message["tool_calls"]))
    return int(chars / CHARS_PER_TOKEN) + MESSAGE_OVERHEAD_TOKENS * len(messages)


def budget_tokens(provider, settings):
    """How many prompt tokens the next request may carry."""
    if provider == "ollama":
        window = int(settings.get("local_num_ctx") or LOCAL_CONTEXT_TOKENS)
        return max(1024, window - REPLY_RESERVE_TOKENS)
    return int(settings.get("context_tokens") or HOSTED_CONTEXT_TOKENS)


def turn_starts(events):
    """Indexes of the user rows that open a replayed turn, after the newest summary."""
    start = 0
    for index, event in enumerate(events):
        if event["kind"] == "summary":
            start = index + 1
    return [index for index in range(start, len(events))
            if events[index]["kind"] == "user"
            and events[index].get("owner") not in NOT_REPLAYED]


def compaction_cut(events, keep_turns=KEEP_TURNS):
    """(index, turns): where a summary row goes so that the last `keep_turns`
    turns stay verbatim, and how many turns it replaces. None when nothing
    older is left to fold away."""
    starts = turn_starts(events)
    keep = max(1, int(keep_turns))
    if len(starts) <= keep:
        return None
    return starts[-keep], len(starts) - keep


def render_for_summary(events, start, end, max_chars=SUMMARY_INPUT_CHARS):
    """Rows events[start:end] as plain text for the summariser. Tool output is
    clipped — the summary needs what happened, not the bytes."""
    lines = []
    for event in events[start:end]:
        if event.get("owner") in NOT_REPLAYED:
            continue
        kind = event["kind"]
        if kind == "summary":
            lines.append(f"Earlier summary: {event['text']}")
        elif kind == "user":
            lines.append(f"User: {event['text']}")
        elif kind == "reply" and event["text"].strip():
            lines.append(f"Ayra: {event['text']}")
        elif kind == "tool":
            outcome = event["error"] if event["status"] == "error" else event["result"]
            lines.append(f"Tool {event['name']}({event.get('arguments') or ''}) -> "
                         f"{_clip(outcome or '', SUMMARY_CLIP_CHARS)}")
    return _clip("\n".join(lines), max_chars)


def summary_request(rendered):
    return [{"role": "user", "content": "Conversation so far:\n\n" + rendered}]


def clip_tool_results(messages, budget_tokens_left):
    """Copies of `messages` whose tool results fit `budget_tokens_left` between
    them. Only reached when the turns that must stay verbatim are still too
    large — typically one enormous tool output on a small local window."""
    count = sum(1 for message in messages if message.get("role") == "tool")
    if not count:
        return list(messages)
    share = max(MIN_TOOL_RESULT_CHARS, int(budget_tokens_left * CHARS_PER_TOKEN / count))
    out = []
    for message in messages:
        if message.get("role") == "tool" and len(message.get("content") or "") > share:
            message = dict(message, content=_clip(message["content"], share))
        out.append(message)
    return out


def _clip(text, limit):
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return (f"{text[:head]}\n… [{len(text) - limit} characters dropped] …\n"
            f"{text[-(limit - head):]}")
