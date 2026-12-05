#!/usr/bin/env python3
"""delegate — read-only helpers that research in parallel (Phase 3c, 2026-10-14).

Each helper is a full agent turn of its own (agent_runner.run_local_turn) on a
fresh transcript, limited to reading tools: the shell keeps one working
directory for the whole process, and two agents editing at once could undo
each other — so the agent that delegates does all writing and acting. Helpers
cannot delegate. Only the delegate row reaches the chat.
"""
import concurrent.futures
import json
import os
import sys
import time

import agent_runner
import permissions
import shell_exec
import tools
from tools import ToolError, register
from transcript import Transcript

TOOL_NAMES = ("delegate", "delegate_cursors")
HELPER_TOOLS = ("web_search", "web_fetch", "read_file", "list_dir", "find_files",
                "search_files", "recall")
MAX_HELPERS = 4
HELPER_SECONDS = 180.0
GRACE_SECONDS = 15.0
ANSWER_CHARS = 2800            # four answers fit in one tool output (12,000)
_HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
_SUPPORT_CFG = os.path.expanduser("~/Library/Application Support/AyraPet/pet-behaviour.json")
CONFIG_PATH = _SUPPORT_CFG if (getattr(sys, "frozen", False) and os.path.exists(_SUPPORT_CFG)) else os.path.join(_HERE, "pet-behaviour.json")
FRAME = ("[You are one of Ayra's helpers, working on one part of a larger request. You "
         "can only search, fetch pages, read files and recall memories — nothing that "
         "changes anything. Answer exactly what is asked, concisely, with the sources "
         "and paths you used.]\n")
CURSOR_FRAME = ("[You are Ayra's {label}, one of several helpers, each with a cursor of its "
                "own, working on one part of a larger request. You may read, look at windows "
                "and drive YOUR cursor in apps the user already allowed in this conversation: "
                "ui_inspect first, then cursor_* with its inspect_token and confirm=true. "
                "Use mode='background' so the user keeps the pointer. If another cursor holds an "
                "app, report it instead of waiting. You cannot ask the user anything. Report "
                "exactly what you did and saw.]\n")
_turn = None                   # tests replace it; None means agent_runner.run_local_turn


class HelperTools:
    """The slice of tools.py a helper may use. Built from the registry, not from
    tools.schemas(), which would run MCP discovery for every helper."""

    def schemas(self):
        return [{"type": "function",
                 "function": {"name": name, "description": tools.REGISTRY[name]["description"],
                              "parameters": tools.REGISTRY[name]["schema"]}}
                for name in HELPER_TOOLS if name in tools.REGISTRY]

    def danger_of(self, name):
        return tools.danger_of(name)

    def run(self, name, args, cancelled=None):
        if name not in HELPER_TOOLS:
            raise ToolError(f"{name} is not available to a helper — it can only read")
        return tools.run(name, args, cancelled=cancelled)


class CursorHelperTools(HelperTools):
    """A cursor helper's slice: the readers plus screen_read and the virtual-cursor tools
    (ui_selftest excluded). Real actions still pass permissions.decide with the grants
    the helper inherited, so it can only act in apps the user already allowed."""

    def names(self):
        import ui_control
        return HELPER_TOOLS + ("screen_read",) + ui_control.HELPER_TOOLS

    def schemas(self):
        return [{"type": "function",
                 "function": {"name": name, "description": tools.REGISTRY[name]["description"],
                              "parameters": tools.REGISTRY[name]["schema"]}}
                for name in self.names() if name in tools.REGISTRY]

    def run(self, name, args, cancelled=None):
        if name not in self.names():
            raise ToolError(f"{name} is not available to a cursor helper")
        return tools.run(name, args, cancelled=cancelled)


class _nothing:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


def _config():
    cfg = agent_runner.current_cfg()
    if cfg is not None:
        return cfg
    with open(CONFIG_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def _helper(task, cfg_data, outer_cancelled, workspace, number=None, grants=None):
    """One helper turn. With `grants` it is a cursor helper: cursor "helper-<number>",
    the inherited app grants, auto mode — its tool slice keeps it to cursor work."""
    deadline = time.monotonic() + HELPER_SECONDS

    def expired():
        return time.monotonic() > deadline

    transcript = Transcript()
    binding = None
    if grants is None:
        transcript.add_user(FRAME + task)
        mode, module = "readonly", HelperTools()
    else:
        import ui_control
        label = f"Helper {number}"
        transcript.grants = set(grants)
        transcript.add_user(CURSOR_FRAME.format(label=label) + task)
        mode, module = "auto", CursorHelperTools()
        binding = ui_control.cursor(f"helper-{number}", label=label,
                                    color=ui_control.HELPER_COLORS[(number - 1)
                                                                   % len(ui_control.HELPER_COLORS)],
                                    default_mode="background")
    with (binding if binding is not None else _nothing()):
        (_turn or agent_runner.run_local_turn)(
            transcript, cfg_data, workspace=workspace, mode=mode, ask=lambda event: False,
            is_cancelled=lambda: outer_cancelled() or expired(), tool_module=module)
    replies = [str(event.get("text") or "").strip() for event in transcript.events
               if event["kind"] == "reply" and str(event.get("text") or "").strip()]
    if expired():
        partial = f" — so far: {replies[-1]}" if replies else ""
        return f"(timed out after {HELPER_SECONDS:.0f} s){partial}"
    if replies:
        return replies[-1]
    errors = [event["text"] for event in transcript.events if event["kind"] == "error"]
    return f"(failed: {errors[-1] if errors else 'no answer'})"


@register("delegate", danger="read",
          description=("Hand 1 to 4 independent research questions to helpers that work in "
                       "parallel, each in a context of its own, and get their short answers "
                       "back. Helpers can only search, fetch pages, read files and recall — "
                       "do the writing and acting yourself."),
          schema={"type": "object",
                  "properties": {"tasks": {"type": "array", "minItems": 1,
                                           "maxItems": MAX_HELPERS,
                                           "items": {"type": "string"}}},
                  "required": ["tasks"]})
def delegate(tasks):
    if isinstance(tasks, str):
        tasks = [tasks]
    tasks = [" ".join(str(task).split()) for task in (tasks or []) if str(task).strip()]
    if not tasks:
        raise ToolError("delegate: give 1 to 4 tasks")
    if len(tasks) > MAX_HELPERS:
        raise ToolError(f"delegate: at most {MAX_HELPERS} helpers at once")
    probe = getattr(tools._call_context, "cancelled", None)    # Esc on the calling turn

    def outer():
        try:
            return bool(probe and probe())
        except Exception:
            return False

    cfg_data = _config()
    workspace = shell_exec.current_runner().workspace
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks),
                                                 thread_name_prefix="ayra-helper")
    try:
        futures = [pool.submit(_helper, task, cfg_data, outer, workspace) for task in tasks]
        concurrent.futures.wait(futures, timeout=HELPER_SECONDS + GRACE_SECONDS)
        sections = []
        for number, (task, future) in enumerate(zip(tasks, futures), 1):
            if not future.done():
                answer = f"(timed out after {HELPER_SECONDS:.0f} s)"
            elif future.exception() is not None:
                answer = f"(failed: {future.exception()})"
            else:
                answer = future.result()
            sections.append(f"## Helper {number}: {task}\n"
                            f"{tools.truncate(answer, ANSWER_CHARS)}")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return "\n\n".join(sections)


@register("delegate_cursors", danger="write",
          description=("Hand 1 to 4 independent UI tasks to helpers that work in parallel, each "
                       "with a cursor of its own (drawn on screen as Helper 1-4), in apps the user "
                       "already allowed in this conversation. They inspect, click, right-click, "
                       "type and scroll in background mode; one app per helper."),
          schema={"type": "object",
                  "properties": {"tasks": {"type": "array", "minItems": 1,
                                           "maxItems": MAX_HELPERS,
                                           "items": {"type": "string"}}},
                  "required": ["tasks"]})
def delegate_cursors(tasks):
    if isinstance(tasks, str):
        tasks = [tasks]
    tasks = [" ".join(str(task).split()) for task in (tasks or []) if str(task).strip()]
    if not tasks:
        raise ToolError("delegate_cursors: give 1 to 4 tasks")
    if len(tasks) > MAX_HELPERS:
        raise ToolError(f"delegate_cursors: at most {MAX_HELPERS} helpers at once")
    held = set(permissions.call_grants() or ())
    apps = sorted(grant for grant in held if grant.startswith("ui:") and grant != "ui:selftest")
    if not apps:
        raise ToolError("delegate_cursors: no app is allowed for the cursor yet in this "
                        "conversation — do one real cursor action in each app yourself first "
                        "(the user approves it once), then hand the work on")
    grants = set(apps) | ({permissions.SCREEN_GRANT} & held)
    probe = getattr(tools._call_context, "cancelled", None)

    def outer():
        try:
            return bool(probe and probe())
        except Exception:
            return False

    cfg_data = _config()
    workspace = shell_exec.current_runner().workspace
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks),
                                                 thread_name_prefix="ayra-cursor-helper")
    try:
        futures = [pool.submit(_helper, task, cfg_data, outer, workspace, number, grants)
                   for number, task in enumerate(tasks, 1)]
        concurrent.futures.wait(futures, timeout=HELPER_SECONDS + GRACE_SECONDS)
        sections = [f"Cursor helpers could act in: {', '.join(app[3:] for app in apps)}."]
        for number, (task, future) in enumerate(zip(tasks, futures), 1):
            if not future.done():
                answer = f"(timed out after {HELPER_SECONDS:.0f} s)"
            elif future.exception() is not None:
                answer = f"(failed: {future.exception()})"
            else:
                answer = future.result()
            sections.append(f"## Helper {number} (cursor helper-{number}): {task}\n"
                            f"{tools.truncate(answer, ANSWER_CHARS)}")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return "\n\n".join(sections)
