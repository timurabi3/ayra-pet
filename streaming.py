#!/usr/bin/env python3
"""Streaming response parsers for Ayra Pet's chat and tool-calling loop.

Each parser transforms raw response chunks into typed event tuples:

    ("thinking",  str)   reasoning tokens — display only
    ("text",      str)   reply tokens
    ("tool_call", dict)  completed tool call {id, name, args, arguments, parse_error}
    ("usage",     dict)  token usage counters
    ("error",     str)   provider error mid-stream
    ("truncated", str)   stopped by token limit
    ("done",      None)  stream finished
"""
import json


def _iter_lines(chunks):
    """Yield complete UTF-8 lines across arbitrary chunk boundaries."""
    buffer = b""
    for chunk in chunks:
        if not chunk:
            continue
        buffer += chunk
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            yield line.decode("utf-8", "replace").rstrip("\r")
    if buffer:
        yield buffer.decode("utf-8", "replace").rstrip("\r")


def _finish_call(slot, index):
    raw = slot.get("arguments") or ""
    parse_error = ""
    args = {}
    if raw.strip():
        try:
            parsed = json.loads(raw)
            args = parsed if isinstance(parsed, dict) else {}
            if not isinstance(parsed, dict):
                parse_error = f"arguments were not a JSON object: {raw[:120]}"
        except (TypeError, ValueError):
            parse_error = f"arguments were not valid JSON: {raw[:120]}"
    return {"id": slot.get("id") or f"call_{index}",
            "name": slot.get("name") or "",
            "args": args, "arguments": raw or "{}", "parse_error": parse_error}


def _usage(prompt, completion, reasoning=0, cached=0):
    return {"prompt_tokens": int(prompt or 0), "completion_tokens": int(completion or 0),
            "reasoning_tokens": int(reasoning or 0), "cached_tokens": int(cached or 0)}


def iter_openai(chunks):
    """OpenAI-style SSE parser — OpenAI, DeepSeek, GLM, OpenRouter."""
    pending = {}
    cut_off = False
    usage = None
    for line in _iter_lines(chunks):
        line = line.strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if payload == "[DONE]":
            break
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and data.get("error"):
            error = data["error"]
            yield ("error", str(error.get("message") if isinstance(error, dict) else error))
            continue
        if isinstance(data.get("usage"), dict):
            raw = data["usage"]
            cached = [n for n in (raw.get("prompt_cache_hit_tokens"),
                                  (raw.get("prompt_tokens_details") or {}).get("cached_tokens"))
                      if isinstance(n, int)]
            usage = _usage(raw.get("prompt_tokens"), raw.get("completion_tokens"),
                           (raw.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                           min(cached, default=0))
        choices = data.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        if choices[0].get("finish_reason") == "length":
            cut_off = True

        thinking = delta.get("reasoning_content") or delta.get("reasoning")
        if thinking:
            yield ("thinking", thinking)
        content = delta.get("content")
        if content:
            yield ("text", content)

        for call in delta.get("tool_calls") or []:
            index = call.get("index", 0)
            slot = pending.setdefault(index, {"id": "", "name": "", "arguments": ""})
            if call.get("id"):
                slot["id"] = call["id"]
            function = call.get("function") or {}
            if function.get("name"):
                slot["name"] = function["name"]
            if function.get("arguments"):
                slot["arguments"] += function["arguments"]

    for index in sorted(pending):
        yield ("tool_call", _finish_call(pending[index], index))
    if usage is not None:
        yield ("usage", usage)
    if cut_off:
        yield ("truncated", "length")
    yield ("done", None)


def iter_anthropic(chunks):
    """Anthropic Messages API SSE parser."""
    blocks = {}
    pending_calls = {}
    cut_off = False
    usage_counts = {"prompt": 0, "completion": 0, "cached": 0}
    for line in _iter_lines(chunks):
        line = line.strip()
        if not line or line.startswith(":") or line.startswith("event:"):
            continue
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if not payload:
            continue
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        kind = data.get("type")
        if kind == "error":
            err = data.get("error") or {}
            yield ("error", str(err.get("message") if isinstance(err, dict) else err))
            continue
        if kind == "message_start":
            u = (data.get("message") or {}).get("usage") or {}
            usage_counts["prompt"] = int(u.get("input_tokens") or 0)
            usage_counts["cached"] = int(u.get("cache_read_input_tokens") or 0)
        elif kind == "content_block_start":
            idx = int(data.get("index") or 0)
            block = data.get("content_block") or {}
            btype = block.get("type")
            blocks[idx] = btype
            if btype == "tool_use":
                pending_calls[idx] = {
                    "id": block.get("id") or f"call_{idx}",
                    "name": block.get("name") or "",
                    "arguments": "",
                }
        elif kind == "content_block_delta":
            idx = int(data.get("index") or 0)
            delta = data.get("delta") or {}
            dtype = delta.get("type")
            if dtype == "text_delta" and delta.get("text"):
                yield ("text", delta["text"])
            elif dtype == "thinking_delta" and delta.get("thinking"):
                yield ("thinking", delta["thinking"])
            elif dtype == "input_json_delta" and idx in pending_calls:
                pending_calls[idx]["arguments"] += delta.get("partial_json") or ""
        elif kind == "message_delta":
            delta = data.get("delta") or {}
            if delta.get("stop_reason") == "max_tokens":
                cut_off = True
            u = data.get("usage") or {}
            if u.get("output_tokens") is not None:
                usage_counts["completion"] = int(u["output_tokens"])
        elif kind == "message_stop":
            break

    for idx in sorted(pending_calls):
        yield ("tool_call", _finish_call(pending_calls[idx], idx))
    if any(usage_counts.values()):
        yield ("usage", _usage(usage_counts["prompt"], usage_counts["completion"],
                               cached=usage_counts["cached"]))
    if cut_off:
        yield ("truncated", "length")
    yield ("done", None)


def iter_gemini(chunks):
    """Google Gemini `:streamGenerateContent?alt=sse` parser."""
    counter = 0
    cut_off = False
    usage = None
    for line in _iter_lines(chunks):
        line = line.strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if data.get("error"):
            err = data["error"]
            yield ("error", str(err.get("message") if isinstance(err, dict) else err))
            continue
        u = data.get("usageMetadata")
        if isinstance(u, dict):
            usage = _usage(
                u.get("promptTokenCount"),
                u.get("candidatesTokenCount"),
                u.get("thoughtsTokenCount"),
                u.get("cachedContentTokenCount"),
            )
        candidates = data.get("candidates") or []
        if not candidates:
            continue
        candidate = candidates[0]
        if candidate.get("finishReason") == "MAX_TOKENS":
            cut_off = True
        parts = (candidate.get("content") or {}).get("parts") or []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("thought") and part.get("text"):
                yield ("thinking", part["text"])
            elif part.get("text"):
                yield ("text", part["text"])
            fn = part.get("functionCall")
            if isinstance(fn, dict):
                counter += 1
                args = fn.get("args") if isinstance(fn.get("args"), dict) else {}
                yield ("tool_call", {
                    "id": f"gemini_{counter}",
                    "name": str(fn.get("name") or ""),
                    "args": args,
                    "arguments": json.dumps(args),
                    "parse_error": "",
                })
    if usage is not None:
        yield ("usage", usage)
    if cut_off:
        yield ("truncated", "length")
    yield ("done", None)


def iter_ollama(chunks):
    """Ollama NDJSON parser."""
    counter = 0
    for line in _iter_lines(chunks):
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if data.get("error"):
            yield ("error", str(data["error"]))
            continue

        message = data.get("message") or {}
        thinking = message.get("thinking")
        if thinking:
            yield ("thinking", thinking)
        content = message.get("content")
        if content:
            yield ("text", content)

        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            args = function.get("arguments")
            parse_error = ""
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (TypeError, ValueError):
                    parse_error = f"arguments were not valid JSON: {args[:120]}"
                    args = {}
            if not isinstance(args, dict):
                args = {}
            counter += 1
            yield ("tool_call", {
                "id": call.get("id") or f"ollama_{counter}",
                "name": function.get("name") or "",
                "args": args, "arguments": json.dumps(args),
                "parse_error": parse_error,
            })

        if data.get("done"):
            if data.get("prompt_eval_count") is not None:
                yield ("usage", _usage(data.get("prompt_eval_count"), data.get("eval_count")))
            if data.get("done_reason") == "length":
                yield ("truncated", "length")
            break
    yield ("done", None)


PARSERS = {
    "anthropic": iter_anthropic,
    "openai": iter_openai,
    "gemini": iter_gemini,
    "deepseek": iter_openai,
    "glm": iter_openai,
    "openrouter": iter_openai,
    "custom": iter_openai,
    "ollama": iter_ollama,
}


def supports_streaming(provider_id):
    return provider_id in PARSERS


def parser_for(provider_id):
    return PARSERS.get(provider_id)
