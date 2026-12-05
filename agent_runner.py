#!/usr/bin/env python3
"""One local agent turn, start to finish — no AppKit."""
import argparse
import json
import os
import sys
import threading
import time
import uuid

import agent_loop
import attachments
import character
import context
import memory
import memory_tools
import model_router
import providers
import permissions
import shell_exec
import tools
from transcript import Transcript, row_body

_turn_state = threading.local()      # the configuration of the turn on this thread


def current_turn_id():
    """An id for the agent turn running on this thread (ui_control budgets per turn),
    or None outside a turn."""
    return getattr(_turn_state, "turn_id", None)


def current_cfg():
    """The configuration of the turn running on this thread — delegate's helpers
    use the caller's model — or None outside a turn."""
    return getattr(_turn_state, "cfg", None)


DEFAULTS = {"max_output_tokens": 32768, "context_tokens": context.HOSTED_CONTEXT_TOKENS,
            "local_num_ctx": context.LOCAL_CONTEXT_TOKENS, "reasoning_effort": "",
            "retry_attempts": 2, "shell_timeout_s": tools.SHELL_TIMEOUT_SEC,
            # Normal mode (2026-11-18): plain chat, memory tools only.
            "chat_only": False}
RETRY_PAUSES = (1.0, 3.0)
SUMMARY_MAX_TOKENS = 1500
KEEP_TURNS_LADDER = (context.KEEP_TURNS, 2, 1)

REASONING_PADS = {"deepseek": " ", "glm": None}


def agent_settings(cfg_data):
    """The `agent` block of pet-behaviour.json over the defaults. A value of the
    wrong type keeps its default: a typo must not take the agent down."""
    block = (cfg_data or {}).get("agent")
    block = block if isinstance(block, dict) else {}
    settings = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = block.get(key)
        if isinstance(default, bool):            # before int: a bool is an int
            if isinstance(value, bool):
                settings[key] = value
        elif isinstance(default, str):
            if isinstance(value, str):
                settings[key] = value.strip()
        elif (isinstance(value, int) and not isinstance(value, bool)
              and value >= (0 if key == "retry_attempts" else 1)):
            settings[key] = value
    return settings


def request_settings(provider, model_cfg, settings, system_prompt):
    """Build model_cfg for one agent stream turn."""
    cfg = dict(model_cfg)
    cfg["system_prompt"] = system_prompt
    if settings["reasoning_effort"]:
        cfg["reasoning_effort"] = settings["reasoning_effort"]
    if provider in ("deepseek", "glm"):
        cfg["max_tokens"] = settings["max_output_tokens"]
    elif provider == "anthropic":
        cfg["max_tokens"] = min(int(settings["max_output_tokens"]), 8192)
    elif provider in ("openai", "gemini", "openrouter", "custom"):
        cfg["max_tokens"] = min(int(settings["max_output_tokens"]), 16384)
    elif provider == "ollama":
        cfg["num_ctx"] = settings["local_num_ctx"]
    return cfg


VISION_PROVIDERS = frozenset({"anthropic", "openai", "gemini", "openrouter"})
VISION_MODELS = {"glm": "glm-4.5v"}


def image_scope(provider, model_name):
    """Return 'all', 'current', or False depending on provider vision support."""
    if provider in VISION_PROVIDERS:
        return "all"
    if provider in VISION_MODELS:
        return "current"
    if provider == "deepseek":
        low = str(model_name or "").lower()
        return "all" if "vl" in low else False
    return False


def sees_images(provider, model_name):
    return bool(image_scope(provider, model_name))


def _with_pictures(provider, cfg, messages):
    """The request settings for `messages`: a provider whose brain reads text
    only sends a request that carries a picture to its vision model."""
    model = VISION_MODELS.get(provider)
    if model and any(isinstance(m.get("content"), list)
                     and any(part.get("type") == "image_url" for part in m["content"])
                     for m in messages):
        return dict(cfg, model_name=model)
    return cfg


def stream_with_retry(open_stream, *, attempts, is_cancelled=None, sleep=time.sleep,
                      on_retry=None):
    """The events of `open_stream()`, re-opened after a retryable failure.

    Only a stream that failed before its first event is retried: once thinking
    or text has reached the transcript, opening the request again would write
    the same turn twice.
    """
    cancelled = is_cancelled or (lambda: False)
    failures = 0
    while True:
        delivered = False
        try:
            for event in open_stream():
                delivered = True
                yield event
            return
        except providers.ChatError as exc:
            if (delivered or not getattr(exc, "retryable", False)
                    or failures >= attempts or cancelled()):
                raise
            failures += 1
            if on_retry is not None:
                on_retry(exc, failures, attempts)
            _pause(RETRY_PAUSES[min(failures, len(RETRY_PAUSES)) - 1], sleep, cancelled)


def _pause(seconds, sleep, cancelled):
    """Sleep in slices so Esc is not kept waiting behind a backoff."""
    waited = 0.0
    while waited < seconds and not cancelled():
        sleep(min(0.25, seconds - waited))
        waited += 0.25


def fit(transcript, budget, *, estimate, summarise, reasoning=False, pad=None,
        images=False, on_change=None):
    """Messages for the next request that fit `budget` tokens.

    Over 85 % of the budget the oldest turns are folded into a summary row —
    first keeping four turns verbatim, then two, then only the current one.
    What still does not fit after that is tool output, which is clipped.
    """
    messages = transcript.to_messages(reasoning=reasoning, images=images, pad=pad)
    for keep in KEEP_TURNS_LADDER:
        if estimate(messages) <= budget * context.COMPACT_AT:
            return messages
        cut = context.compaction_cut(transcript.events, keep_turns=keep)
        if cut is None:
            continue
        index, turns = cut
        rendered = context.render_for_summary(
            transcript.events, max(0, transcript.summary_index()), index,
            max_chars=min(context.SUMMARY_INPUT_CHARS,
                          int(budget * context.CHARS_PER_TOKEN / 2)))
        try:
            text = (summarise(rendered) or "").strip()
        except Exception:
            text = ""                    # a summary is a kindness, never a blocker
        transcript.add_summary(text or context.OMITTED.format(turns=turns),
                               index=index, turns=turns)
        if on_change is not None:
            on_change()
        messages = transcript.to_messages(reasoning=reasoning, images=images, pad=pad)
    if estimate(messages) > budget:
        fixed = estimate([m for m in messages if m.get("role") != "tool"])
        messages = context.clip_tool_results(messages, max(0, budget - fixed))
    return messages


def _stamp_clock(transcript):
    """Give the newest user row its timestamp, once.

    The clock used to sit at the end of the system prompt. It changed every
    request, so everything after it — the whole conversation — missed the
    provider's prompt cache every time. On the user row it is fixed for good:
    all earlier turns are a cache hit (50x cheaper on DeepSeek).
    """
    for event in reversed(transcript.events):
        if event["kind"] == "user":
            event.setdefault("clock", tools.clock_line())
            return


def _stamp_memory(transcript):
    """Give the newest user row the memories that match it, once.

    Kept on the row like the clock: every replay of the conversation sends the
    same bytes, so the provider's prompt cache keeps hitting, and a memory saved
    later never rewrites an earlier message. A memory that cannot be read costs
    the stamp, never the turn.
    """
    for event in reversed(transcript.events):
        if event["kind"] == "user":
            if "recalled" not in event:
                try:
                    found = memory.relevant(event.get("text") or "")
                except Exception as exc:
                    print(f"[ayra-pet] memory not searched: {exc}", flush=True)
                    found = []
                event["recalled"] = [item.text for item in found]
            return


def run_local_turn(transcript, cfg_data, *, workspace=None, **options):
    """Run the newest user row of `transcript` to an answer (_run_local_turn),
    with `cfg_data` visible to the tools on this thread through current_cfg()."""
    previous = getattr(_turn_state, "cfg", None)
    previous_turn = getattr(_turn_state, "turn_id", None)
    _turn_state.turn_id = uuid.uuid4().hex
    if workspace is not None:
        workspace = os.path.realpath(workspace)
        if not os.path.isdir(workspace) or permissions.path_denied_reason(workspace, write=True):
            transcript.add_error("The selected workspace is unavailable. Choose a workspace and retry.")
            if options.get("on_change") is not None:
                options["on_change"]()
            return
    _turn_state.cfg = cfg_data
    try:
        with shell_exec.use_workspace(workspace):
            _run_local_turn(transcript, cfg_data, workspace=workspace, **options)
    finally:
        _turn_state.cfg = previous
        _turn_state.turn_id = previous_turn


def _run_local_turn(transcript, cfg_data, *, workspace=None, mode="auto", ask=None, on_change=None,
                    is_cancelled=None, on_usage=None, stream=None, send_blocking=None,
                    key_loader=None, tool_module=None, sleep=time.sleep):
    """Run the newest user row of `transcript` to an answer.

    DeepSeek (or whatever `model.provider` says) is the brain; the local model
    is the fallback when there is no key, no balance or no network. The
    fallback is announced in the transcript — an answer whose provenance is
    ambiguous is worse than a slow one. Everything the turn produces goes into
    the transcript; nothing is returned.
    """
    tool_module = tool_module or tools
    changed = on_change or (lambda: None)
    settings = agent_settings(cfg_data)
    model_cfg = dict((cfg_data or {}).get("model") or {})
    provider = model_cfg.get("provider", "deepseek")
    set_timeout = getattr(tool_module, "set_shell_timeout", None)
    if set_timeout is not None:
        set_timeout(settings["shell_timeout_s"])
    _stamp_clock(transcript)
    _stamp_memory(transcript)
    route = model_router.choose(transcript, cfg_data, workspace=workspace,
                                key_loader=key_loader or providers.load_key)
    if route is not None:
        provider = route.provider
        model_cfg = dict(model_cfg, provider=route.provider, model_name=route.model)
        print(f"[ayra-pet] route: {route.describe()}", flush=True)

    def drive(provider_id, cfg):
        _drive(transcript, provider_id, cfg, settings, mode=mode, ask=ask,
               on_change=changed, is_cancelled=is_cancelled, on_usage=on_usage,
               stream=stream, send_blocking=send_blocking, key_loader=key_loader,
               tool_module=tool_module, sleep=sleep, workspace=workspace)

    try:
        drive(provider, model_cfg)
    except providers.ChatError as exc:
        steps, seen = [], {provider}
        for step, step_model in ((model_cfg.get("fallback_provider", "ollama"),
                                  model_cfg.get("fallback_model") or ""),):
            if step and step not in seen:
                seen.add(step)
                steps.append((step, step_model))
        if not steps:
            transcript.add_error(str(exc))
        failure = exc
        for index, (step, step_model) in enumerate(steps):
            transcript.add_error(f"{failure}\nFalling back to {step}.")
            changed()
            try:
                drive(step, dict(model_cfg, provider=step, model_name=step_model))
                break
            except Exception as again:
                if index == len(steps) - 1:
                    transcript.add_error(str(again))
                failure = again
    except Exception as exc:
        transcript.add_error(f"Chat failed: {exc}")
    changed()


def _drive(transcript, provider, model_cfg, settings, *, mode, ask, on_change,
           is_cancelled, on_usage, stream, send_blocking, key_loader, tool_module, sleep,
           workspace):
    # Looked up at call time, so a test (or a future caller) that replaces
    # providers.stream_chat is honoured without passing it through every layer.
    stream = stream or providers.stream_chat
    send_blocking = send_blocking or providers.send_chat
    key_loader = key_loader or providers.load_key
    cancelled = is_cancelled or (lambda: False)
    chat_only = bool(settings.get("chat_only"))
    persona = character.with_character(
        model_cfg.get("system_prompt", ""), provider=provider,
        model=str(model_cfg.get("model_name") or ""), chat_only=chat_only)
    if chat_only:
        # Normal mode: memory tools only.
        system_prompt = memory.with_always(persona)
        allowed = frozenset(memory_tools.TOOL_NAMES)
    else:
        system_prompt = memory.with_always(tools.with_tool_guide(persona))
        allowed = None
        if workspace:
            system_prompt += (
                f"\nSelected workspace: {json.dumps(workspace, ensure_ascii=False)}. "
                "Relative file paths and commands start here. Read applicable AGENTS.md "
                "before editing, inspect the relevant code, and verify changes before reporting.")
    cfg = request_settings(provider, model_cfg, settings, system_prompt)
    api_key = key_loader(provider) if (providers.needs_key(provider) or provider == "custom") else ""
    schemas = (tool_module.schemas(only=allowed) if chat_only
               else tool_module.schemas())
    budget = context.budget_tokens(provider, settings)
    reasoning = provider in REASONING_PADS
    pad = REASONING_PADS.get(provider)
    images = image_scope(provider, model_cfg.get("model_name"))

    def estimate(messages):
        return context.estimate_tokens(messages, schemas, system_prompt)

    def summarise(rendered):
        quiet = dict(cfg, max_tokens=SUMMARY_MAX_TOKENS, thinking="disabled",
                     system_prompt=context.SUMMARY_SYSTEM)
        return send_blocking(provider, quiet, api_key,
                             context.summary_request(rendered), timeout=90)

    def messages_for():
        return fit(transcript, budget, estimate=estimate, summarise=summarise,
                   reasoning=reasoning, pad=pad, images=images, on_change=on_change)

    def note_retry(exc, attempt, attempts):
        transcript.add_error(f"{exc} — retrying ({attempt}/{attempts})")
        on_change()

    def send(messages):
        request_cfg = _with_pictures(provider, cfg, messages)
        for event in stream_with_retry(
                lambda: stream(provider, request_cfg, api_key, messages, schemas),
                attempts=settings["retry_attempts"], is_cancelled=cancelled,
                sleep=sleep, on_retry=note_retry):
            if event[0] == "usage":
                if on_usage is not None:
                    on_usage(provider, event[1])
                continue
            yield event

    agent_loop.run_turn(
        transcript, send,
        run_tool=lambda name, args: tool_module.run(name, args, cancelled=cancelled),
        danger_of=tool_module.danger_of, mode=mode, ask=ask, on_change=on_change,
        is_cancelled=cancelled, messages_for=messages_for, allowed=allowed)


# ---------- headless ----------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run agent turns headless, exactly as the pet's chat would.")
    parser.add_argument("prompts", nargs="+", help="one user message per turn")
    parser.add_argument("--config", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "pet-behaviour.json"))
    parser.add_argument("--mode", default="auto", choices=("auto", "ask", "readonly"))
    parser.add_argument("--provider", help="override model.provider, e.g. ollama")
    parser.add_argument("--model", help="override model.model_name")
    parser.add_argument("--set", action="append", default=[], metavar="KEY=INT",
                        help="override an agent setting, e.g. --set local_num_ctx=8192")
    parser.add_argument("--usage", action="store_true", help="print token usage per request")
    parser.add_argument("--attach", action="append", default=[], metavar="PATH",
                        help="attach a file to the first prompt, as the chat's paperclip does")
    args = parser.parse_args(argv)

    attached = []
    for path in args.attach:
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(path):
            parser.error(f"--attach: not a file: {path}")
        name = os.path.basename(path)
        attached.append({"name": name, "path": path, "kind": attachments.classify(name),
                         "size": os.path.getsize(path)})

    with open(args.config, encoding="utf-8") as handle:
        cfg_data = json.load(handle)
    model = cfg_data.setdefault("model", {})
    if args.provider:
        if not args.model and args.provider == model.get("fallback_provider"):
            model["model_name"] = model.get("fallback_model") or ""
        model["provider"] = args.provider
    if args.model:
        model["model_name"] = args.model
    for item in args.set:
        key, _, value = item.partition("=")
        cfg_data.setdefault("agent", {})[key.strip()] = int(value)

    def show_usage(provider, usage):
        if args.usage:
            print(f"[usage] {provider} {json.dumps(usage)}", flush=True)

    transcript = Transcript()
    for number, prompt in enumerate(args.prompts):
        first = len(transcript.events)
        transcript.add_user(prompt, attachments=attached if number == 0 else None)
        run_local_turn(transcript, cfg_data, mode=args.mode, ask=lambda event: False,
                       on_usage=show_usage)
        for event in transcript.events[first:]:
            print(f"[{event['kind']}] {row_body(event, expanded=True)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
