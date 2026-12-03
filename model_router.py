#!/usr/bin/env python3
"""Optional fast/strong model router for typed turns."""
import http.client
import json
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass

import providers

DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
TIERS = ("fast", "strong")
DEFAULTS = {"decisions_api": True, "decisions_model": "gemini-decision-1",
            "decisions_timeout_s": 2.0, "fast_min_probability": 0.65,
            "unclear_tier": "strong", "key_account": "gemini"}

# How much of the conversation the Decisions API sees, in characters.
NEWEST_CHARS, PREVIOUS_CHARS = 4000, 400
# A previous exchange counts as real work when a tool ran or the reply was this long.
WORK_REPLY_CHARS = 500
# Prompt sizes in characters, tuned on the 6,316 typed prompts in
# ~/.ayra/pet-chat-transcript.jsonl (2026-12-03). With no task word, up to SHORT_CHARS
# goes fast and over LONG_CHARS goes strong. One task word goes strong over QUICK_CHARS.
SHORT_CHARS, QUICK_CHARS, LONG_CHARS = 60, 120, 280


@dataclass
class Route:
    tier: str        # "fast" | "strong"
    provider: str
    model: str
    source: str      # "rules" | "decisions" | "default"
    reason: str
    ms: float

    def describe(self):
        return f"{self.tier} {self.model} via {self.source} ({self.reason}) in {self.ms:.1f} ms"


# ------------------------------------------------------------------ config
def settings(cfg_data):
    """model.router merged over DEFAULTS, or None when the router is off.

    Off means: no block, a block that is not a dict, enabled not exactly true, or a
    tier without a known provider and a model name. A typo must not take the chat down;
    it only switches the router off.
    """
    model = (cfg_data or {}).get("model")
    block = model.get("router") if isinstance(model, dict) else None
    if not isinstance(block, dict) or block.get("enabled") is not True:
        return None
    tiers = {}
    for tier in TIERS:
        entry = block.get(tier)
        if not isinstance(entry, dict):
            return None
        provider, name = entry.get("provider"), entry.get("model")
        if provider not in providers.PROVIDER_IDS or not isinstance(name, str) or not name.strip():
            return None
        tiers[tier] = (provider, name.strip())
    cfg = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = block.get(key)
        if isinstance(default, bool):
            if isinstance(value, bool):
                cfg[key] = value
        elif isinstance(default, float):
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                cfg[key] = float(value)
        elif isinstance(value, str) and value.strip():
            cfg[key] = value.strip()
    if cfg["unclear_tier"] not in TIERS:
        cfg["unclear_tier"] = DEFAULTS["unclear_tier"]
    if cfg["fast_min_probability"] > 1:
        cfg["fast_min_probability"] = DEFAULTS["fast_min_probability"]
    cfg["tiers"] = tiers
    return cfg


# ------------------------------------------------------------- local rules
CODE_LINE = re.compile(r"^\s*(def |class |import |from \S+ import |function |const |let |var |"
                       r"#include|select .+ from |sudo |\$ |>>> )", re.I | re.M)
TRACE = re.compile(r"Traceback \(most recent call last\)|\b[A-Z]\w*(Error|Exception)\b")
LIST_ITEM = re.compile(r"^\s*(\d+[.)]|[-*•])\s+\S", re.M)
DEPTH = re.compile(r"\b(gründlich\w*|ausführlich\w*|detailliert\w*|im detail|step by step|"
                   r"schritt für schritt|think (hard|deeply|carefully)|deep dive|sorgfältig\w*|"
                   r"in depth|thorough\w*)\b")
TASK = re.compile(
    r"\b(analys\w*|vergleich\w*|bewert\w*|evaluier\w*|recherch\w*|untersuch\w*|debug\w*|"
    r"fix\w*|reparier\w*|implementier\w*|programmier\w*|refactor\w*|refaktor\w*|optimier\w*|"
    r"plan(e|en|ung|st|t)?|entwirf|entwurf|design\w*|architektur\w*|review\w*|prüf\w*|"
    r"überprüf\w*|warum|wieso|weshalb|erklär\w*|zusammenfass\w*|summar\w*|explain\w*|"
    r"compar\w*|evaluat\w*|research\w*|investigat\w*|implement\w*|build\w*|baue?|"
    r"schreib\w*|write|script\w*|skript\w*|code\w*|funktion\w*|bug\w*|fehler\w*|error\w*|"
    r"exception\w*|logs?|datei\w*|files?|ordner\w*|folder\w*|ssh|terminal|shell|git|"
    r"commit\w*|deploy\w*|docker\w*|server\w*|config\w*|konfig\w*|"
    r"install\w*|setup|einricht\w*|automatis\w*|migrier\w*|"
    r"migrat\w*|"
    # acting on the Mac's files: several tool steps even when the prompt is short
    r"räum\w*|aufräum\w*|organis\w*|organiz\w*|verschieb\w*|lösch\w*|kopier\w*|"
    r"umbenenn\w*|rename\w*|sortier\w*|delete\w*|remove\w*|clean ?up|screenshot\w*|"
    r"check\w*)\b")
SMALL_TALK = re.compile(
    r"^(hi|hey|hallo|hello|huhu|moin|servus|yo|na|ciao|tschüss|bye|guten (morgen|tag|abend)|"
    r"gute nacht|good (morning|evening|night)|danke\w*|thx|thanks|thank you|merci|cool|super|"
    r"nice|top|perfekt|geil|lol|haha\w*|wie geht'?s( dir)?|was geht|how are you|what'?s up|"
    r"alles klar)\b")
SIMPLE = re.compile(
    r"\b(uhr|uhrzeit|wie spät|datum|welcher tag|wochentag|wetter|regen|temperatur|grad|"
    r"licht|lichter|lampe|lampen|dimm\w*|heller|dunkler|wecker|timer|erinner\w*|"
    r"what time|weather|lights?|lamps?|alarm|remind\w*)\b")
GO_AHEAD = frozenset("ja jo jap jep jup yes yep yeah ok okay okey k mach machs mach's das es "
                     "weiter mal bitte go los gehts do it passt klar gerne sure genau jetzt so "
                     "dann einfach".split())
LETTERS = re.compile(r"[a-z0-9äöüß]")
WORD = re.compile(r"[a-z0-9äöüß']+")


def _norm(text):
    return " ".join(str(text or "").replace("’", "'").lower().split())


def _turns(transcript):
    """The newest user row, and a summary of the exchange before it (or None)."""
    events = list(getattr(transcript, "events", None) or [])
    users = [i for i, event in enumerate(events) if event.get("kind") == "user"]
    if not users:
        return None, None
    newest = events[users[-1]]
    if len(users) < 2:
        return newest, None
    between = events[users[-2] + 1:users[-1]]
    previous = {"user": str(events[users[-2]].get("text") or ""),
                "reply": "".join(str(e.get("text") or "") for e in between
                                 if e.get("kind") == "reply"),
                "tools": any(e.get("kind") == "tool" for e in between)}
    return newest, previous


def _hard_reason(raw, text):
    if "```" in raw or CODE_LINE.search(raw):
        return "code"
    if TRACE.search(raw):
        return "traceback"
    if len(LIST_ITEM.findall(raw)) >= 2:
        return "list of steps"
    if len(text) > 600:
        return f"long prompt ({len(text)} chars)"
    if DEPTH.search(text):
        return "asks for depth"
    return ""


def local_verdict(transcript, workspace=None):
    """("fast" | "strong" | None, reason): None means the rules cannot tell."""
    user, previous = _turns(transcript)
    if user is None:
        return None, "no user message"
    raw = str(user.get("text") or "")
    text = _norm(raw)
    if user.get("attachments"):
        return "strong", "attachment"
    if workspace:
        return "strong", "workspace selected"
    hard = _hard_reason(raw, text)
    if hard:
        return "strong", hard
    words = WORD.findall(text)
    if words and len(text) <= 30 and set(words) <= GO_AHEAD:
        if previous is None:
            return None, "go-ahead without a previous exchange"
        if previous["tools"] or len(previous["reply"]) > WORK_REPLY_CHARS:
            return "strong", "go-ahead after tool work"
        return "fast", "go-ahead after a short exchange"
    tasks = sorted({m.group(0) for m in TASK.finditer(text)})
    size = len(text)
    if len(tasks) >= 2 or (tasks and size > QUICK_CHARS):
        return "strong", "task words: " + ", ".join(tasks[:4])
    if not tasks:
        if not LETTERS.search(text):
            return "fast", "emoji only"
        if SMALL_TALK.match(text) and size <= SHORT_CHARS:
            return "fast", "small talk"
        if SIMPLE.search(text) and size <= QUICK_CHARS:
            return "fast", "simple request"
        if size <= SHORT_CHARS:
            return "fast", "short prompt"
        if size > LONG_CHARS:
            return "strong", f"long prompt ({size} chars)"
    return None, f"one task word ({tasks[0]})" if tasks else "no clear signal"


# ----------------------------------------------------------- Decisions API
INSTRUCTIONS = ("Ayra is a desktop assistant on macOS with tools (shell, files, web "
                "search, screen control). Which model should answer the newest user message?")
CRITERIA = {
    "fast": ("A quick model handles it fully: greetings, small talk, thanks, short factual "
             "questions, simple single-step requests such as switching a light, a timer, "
             "the time or the weather."),
    "strong": ("It needs a stronger model: several steps or tools, code, debugging, logs, "
               "files or servers, analysis, planning, comparisons, longer writing, or "
               "anything a quick, shallow answer would get wrong."),
}


class DecisionsError(Exception):
    pass


def _decision_input(transcript):
    user, previous = _turns(transcript)
    lines = []
    if previous is not None:
        lines.append("Previous user message: " + previous["user"][:PREVIOUS_CHARS])
        reply = previous["reply"][:PREVIOUS_CHARS]
        lines.append("Previous reply by Ayra: " + reply
                     + (" [Ayra used tools for it]" if previous["tools"] else ""))
    lines.append("Newest user message: " + str((user or {}).get("text") or "")[:NEWEST_CHARS])
    return "\n".join(lines)


def _ask_decisions(transcript, cfg, api_key):
    """(tier, reason) from the Decisions API; DecisionsError or a transport error
    when it gives no usable answer."""
    body = {"model": f"models/{cfg['decisions_model']}",
            "input": _decision_input(transcript),
            "questions": {"tier": {"type": "choice", "instructions": INSTRUCTIONS,
                                   "criteria": CRITERIA}}}
    status, raw = _post(DECISIONS_URL,
                        {"content-type": "application/json", "x-goog-api-key": api_key},
                        json.dumps(body).encode("utf-8"), cfg["decisions_timeout_s"])
    if status != 200:
        detail = raw.decode("utf-8", "replace")[:200] if isinstance(raw, bytes) else ""
        raise DecisionsError(f"decisions said {status}: {detail}")
    data = json.loads(raw)
    blocked = (data.get("prompt_feedback") or {}).get("block_reason")
    if blocked:
        raise DecisionsError(f"decisions blocked the prompt ({blocked})")
    answer = (data.get("answers") or {}).get("tier")
    if not isinstance(answer, dict):
        raise DecisionsError("decisions gave no answer")
    p_fast = (answer.get("probabilities") or {}).get("fast")
    if not isinstance(p_fast, (int, float)):
        confidence = answer.get("confidence")
        if answer.get("choice") not in TIERS or not isinstance(confidence, (int, float)):
            raise DecisionsError("decisions gave no probability")
        p_fast = confidence if answer["choice"] == "fast" else 1 - confidence
    tier = "fast" if p_fast >= cfg["fast_min_probability"] else "strong"
    return tier, f"P(fast)={p_fast:.2f}"


_lock = threading.Lock()
_conn = None
_tls = None


def _post(url, headers, body, timeout):
    """One HTTPS POST to the Decisions endpoint, as (status, body bytes).

    The connection is kept between turns, because a new TLS handshake costs about
    0.2 s from this Mac. If the server dropped the connection while it was idle, a
    new one is opened once. The host is pinned and checked like every chat provider's
    (providers._check_url): generativelanguage.googleapis.com on a public address."""
    global _conn, _tls
    providers._check_url("gemini", url)
    parts = urllib.parse.urlsplit(url)
    with _lock:
        if _tls is None:
            _tls = providers.ca_context()
        for _ in range(2):
            fresh = _conn is None
            if fresh:
                _conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443,
                                                    timeout=timeout, context=_tls)
            elif _conn.sock is not None:
                _conn.sock.settimeout(timeout)
            try:
                _conn.request("POST", parts.path, body=body, headers=headers)
                response = _conn.getresponse()
                return response.status, response.read()
            except (http.client.RemoteDisconnected, http.client.CannotSendRequest,
                    ConnectionResetError, BrokenPipeError):
                _conn.close()
                _conn = None
                if fresh:
                    raise
            except Exception:
                _conn.close()
                _conn = None
                raise
        raise DecisionsError("decisions connection dropped twice")


# ------------------------------------------------------------------ choose
def choose(transcript, cfg_data, *, workspace=None, key_loader=None):
    """The Route for the newest user row, or None when the router is off."""
    cfg = settings(cfg_data)
    if cfg is None:
        return None
    started = time.perf_counter()
    tier, reason = local_verdict(transcript, workspace)
    source = "rules"
    if tier is None:
        tier, source = cfg["unclear_tier"], "default"
        if not cfg["decisions_api"]:
            reason += "; Decisions API off"
        else:
            try:
                key = (key_loader or providers.load_key)(cfg["key_account"]) or ""
            except Exception as exc:
                key, reason = "", f"{reason}; key not readable ({exc})"
            if not key:
                reason += "; no Decisions API key"
            else:
                try:
                    tier, reason = _ask_decisions(transcript, cfg, key)
                    source = "decisions"
                except Exception as exc:
                    reason = f"{reason}; {exc or type(exc).__name__}"
    provider, model = cfg["tiers"][tier]
    return Route(tier, provider, model, source, reason, (time.perf_counter() - started) * 1000)
