#!/usr/bin/env python3
"""remember, forget, recall — agent tools for reading and updating memory.py."""
import memory as store
from tools import ToolError, register

TOOL_NAMES = ("remember", "forget", "recall")
NEWEST = 20


def _line(item):
    return f"#{item.id} {item.date or '—'} {item.text}" + (" (always)" if item.always else "")


@register("remember", danger="read",
          description=("Keep one durable fact in your long-term memory; it lasts across "
                       "conversations and restarts. One fact per call, a full sentence that "
                       "stands on its own. always=true for a standing preference that should "
                       "shape every conversation. Never secrets."),
          schema={"type": "object",
                  "properties": {"text": {"type": "string"},
                                 "always": {"type": "boolean"}},
                  "required": ["text"]})
def remember(text, always=False):
    try:
        item = store.add(text, always=bool(always))
    except store.MemoryStoreError as exc:
        raise ToolError(f"remember: {exc}")
    return f"Remembered #{item.id}: {item.text}" + (" (always)" if item.always else "")


@register("forget", danger="read",
          description="Forget one memory: its #id, or words that match only that memory.",
          schema={"type": "object", "properties": {"memory": {"type": "string"}},
                  "required": ["memory"]})
def forget(memory):
    try:
        item = store.remove(memory)
    except store.MemoryStoreError as exc:
        raise ToolError(f"forget: {exc}")
    return f"Forgot #{item.id}: {item.text}"


@register("recall", danger="read",
          description=("Search your long-term memory. Without a query: the newest memories "
                       "and how many there are."),
          schema={"type": "object",
                  "properties": {"query": {"type": "string"},
                                 "limit": {"type": "integer", "minimum": 1, "maximum": 50}}})
def recall(query="", limit=10):
    try:
        limit = max(1, min(int(limit or 10), 50))
    except (TypeError, ValueError):
        limit = 10
    try:
        if str(query or "").strip():
            found = store.search(query, limit=limit)
            if not found:
                return f"Nothing in memory matches {query!r}."
            return "\n".join(map(_line, found))
        everything = store.load()
    except store.MemoryStoreError as exc:
        raise ToolError(f"recall: {exc}")
    if not everything:
        return "Memory is empty."
    newest = everything[-NEWEST:][::-1]
    return (f"{len(everything)} memories; the newest {len(newest)}:\n"
            + "\n".join(map(_line, newest)))
