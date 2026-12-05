#!/usr/bin/env python3
"""Tools and tool registry for Ayra Pet on macOS."""
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime

import permissions
import providers
import shell_exec
import web_text

MAX_OUTPUT_CHARS = 12000
SHELL_TIMEOUT_SEC = 120
MAX_SHELL_TIMEOUT_SEC = 900
HTTP_TIMEOUT_SEC = 20
HTTP_MAX_BYTES = 1_000_000

_shell_timeout = SHELL_TIMEOUT_SEC
_call_context = threading.local()

REGISTRY = {}
MCP_TOOL_SERVERS = {
    "exa_search": ("exa", "web_search_exa"),
    "exa_fetch": ("exa", "web_fetch_exa"),
    "scrapling_get": ("scrapling", "get"),
    "browser_read": ("agent-browser", "agent_browser_read"),
    "browser_open": ("agent-browser", "agent_browser_open"),
    "browser_snapshot": ("agent-browser", "agent_browser_snapshot"),
    "browser_click": ("agent-browser", "agent_browser_click"),
    "browser_fill": ("agent-browser", "agent_browser_fill"),
    "browser_get_url": ("agent-browser", "agent_browser_get_url"),
}

TOOL_GUIDE = """You work directly on the user's Mac.
Files: read_file (paged), write_file, edit_file (exact replacement — read the file first), find_files, search_files, list_dir. Prefer these over shell for file work.
Commands: shell preserves its working directory across calls and inherits the user's PATH; pass timeout_s for slow commands. Use shell_start, shell_status, and shell_kill for long-running processes.
Web: web_search searches via DuckDuckGo and web_fetch reads web pages cleanly (pass offset to continue long pages).
Screen: screen_read lists the frontmost window's accessibility outline; ui_click, ui_type, ui_key, and app_open interact with apps; screenshot captures pixels when needed. The first screen read in a conversation asks the user once for consent. Password managers, System Settings, and terminals are blocked.
Memory: remember persists durable user preferences or facts across conversations (`always=true` for standing instructions), forget removes them, and recall searches memory. Never store secrets.
Tasks: schedule_task runs a prompt later or on a schedule and delivers a notification/chat note; list_tasks shows active schedules; cancel_task removes one.
Cursor: where screen_read cannot reach, ui_inspect pins a window (inspect_token, 60 s), then cursor_click/move/drag/scroll/type/key/batch act with it and confirm=true (else a dry run). mode="background" keeps the user's pointer; "pointer" needs the app in front. After a right-click, inspect the menu window it names.
Helpers: delegate dispatches 1 to 4 read-only research questions in parallel.
Verify before claiming: read back what you wrote or run what you changed."""


class ToolError(Exception):
    """A tool failed in a way the model can observe and recover from."""


def register(name, description, schema, danger="read"):
    def wrap(function):
        REGISTRY[name] = {"name": name, "description": description,
                          "schema": schema, "danger": danger, "fn": function}
        return function
    return wrap


def schemas(only=None):
    """Return tool declarations in OpenAI function-calling schema format."""
    if only is not None:
        wanted = set(only)
        return [{"type": "function",
                 "function": {"name": t["name"], "description": t["description"],
                              "parameters": t["schema"]}}
                for t in REGISTRY.values() if t["name"] in wanted]
    import mcp_bridge

    usable = {name: mcp_bridge.available(*server_and_tool)
              for name, server_and_tool in MCP_TOOL_SERVERS.items()}
    return [{"type": "function",
             "function": {"name": t["name"], "description": t["description"],
                          "parameters": t["schema"]}}
            for t in REGISTRY.values()
            if t["name"] not in MCP_TOOL_SERVERS
            or usable[t["name"]]]


def danger_of(name):
    tool = REGISTRY.get(name)
    return tool["danger"] if tool else "write"


def run(name, args, cancelled=None):
    tool = REGISTRY.get(name)
    if tool is None:
        raise ToolError(f"No such tool: {name}. Available: {', '.join(sorted(REGISTRY))}")
    _call_context.cancelled = cancelled
    try:
        return truncate(tool["fn"](**(args or {})))
    except ToolError:
        raise
    except TypeError as exc:
        raise ToolError(f"{name}: bad arguments ({exc})")
    except Exception as exc:
        raise ToolError(f"{name} failed: {exc}")
    finally:
        _call_context.cancelled = None


def cancel_requested():
    probe = getattr(_call_context, "cancelled", None)
    try:
        return bool(probe and probe())
    except Exception:
        return False


def truncate(text, limit=MAX_OUTPUT_CHARS, note=""):
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    marker = f"\n… [truncated {len(text) - limit} characters{note}] …\n"
    return text[:head] + marker + text[-tail:]


def set_shell_timeout(seconds):
    global _shell_timeout
    try:
        value = int(seconds)
    except (TypeError, ValueError):
        value = SHELL_TIMEOUT_SEC
    _shell_timeout = min(max(value, 5), MAX_SHELL_TIMEOUT_SEC)


def with_tool_guide(system_prompt):
    base = str(system_prompt or "").strip()
    guide = (f"{TOOL_GUIDE}\nHome directory: {os.path.expanduser('~')} — the shell's "
             "working directory starts there.")
    return f"{base}\n\n{guide}" if base else guide


def clock_line(now=None):
    now = now or datetime.now().astimezone()
    zone = _zone_name() or now.tzname() or ""
    detail = f"{now.strftime('%A')}, {zone}" if zone else now.strftime("%A")
    return f"Current local time: {now.isoformat(timespec='seconds')} ({detail})."


def with_clock(system_prompt, now=None):
    base = str(system_prompt or "").strip()
    return f"{base}\n\n{clock_line(now)}" if base else clock_line(now)


def _zone_name():
    target = os.path.realpath("/etc/localtime")
    return target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else ""


# ---------- execution helpers ----------

def _run_process(command, timeout):
    return shell_exec.current_runner().run(command, timeout, cancelled=cancel_requested)


def _http_get(url, timeout=HTTP_TIMEOUT_SEC, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=timeout,
                                context=providers.ca_context()) as response:
        raw = response.read(HTTP_MAX_BYTES)
        encoding = (response.headers.get("Content-Encoding") or "").lower()
    return _decoded(raw, encoding).decode("utf-8", "replace")


def _decoded(raw, encoding):
    if encoding in ("gzip", "x-gzip") or raw[:2] == b"\x1f\x8b":
        window = 16 + zlib.MAX_WBITS
    elif encoding == "deflate":
        window = zlib.MAX_WBITS
    else:
        return raw
    try:
        return zlib.decompressobj(window).decompress(raw, HTTP_MAX_BYTES)
    except zlib.error:
        return raw


# ---------- shell ----------

@register("shell", danger="write",
          description=("Run a shell command on this Mac and return its stdout and stderr. "
                       "Working directory persists between calls. Pass timeout_s for slow "
                       "commands; use shell_start for long-running processes."),
          schema={"type": "object",
                  "properties": {
                      "command": {"type": "string", "description": "The command to run."},
                      "timeout_s": {"type": "integer", "minimum": 1,
                                    "maximum": MAX_SHELL_TIMEOUT_SEC,
                                    "description": "Seconds before the command is killed (default 120)."}},
                  "required": ["command"]})
def shell(command, timeout_s=None):
    if not isinstance(command, str) or not command.strip():
        raise ToolError("shell: `command` must be a non-empty string")
    timeout = _timeout_for(timeout_s)
    try:
        result = _run_process(command, timeout)
    except subprocess.TimeoutExpired as exc:
        tail = _output_tail(exc.output)
        raise ToolError(f"shell: timed out after {timeout}s: {command}"
                        + (f"\nOutput before it was killed:\n{tail}" if tail else ""))
    except shell_exec.Cancelled:
        raise ToolError("shell: stopped before it finished")
    out = (result.stdout or "") + (("\n" + result.stderr) if result.stderr else "")
    out = _fit_output(out.strip())
    if result.returncode != 0:
        return f"[exit {result.returncode}]\n{out}" if out else f"[exit {result.returncode}]"
    return out or "(no output)"


def _timeout_for(requested):
    if requested is None:
        return _shell_timeout
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        raise ToolError("shell: timeout_s must be a positive integer")
    return min(requested, MAX_SHELL_TIMEOUT_SEC)


def _output_tail(output, limit=2000):
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    return (output or "").strip()[-limit:]


def _fit_output(text):
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    try:
        note = f"; the full output is in {shell_exec.spill(text)}"
    except OSError:
        note = ""
    return truncate(text, MAX_OUTPUT_CHARS - 300, note=note)


@register("shell_start", danger="write",
          description=("Start a background process and return a job id immediately. "
                       "Read output with shell_status and stop it with shell_kill."),
          schema={"type": "object",
                  "properties": {"command": {"type": "string"}},
                  "required": ["command"]})
def shell_start(command):
    if not isinstance(command, str) or not command.strip():
        raise ToolError("shell_start: `command` must be a non-empty string")
    runner = shell_exec.current_runner()
    start_directory = runner.working_directory()
    try:
        job_id = shell_exec.JOBS.start(command, runner=runner)
    except shell_exec.JobError as exc:
        raise ToolError(f"shell_start: {exc}")
    return (f"Started background job {job_id} in {start_directory}. "
            f'shell_status(job_id="{job_id}") reads its output.')


@register("shell_status", danger="read",
          description=("State and latest output of a background job started with shell_start. "
                       "Without a job_id it lists all jobs."),
          schema={"type": "object", "properties": {"job_id": {"type": "string"}}})
def shell_status(job_id=None):
    if not job_id:
        jobs = shell_exec.JOBS.listing()
        return "\n".join(_job_line(job) for job in jobs) or "(no background jobs)"
    try:
        job = shell_exec.JOBS.status(job_id)
    except shell_exec.JobError as exc:
        raise ToolError(f"shell_status: {exc}")
    return _job_line(job) + "\n" + (job["output"].strip() or "(no output yet)")


@register("shell_kill", danger="write",
          description="Stop a background job started with shell_start.",
          schema={"type": "object", "properties": {"job_id": {"type": "string"}},
                  "required": ["job_id"]})
def shell_kill(job_id):
    try:
        job = shell_exec.JOBS.kill(job_id)
    except shell_exec.JobError as exc:
        raise ToolError(f"shell_kill: {exc}")
    return "Stopped. " + _job_line(job)


def _job_line(job):
    state = "running" if job["state"] == "running" else f"exited with {job['returncode']}"
    return f"{job['id']}  {state}  {job['seconds']}s  {job['command'][:120]}"


# ---------- files ----------
READ_FILE_LINES = 400
READ_FILE_CHARS = 10000


def resolve_path(path):
    expanded = os.path.expanduser(str(path))
    if not os.path.isabs(expanded):
        expanded = os.path.join(shell_exec.current_runner().working_directory(), expanded)
    return os.path.normpath(expanded)


def guard_path(tool, path, write=False):
    resolved = resolve_path(path)
    reason = permissions.path_denied_reason(resolved, write=write)
    if reason:
        raise ToolError(f"{tool}: {resolved} {reason}")
    return resolved


@register("read_file", danger="read",
          description=("Read a text file. A long file comes one page at a time: `offset` "
                       "is the first line (1-based), `limit` the number of lines."),
          schema={"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "offset": {"type": "integer", "minimum": 1},
                                 "limit": {"type": "integer", "minimum": 1, "maximum": 2000}},
                  "required": ["path"]})
def read_file(path, offset=1, limit=READ_FILE_LINES):
    resolved = guard_path("read_file", path)
    if not os.path.isfile(resolved):
        raise ToolError(f"read_file: not a file: {resolved}")
    for name, value in (("offset", offset), ("limit", limit)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ToolError(f"read_file: {name} must be a positive integer")
    with open(resolved, "rb") as handle:
        if b"\0" in handle.read(8192):
            raise ToolError(f"read_file: {resolved} is a binary file "
                            f"({os.path.getsize(resolved)} bytes)")
    page, used, total, cut = [], 0, 0, False
    with open(resolved, "r", encoding="utf-8", errors="replace") as handle:
        for total, line in enumerate(handle, start=1):
            if total < offset or len(page) >= limit or used >= READ_FILE_CHARS:
                continue
            if page and used + len(line) > READ_FILE_CHARS:
                used = READ_FILE_CHARS
                continue
            cut = cut or len(line) > READ_FILE_CHARS
            page.append(line[:READ_FILE_CHARS])
            used += len(line)
    if total and offset > total:
        raise ToolError(f"read_file: {resolved} has only {total} lines")
    last = offset + len(page) - 1
    body = "".join(page)
    if offset == 1 and last >= total and not cut:
        return body
    notes = [f"lines {offset}-{last} of {total}"]
    if last < total:
        notes.append(f"continue with offset={last + 1}")
    if cut:
        notes.append(f"a line longer than {READ_FILE_CHARS} characters was cut")
    return f"[{resolved}: {'; '.join(notes)}]\n{body}"


@register("list_dir", danger="read",
          description="List the entries of a directory.",
          schema={"type": "object",
                  "properties": {"path": {"type": "string"}},
                  "required": ["path"]})
def list_dir(path):
    resolved = guard_path("list_dir", path)
    if not os.path.isdir(resolved):
        raise ToolError(f"list_dir: not a directory: {resolved}")
    entries = sorted(os.listdir(resolved))
    marked = [e + ("/" if os.path.isdir(os.path.join(resolved, e)) else "")
              for e in entries]
    return "\n".join(marked) or "(empty)"


# ---------- web ----------
DDG_URL = "https://html.duckduckgo.com/html/"
BROWSER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
                 "(KHTML, like Gecko) Version/17.0 Safari/605.1.15")
WEB_PAGE_CHARS = 10000


def _search_duckduckgo(query):
    raw = _http_get(f"{DDG_URL}?{urllib.parse.urlencode({'q': query})}",
                    headers={"User-Agent": BROWSER_AGENT})
    return web_text.parse_duckduckgo(raw)


@register("web_search", danger="read",
          description=("Search the web via DuckDuckGo. Returns titles, URLs and snippets; "
                       "read a result with web_fetch."),
          schema={"type": "object",
                  "properties": {"query": {"type": "string"},
                                 "max_results": {"type": "integer", "minimum": 1, "maximum": 20}},
                  "required": ["query"]})
def web_search(query, max_results=8):
    try:
        results = _search_duckduckgo(query)
    except OSError as exc:
        raise ToolError(f"web_search: unreachable ({exc})")
    except (ToolError, ValueError) as exc:
        raise ToolError(f"web_search: {exc}")
    if not results:
        raise ToolError("web_search: no results")
    shown = results[:max(1, min(int(max_results), 20))]
    return "[via duckduckgo]\n\n" + "\n\n".join(
        f"{r.get('title', '')}\n{r.get('url', '')}\n{r.get('content', '')}"
        for r in shown)


@register("web_fetch", danger="read",
          description=("Fetch a URL and return its readable text — HTML is converted and "
                       "the page's links are listed at the end. Pass `offset` for next page."),
          schema={"type": "object",
                  "properties": {"url": {"type": "string"},
                                 "offset": {"type": "integer", "minimum": 0},
                                 "max_chars": {"type": "integer", "minimum": 500,
                                               "maximum": WEB_PAGE_CHARS}},
                  "required": ["url"]})
def web_fetch(url, offset=0, max_chars=WEB_PAGE_CHARS):
    parts = urllib.parse.urlsplit(str(url))
    if parts.scheme not in ("http", "https"):
        raise ToolError(f"web_fetch: only http(s) URLs, got {parts.scheme!r}")
    for name, value in (("offset", offset), ("max_chars", max_chars)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ToolError(f"web_fetch: {name} must be a non-negative integer")
    raw = _http_get(str(url), headers={"User-Agent": BROWSER_AGENT})
    text = (web_text.html_to_text(raw, base_url=str(url))
            if web_text.looks_like_html(raw) else raw)
    page = text[offset:offset + max(500, min(max_chars, WEB_PAGE_CHARS))]
    end = offset + len(page)
    if offset == 0 and end >= len(text):
        return page
    more = f"; continue with offset={end}" if end < len(text) else ""
    return f"[characters {offset}-{end} of {len(text)}{more}]\n{page}"


# ---------- curated MCP web/browser tools ----------
def _mcp(server, tool, arguments):
    import mcp_bridge

    try:
        return mcp_bridge.call(server, tool, arguments)
    except mcp_bridge.MCPUnavailable as exc:
        raise ToolError(str(exc)) from None


def _mcp_url(url):
    import mcp_bridge

    try:
        return mcp_bridge.http_url(url)
    except mcp_bridge.MCPUnavailable as exc:
        raise ToolError(str(exc)) from None


@register("exa_search", danger="read",
          description="Search the public web with Exa and return source URLs and summaries.",
          schema={"type": "object", "properties": {
              "query": {"type": "string", "minLength": 1, "maxLength": 512},
              "num_results": {"type": "integer", "minimum": 1, "maximum": 10}},
              "required": ["query"]})
def exa_search(query, num_results=5):
    if not isinstance(query, str) or not 1 <= len(query) <= 512:
        raise ToolError("exa_search: query must be 1-512 characters")
    if type(num_results) is not int or not 1 <= num_results <= 10:
        raise ToolError("exa_search: num_results must be 1-10")
    return _mcp("exa", "web_search_exa", {"query": query, "numResults": num_results})


@register("exa_fetch", danger="read",
          description="Read a public webpage as clean text with Exa.",
          schema={"type": "object", "properties": {
              "url": {"type": "string"}}, "required": ["url"]})
def exa_fetch(url):
    return _mcp("exa", "web_fetch_exa",
                {"urls": [_mcp_url(url)], "maxCharacters": MAX_OUTPUT_CHARS})


@register("scrapling_get", danger="read",
          description="Extract a webpage through Scrapling MCP; returns bounded page content.",
          schema={"type": "object", "properties": {
              "url": {"type": "string"}}, "required": ["url"]})
def scrapling_get(url):
    return _mcp("scrapling", "get", {"url": _mcp_url(url)})


@register("browser_read", danger="read",
          description="Read a public webpage with agent-browser MCP.",
          schema={"type": "object", "properties": {
              "url": {"type": "string"}}, "required": ["url"]})
def browser_read(url):
    return _mcp("agent-browser", "agent_browser_read", {"url": _mcp_url(url)})


@register("browser_open", danger="write",
          description="Open a URL in Ayra's isolated agent-browser session.",
          schema={"type": "object", "properties": {
              "url": {"type": "string"}}, "required": ["url"]})
def browser_open(url):
    return _mcp("agent-browser", "agent_browser_open", {"url": _mcp_url(url)})


@register("browser_snapshot", danger="read",
          description="Read an accessibility snapshot of Ayra's browser session.",
          schema={"type": "object", "properties": {}})
def browser_snapshot():
    return _mcp("agent-browser", "agent_browser_snapshot", {})


@register("browser_click", danger="write",
          description="Click a current browser snapshot ref or CSS selector.",
          schema={"type": "object", "properties": {
              "selector": {"type": "string", "minLength": 1, "maxLength": 512}},
              "required": ["selector"]})
def browser_click(selector):
    if not isinstance(selector, str) or not 1 <= len(selector) <= 512:
        raise ToolError("browser_click: invalid selector")
    return _mcp("agent-browser", "agent_browser_click", {"selector": selector})


@register("browser_fill", danger="write",
          description="Fill a field in Ayra's browser session.",
          schema={"type": "object", "properties": {
              "selector": {"type": "string", "minLength": 1, "maxLength": 512},
              "text": {"type": "string", "maxLength": 4000}},
              "required": ["selector", "text"]})
def browser_fill(selector, text):
    if (not isinstance(selector, str) or not 1 <= len(selector) <= 512
            or not isinstance(text, str) or len(text) > 4000):
        raise ToolError("browser_fill: invalid selector or text")
    return _mcp("agent-browser", "agent_browser_fill",
                {"selector": selector, "text": text})


@register("browser_get_url", danger="read",
          description="Read the current URL in Ayra's browser session.",
          schema={"type": "object", "properties": {}})
def browser_get_url():
    return _mcp("agent-browser", "agent_browser_get_url", {})


import file_tools  # noqa: E402,F401  registers write_file, edit_file, find_files, search_files
import screen_tools  # noqa: E402,F401  registers screen_read, screenshot, ui_click, ui_type, ui_key, app_open
import memory_tools  # noqa: E402,F401  registers remember, forget, recall
import task_tools  # noqa: E402,F401  registers schedule_task, list_tasks, cancel_task
import subagents  # noqa: E402,F401  registers delegate, delegate_cursors
import ui_control  # noqa: E402,F401  registers ui_* and cursor_* (virtual cursors)
