#!/usr/bin/env python3
"""Model providers for Ayra Pet's chat and agent loop.

Supports Anthropic, OpenAI, Google Gemini, DeepSeek, OpenRouter, GLM (Z.ai),
and local Ollama, with macOS Keychain secret storage and host-pinned SSRF checks.
"""
import http.client
import json
import re
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request

import streaming

KEYCHAIN_SERVICE = "ayra-pet-mac"

PROVIDERS = [
    {"id": "anthropic",  "label": "Anthropic",      "needs_key": True,  "default_model": "claude-sonnet-4-5"},
    {"id": "openai",     "label": "OpenAI",         "needs_key": True,  "default_model": "gpt-4.1"},
    {"id": "gemini",     "label": "Google Gemini",  "needs_key": True,  "default_model": "gemini-2.5-pro"},
    {"id": "deepseek",   "label": "DeepSeek",       "needs_key": True,  "default_model": "deepseek-chat"},
    {"id": "openrouter", "label": "OpenRouter",     "needs_key": True,  "default_model": "anthropic/claude-sonnet-4.5"},
    {"id": "glm",        "label": "GLM (Z.ai)",     "needs_key": True,  "default_model": "glm-4.5"},
    {"id": "custom",     "label": "Custom (OpenAI-compatible)", "needs_key": False, "default_model": "gpt-4o-mini"},
    {"id": "ollama",     "label": "Ollama (local)", "needs_key": False, "default_model": "qwen2.5:7b"},
]
PROVIDER_IDS = [p["id"] for p in PROVIDERS]


def provider_by_id(provider_id):
    for p in PROVIDERS:
        if p["id"] == provider_id:
            return p
    return PROVIDERS[0]


def needs_key(provider_id):
    return provider_by_id(provider_id)["needs_key"]


# ---------- content & tool conversion helpers ----------

def _parse_data_url(url):
    """Return (media_type, base64_data) from a data URI, or None."""
    text = str(url or "")
    if not text.startswith("data:") or ";base64," not in text:
        return None
    header, _, b64 = text.partition(";base64,")
    media_type = header[len("data:"):].strip() or "image/png"
    return media_type, b64


def _parse_json_object(raw):
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _sanitize_gemini_schema(node):
    """Return a clean JSON schema subset compatible with Gemini function declarations."""
    if not isinstance(node, dict):
        return node
    allowed = {"type", "description", "properties", "required", "enum", "items",
               "minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength"}
    out = {}
    for key, value in node.items():
        if key not in allowed:
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {k: _sanitize_gemini_schema(v) for k, v in value.items()}
        elif key == "items" and isinstance(value, dict):
            out[key] = _sanitize_gemini_schema(value)
        else:
            out[key] = value
    return out


# ---------- request / response adapters ----------

def _anthropic_parts(content):
    """Convert OpenAI user/assistant content (str or list) to Anthropic content blocks."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            text = str(part.get("text") or "")
            if text:
                blocks.append({"type": "text", "text": text})
        elif kind == "image_url":
            url = (part.get("image_url") or {}).get("url") or ""
            parsed = _parse_data_url(url)
            if parsed is not None:
                media_type, b64 = parsed
                blocks.append({
                    "type": "image",
                    "source": {"type": "base64", "media_type": media_type, "data": b64},
                })
    return blocks


def _anthropic_messages(messages):
    """Convert OpenAI-style conversation history to Anthropic's alternating format."""
    out = []
    for msg in messages or []:
        role = msg.get("role")
        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": str(msg.get("tool_call_id") or ""),
                "content": str(msg.get("content") or ""),
            }
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        if role == "user":
            blocks = _anthropic_parts(msg.get("content"))
            if not blocks:
                blocks = [{"type": "text", "text": ""}]
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": "user", "content": blocks})
            continue
        if role == "assistant":
            blocks = _anthropic_parts(msg.get("content") or "")
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                blocks.append({
                    "type": "tool_use",
                    "id": str(call.get("id") or ""),
                    "name": str(fn.get("name") or ""),
                    "input": _parse_json_object(fn.get("arguments")),
                })
            if blocks:
                out.append({"role": "assistant", "content": blocks})
    return out


def _build_anthropic(cfg, api_key, messages):
    url = "https://api.anthropic.com/v1/messages"
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01",
               "content-type": "application/json"}
    body = {"model": cfg.get("model_name") or provider_by_id("anthropic")["default_model"],
            "max_tokens": int(cfg.get("max_tokens", 1024)),
            "temperature": float(cfg.get("temperature", 0.7)),
            "system": cfg.get("system_prompt", ""),
            "messages": _anthropic_messages(messages)}
    effort = str(cfg.get("reasoning_effort") or "").strip().lower()
    if (effort in ("medium", "high", "max")
            and str(body["model"]).lower().startswith(("claude-3-7", "claude-sonnet-4", "claude-opus-4", "claude-4"))
            and not any(m.get("tool_calls") for m in (messages or ()))):
        budget = {"medium": 2048, "high": 4096, "max": 8192}[effort]
        body["thinking"] = {"type": "enabled", "budget_tokens": budget}
        body["max_tokens"] = max(int(body["max_tokens"]), budget + 1024)
        body.pop("temperature", None)
    return url, headers, json.dumps(body).encode("utf-8")


def _parse_anthropic(raw):
    data = json.loads(raw)
    parts = data.get("content") or []
    return "".join(p.get("text", "") for p in parts
                   if isinstance(p, dict) and p.get("type") == "text").strip()


def _build_openai_style(base_url, cfg, api_key, messages):
    headers = {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}
    full_messages = list(messages or [])
    if cfg.get("system_prompt"):
        full_messages = [{"role": "system", "content": cfg["system_prompt"]}] + full_messages
    body = {"model": cfg.get("model_name") or "",
            "messages": full_messages,
            "temperature": float(cfg.get("temperature", 0.7)),
            "max_tokens": int(cfg.get("max_tokens", 1024)),
            "top_p": float(cfg.get("top_p", 1.0))}
    return base_url, headers, json.dumps(body).encode("utf-8")


def _parse_openai_style(raw):
    data = json.loads(raw)
    choices = data.get("choices") or []
    if not choices:
        return ""
    return (choices[0].get("message", {}).get("content") or "").strip()


def _build_openai(cfg, api_key, messages):
    url, headers, body = _build_openai_style(
        "https://api.openai.com/v1/chat/completions", cfg, api_key, messages)
    data = json.loads(body)
    data["model"] = data["model"] or provider_by_id("openai")["default_model"]
    effort = str(cfg.get("reasoning_effort") or "").strip().lower()
    if effort in ("low", "medium", "high", "max") and str(data["model"]).lower().startswith(("o1", "o3", "o4", "gpt-5")):
        data["reasoning_effort"] = "high" if effort == "max" else effort
    return url, headers, json.dumps(data).encode("utf-8")


def _build_deepseek(cfg, api_key, messages):
    url, headers, body = _build_openai_style(
        "https://api.deepseek.com/chat/completions", cfg, api_key, messages)
    data = json.loads(body)
    data["model"] = data["model"] or provider_by_id("deepseek")["default_model"]
    if cfg.get("thinking") in ("enabled", "disabled"):
        data["thinking"] = {"type": cfg["thinking"]}
    effort = str(cfg.get("reasoning_effort") or "").strip().lower()
    if effort in ("low", "medium", "high", "max"):
        data["reasoning_effort"] = "high" if effort == "medium" else effort
    return url, headers, json.dumps(data).encode("utf-8")


def _build_openrouter(cfg, api_key, messages):
    url, headers, body = _build_openai_style(
        "https://openrouter.ai/api/v1/chat/completions", cfg, api_key, messages)
    data = json.loads(body)
    data["model"] = data["model"] or provider_by_id("openrouter")["default_model"]
    effort = str(cfg.get("reasoning_effort") or "").strip().lower()
    if effort in ("low", "medium", "high", "max"):
        data["reasoning"] = {"effort": "high" if effort == "max" else effort}
    return url, headers, json.dumps(data).encode("utf-8")


GLM_URL = "https://api.z.ai/api/paas/v4/chat/completions"


def _build_glm(cfg, api_key, messages):
    url, headers, body = _build_openai_style(GLM_URL, cfg, api_key, messages)
    data = json.loads(body)
    data["model"] = data["model"] or provider_by_id("glm")["default_model"]
    if cfg.get("reasoning_effort") in ("low", "medium", "high", "max"):
        data["reasoning_effort"] = cfg["reasoning_effort"]
    return url, headers, json.dumps(data).encode("utf-8")


DEFAULT_CUSTOM_BASE_URL = "http://localhost:1234/v1"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def normalize_custom_url(raw):
    """Normalize an OpenAI-compatible base URL into a `/chat/completions` endpoint."""
    text = str(raw or "").strip().rstrip("/")
    if not text:
        text = DEFAULT_CUSTOM_BASE_URL
    if text.endswith("/chat/completions"):
        return text
    if text.endswith("/v1"):
        return f"{text}/chat/completions"
    return f"{text}/v1/chat/completions"


def normalize_ollama_url(raw):
    """Normalize an Ollama base URL into its `/api/chat` endpoint."""
    text = str(raw or "").strip().rstrip("/")
    if not text:
        text = DEFAULT_OLLAMA_BASE_URL
    if text.endswith("/api/chat"):
        return text
    return f"{text}/api/chat"


def _build_custom(cfg, api_key, messages):
    endpoint = normalize_custom_url(cfg.get("base_url"))
    url, headers, body = _build_openai_style(endpoint, cfg, api_key, messages)
    if not str(api_key or "").strip():
        headers.pop("Authorization", None)
    data = json.loads(body)
    data["model"] = data["model"] or provider_by_id("custom")["default_model"]
    return url, headers, json.dumps(data).encode("utf-8")


# Default num_ctx avoids over-allocating KV cache on consumer Macs.
OLLAMA_DEFAULT_NUM_CTX = 4096


def _ollama_messages(messages):
    """Convert OpenAI string `tool_calls[].function.arguments` into dicts for Ollama."""
    converted = []
    for message in messages:
        calls = message.get("tool_calls")
        if not calls:
            converted.append(message)
            continue
        copy = dict(message)
        copy["tool_calls"] = []
        for call in calls:
            call_copy = dict(call)
            function = dict(call.get("function") or {})
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                function["arguments"] = _parse_json_object(arguments)
            call_copy["function"] = function
            copy["tool_calls"].append(call_copy)
        converted.append(copy)
    return converted


def _build_ollama(cfg, api_key, messages):
    raw_base = cfg.get("ollama_url") or cfg.get("base_url")
    url = normalize_ollama_url(raw_base)
    headers = {"content-type": "application/json"}
    full_messages = _ollama_messages(messages)
    if cfg.get("system_prompt"):
        full_messages = [{"role": "system", "content": cfg["system_prompt"]}] + full_messages
    body = {"model": cfg.get("model_name") or provider_by_id("ollama")["default_model"],
            "messages": full_messages,
            "stream": False,
            "shift": False,
            "options": {
                "temperature": float(cfg.get("temperature", 0.7)),
                "top_p": float(cfg.get("top_p", 1.0)),
                "num_predict": int(cfg.get("max_tokens", 1024)),
                "num_ctx": int(cfg.get("num_ctx") or OLLAMA_DEFAULT_NUM_CTX),
            }}
    effort = str(cfg.get("reasoning_effort") or "").strip().lower()
    if effort in ("low", "medium", "high", "max") and any(
        k in str(body["model"]).lower() for k in ("qwen3", "deepseek-r1", "qwq", "gpt-oss")
    ):
        body["think"] = effort != "low"
    return url, headers, json.dumps(body).encode("utf-8")


def _parse_ollama(raw):
    data = json.loads(raw)
    return (data.get("message", {}).get("content") or "").strip()


def _gemini_parts(content):
    if isinstance(content, str):
        return [{"text": content}] if content else []
    parts = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            text = str(part.get("text") or "")
            if text:
                parts.append({"text": text})
        elif kind == "image_url":
            url = (part.get("image_url") or {}).get("url") or ""
            parsed = _parse_data_url(url)
            if parsed is not None:
                media_type, b64 = parsed
                parts.append({"inlineData": {"mimeType": media_type, "data": b64}})
    return parts


def _gemini_contents(messages):
    """Convert OpenAI-style messages to Gemini `contents` (supports tools & images)."""
    contents = []
    call_names = {}
    for msg in messages or []:
        role = msg.get("role")
        if role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            fn_name = call_names.get(call_id, "tool")
            part = {
                "functionResponse": {
                    "name": fn_name,
                    "response": {"result": str(msg.get("content") or "")},
                }
            }
            if contents and contents[-1]["role"] == "user":
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})
            continue
        if role == "user":
            parts = _gemini_parts(msg.get("content")) or [{"text": ""}]
            if contents and contents[-1]["role"] == "user":
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": "user", "parts": parts})
            continue
        if role == "assistant":
            parts = _gemini_parts(msg.get("content") or "")
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                call_id = str(call.get("id") or "")
                fn_name = str(fn.get("name") or "")
                if call_id and fn_name:
                    call_names[call_id] = fn_name
                parts.append({
                    "functionCall": {
                        "name": fn_name,
                        "args": _parse_json_object(fn.get("arguments")),
                    }
                })
            if parts:
                contents.append({"role": "model", "parts": parts})
    return contents


def _build_gemini(cfg, api_key, messages):
    model = cfg.get("model_name") or provider_by_id("gemini")["default_model"]
    if not model or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-/" for c in model):
        raise ValueError(f"unsafe model name: {model!r}")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"content-type": "application/json", "x-goog-api-key": api_key}
    body = {"contents": _gemini_contents(messages),
            "generationConfig": {"temperature": float(cfg.get("temperature", 0.7)),
                                  "maxOutputTokens": int(cfg.get("max_tokens", 1024)),
                                  "topP": float(cfg.get("top_p", 1.0))}}
    effort = str(cfg.get("reasoning_effort") or "").strip().lower()
    if effort in ("low", "medium", "high", "max") and model.lower().startswith(("gemini-2.5", "gemini-3")):
        body["generationConfig"]["thinkingConfig"] = {
            "thinkingBudget": {"low": 1024, "medium": 4096, "high": 8192, "max": 16384}[effort]
        }
    if cfg.get("system_prompt"):
        body["systemInstruction"] = {"parts": [{"text": cfg["system_prompt"]}]}
    return url, headers, json.dumps(body).encode("utf-8")


def _parse_gemini(raw):
    data = json.loads(raw)
    candidates = data.get("candidates") or []
    if not candidates:
        return ""
    parts = candidates[0].get("content", {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()


_ADAPTERS = {
    "anthropic":  (_build_anthropic, _parse_anthropic),
    "openai":     (_build_openai, _parse_openai_style),
    "deepseek":   (_build_deepseek, _parse_openai_style),
    "glm":        (_build_glm, _parse_openai_style),
    "openrouter": (_build_openrouter, _parse_openai_style),
    "custom":     (_build_custom, _parse_openai_style),
    "ollama":     (_build_ollama, _parse_ollama),
    "gemini":     (_build_gemini, _parse_gemini),
}


def build_request(provider_id, cfg, api_key, messages):
    builder, _ = _ADAPTERS[provider_id]
    return builder(cfg, api_key, messages)


def parse_response(provider_id, raw_bytes):
    _, parser = _ADAPTERS[provider_id]
    return parser(raw_bytes)


# ---------- Keychain ----------

def save_key(provider_id, api_key):
    """Store or update the API key in macOS Keychain."""
    subprocess.run(
        ["/usr/bin/security", "add-generic-password", "-a", provider_id,
         "-s", KEYCHAIN_SERVICE, "-w", api_key, "-U"],
        check=True, capture_output=True, text=True)


def key_for_editing(provider_id):
    """Distinguish a missing item from a failed read in the Model window."""
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-a", provider_id,
             "-s", KEYCHAIN_SERVICE, "-w"],
            check=True, capture_output=True, text=True)
        return result.stdout.strip()
    except subprocess.CalledProcessError as exc:
        # errSecItemNotFound (-25300) as an eight-bit process exit status.
        return "" if exc.returncode == (-25300 & 255) else None
    except (OSError, UnicodeError):
        return None


def load_key(provider_id):
    """Non-interactive callers treat an unavailable key as absent."""
    return key_for_editing(provider_id) or ""


def delete_key(provider_id):
    """Only acknowledge a deletion after Keychain confirms it."""
    subprocess.run(
        ["/usr/bin/security", "delete-generic-password", "-a", provider_id,
         "-s", KEYCHAIN_SERVICE],
        check=True, capture_output=True, text=True)


def resolve_key(provider_id, api_key):
    """Return `api_key` directly (consumer keys come only from Keychain/session)."""
    return api_key


# ---------- SSRF-guarded HTTP dispatch ----------

PROVIDER_HOSTS = {
    "anthropic":  "api.anthropic.com",
    "openai":     "api.openai.com",
    "gemini":     "generativelanguage.googleapis.com",
    "deepseek":   "api.deepseek.com",
    "glm":        "api.z.ai",
    "openrouter": "openrouter.ai",
    "ollama":     "localhost",
}
LOOPBACK_PROVIDERS = frozenset({"ollama"})
RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def _retryable(provider_id, code, detail):
    return code in RETRYABLE_STATUS


class ChatError(Exception):
    """Raised by send_chat/stream_chat on failure; shown directly in chat."""

    def __init__(self, message, status=None, retryable=False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


def _assert_public_addrs(host):
    import ipaddress
    import socket
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        raise ChatError(f"Could not resolve {host}: {exc}")
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        if addr.is_private or addr.is_loopback or addr.is_link_local \
                or addr.is_reserved or addr.is_multicast or addr.is_unspecified:
            raise ChatError(f"Refused non-public address for {host}: {addr}")


def _check_url(provider_id, url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ChatError(f"Refused non-http(s) URL: {parts.scheme!r}")
    if provider_id == "ollama":
        if parts.hostname not in _LOOPBACK_HOSTS:
            raise ChatError(f"Refused non-loopback Ollama host: {parts.hostname!r}")
        return
    if provider_id == "custom":
        if not parts.hostname:
            raise ChatError("Custom endpoint URL must include a hostname.")
        if parts.hostname in _LOOPBACK_HOSTS:
            return
        if parts.scheme != "https":
            raise ChatError("Remote custom endpoints must use https://")
        _assert_public_addrs(parts.hostname)
        return
    expected = PROVIDER_HOSTS.get(provider_id)
    if expected is None or parts.hostname != expected:
        raise ChatError(f"Refused unexpected host for {provider_id}: {parts.hostname!r}")
    if provider_id in LOOPBACK_PROVIDERS:
        return
    _assert_public_addrs(parts.hostname)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Chat endpoints must not redirect; refuse instead of following."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def _ca_bundle_missing(context):
    try:
        return context.cert_store_stats().get("x509_ca", 0) == 0
    except Exception:
        return False


def ca_context():
    """Return a verifying SSL context using interpreter CAs or certifi."""
    context = ssl.create_default_context()
    if not _ca_bundle_missing(context):
        return context
    try:
        import certifi
    except ImportError:
        return context
    return ssl.create_default_context(cafile=certifi.where())


_OPENER = urllib.request.build_opener(
    _NoRedirect, urllib.request.HTTPSHandler(context=ca_context()))


def _explain_http_error(provider_id, cfg, code, detail):
    model = (cfg or {}).get("model_name") or "?"
    if provider_id == "ollama":
        low = detail.lower()
        if "does not support" in low or "not found" in low:
            return (f"Ollama has no usable weights for {model} — run: ollama pull {model}")
    if code in (401, 403):
        return f"{provider_id} rejected the API key ({code}) — right-click → Model… to check it."
    return f"{provider_id} said {code}: {detail}"


def build_stream_request(provider_id, cfg, api_key, messages, tool_schemas=None):
    """Build a streaming request with optional tool declarations for any provider."""
    url, headers, body = build_request(provider_id, cfg, api_key, messages)
    data = json.loads(body)

    if provider_id == "anthropic":
        data["stream"] = True
        if tool_schemas:
            data["tools"] = [
                {
                    "name": t["function"]["name"],
                    "description": t["function"].get("description", ""),
                    "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}},
                }
                for t in tool_schemas
            ]
        return url, headers, json.dumps(data).encode("utf-8")

    if provider_id == "gemini":
        url = url.replace(":generateContent", ":streamGenerateContent?alt=sse")
        if tool_schemas:
            data["tools"] = [{
                "functionDeclarations": [
                    {
                        "name": t["function"]["name"],
                        "description": t["function"].get("description", ""),
                        "parameters": _sanitize_gemini_schema(
                            t["function"].get("parameters") or {"type": "object", "properties": {}}
                        ),
                    }
                    for t in tool_schemas
                ]
            }]
        return url, headers, json.dumps(data).encode("utf-8")

    data["stream"] = True
    if provider_id in ("deepseek", "openai", "glm"):
        data["stream_options"] = {"include_usage": True}
    if tool_schemas:
        data["tools"] = tool_schemas
    if provider_id == "ollama":
        data["options"]["num_predict"] = -1
    return url, headers, json.dumps(data).encode("utf-8")


def _iter_chunks(response, size=4096):
    reader = getattr(response, "read1", None) or response.read
    while True:
        chunk = reader(size)
        if not chunk:
            return
        yield chunk


def stream_chat(provider_id, cfg, api_key, messages, tool_schemas=None, timeout=180):
    """Yield `(kind, payload)` events as the model streams its response."""
    if not streaming.supports_streaming(provider_id):
        yield ("text", send_chat(provider_id, cfg, api_key, messages, timeout=timeout))
        yield ("done", None)
        return

    api_key = resolve_key(provider_id, api_key)
    if needs_key(provider_id) and not api_key:
        raise ChatError(
            f"No API key set for {provider_id} — right-click → Model… to add one, "
            "or switch the provider to Ollama (local) to run without a key.")
    try:
        url, headers, body = build_stream_request(
            provider_id, cfg, api_key, messages, tool_schemas)
    except ChatError:
        raise
    except Exception as exc:
        raise ChatError(f"Could not build request: {exc}")
    _check_url(provider_id, url)

    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    parser = streaming.parser_for(provider_id)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            for event in parser(_iter_chunks(response)):
                yield event
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:200].decode("utf-8", "replace")
        raise ChatError(_explain_http_error(provider_id, cfg, exc.code, detail),
                        status=exc.code, retryable=_retryable(provider_id, exc.code, detail))
    except urllib.error.URLError as exc:
        if provider_id == "ollama":
            raise ChatError(
                "Ollama isn't running on this Mac — start it, or right-click "
                "→ Model… to use a hosted provider instead.")
        raise ChatError(f"Could not reach {provider_id}: {exc.reason}", retryable=True)
    except ChatError:
        raise
    except Exception as exc:
        raise ChatError(f"Chat stream failed: {exc}",
                        retryable=isinstance(exc, (OSError, http.client.HTTPException)))


def send_chat(provider_id, cfg, api_key, messages, timeout=30):
    """Blocking single-shot chat call used by Test connection and summaries."""
    api_key = resolve_key(provider_id, api_key)
    if needs_key(provider_id) and not api_key:
        raise ChatError(
            f"No API key set for {provider_id} — right-click → Model… to add one, "
            "or switch the provider to Ollama (local) to run without a key.")
    try:
        url, headers, body = build_request(provider_id, cfg, api_key, messages)
    except ChatError:
        raise
    except Exception as exc:
        raise ChatError(f"Could not build request: {exc}")
    _check_url(provider_id, url)
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:200].decode("utf-8", "replace")
        raise ChatError(_explain_http_error(provider_id, cfg, exc.code, detail),
                        status=exc.code, retryable=_retryable(provider_id, exc.code, detail))
    except urllib.error.URLError as exc:
        if provider_id == "ollama":
            raise ChatError(
                "Ollama isn't running on this Mac — start it, or right-click "
                "→ Model… to use a hosted provider instead.")
        raise ChatError(f"Could not reach {provider_id}: {exc.reason}", retryable=True)
    except Exception as exc:
        raise ChatError(f"Chat request failed: {exc}")
    try:
        return parse_response(provider_id, raw)
    except Exception as exc:
        raise ChatError(f"Could not read {provider_id}'s reply: {exc}")
