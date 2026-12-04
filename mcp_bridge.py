"""Curated pure-stdlib MCP stdio client for Ayra's Mac browser and web tools.

Speaks MCP JSON-RPC 2.0 over newline-delimited stdio using only Python's
standard library (zero third-party `mcp`/`pydantic`/`anyio` dependencies so the
Universal2 macOS bundle runs natively on both Intel x86_64 and Apple Silicon).
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


class MCPUnavailable(RuntimeError):
    """The requested curated MCP tool could not return a verified result."""


@dataclass(frozen=True)
class Server:
    command: str
    args: tuple[str, ...]
    allowed: frozenset[str]
    timeout: int = 35


SERVERS = {
    "exa": Server(
        "exa-mcp-server", (),
        frozenset({"web_search_exa", "web_fetch_exa"}),
    ),
    "scrapling": Server(
        "scrapling", ("mcp",),
        frozenset({"get", "fetch"}),
    ),
    "agent-browser": Server(
        "agent-browser", ("mcp",),
        frozenset({"agent_browser_read", "agent_browser_open", "agent_browser_snapshot",
                   "agent_browser_click", "agent_browser_fill", "agent_browser_get_url",
                   "agent_browser_close"}),
    ),
}
MAX_RESULT_CHARS = 4000
MAX_ARGUMENT_BYTES = 16384
_HEALTH_CACHE = {}
HEALTH_TTL_SECONDS = 60
FIRST_CHECK_WAIT_SECONDS = 6
_REFRESHING = {}
_REFRESH_LOCK = threading.Lock()


def _search_path():
    extra = [str(Path.home() / ".local/bin"), str(Path.home() / ".npm-global/bin"),
             "/opt/homebrew/bin", "/usr/local/bin"]
    current = os.environ.get("PATH", "")
    parts = extra + ([current] if current else [])
    return os.pathsep.join(parts)


def _resolve_command(command):
    p = Path(command)
    if p.is_file():
        return str(p)
    return shutil.which(command, path=_search_path())


def _precondition(server_name):
    spec = SERVERS.get(server_name)
    if spec is None or not _resolve_command(spec.command):
        return False
    if server_name == "exa" and not os.environ.get("EXA_API_KEY"):
        return False
    return True


def _server_env(server_name):
    env = os.environ.copy()
    env["PATH"] = _search_path()
    if server_name == "scrapling":
        env["PYTHONPATH"] = ""
    if server_name == "agent-browser":
        env["AGENT_BROWSER_SESSION"] = "ayra-standby"
    return env


class _StdioMcpClient:
    """Minimal synchronous JSON-RPC 2.0 client over stdio."""

    def __init__(self, command, args, env, timeout=15):
        self._proc = subprocess.Popen(
            [command, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        self._lines = queue.Queue()
        self._next_id = 0
        self._timeout = float(timeout)
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self):
        try:
            stdout = self._proc.stdout
            if stdout is None:
                return
            for raw in iter(stdout.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self._lines.put(line)
        except Exception:
            pass
        finally:
            self._lines.put(None)

    def _send(self, payload):
        assert self._proc.stdin is not None
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self._proc.stdin.write(data)
        self._proc.stdin.flush()

    def request(self, method, params=None, timeout=None):
        self._next_id += 1
        req_id = self._next_id
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        deadline = time.monotonic() + float(self._timeout if timeout is None else timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"MCP request timed out: {method}")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError(f"MCP request timed out: {method}") from None
            if line is None:
                raise MCPUnavailable("MCP server closed stdout unexpectedly")
            try:
                resp = json.loads(line)
            except ValueError:
                continue
            if not isinstance(resp, dict) or resp.get("id") != req_id:
                continue
            if "error" in resp and resp["error"] is not None:
                err = resp["error"]
                detail = err.get("message") if isinstance(err, dict) else str(err)
                raise MCPUnavailable(f"MCP error: {detail}")
            return resp.get("result") or {}

    def initialize(self):
        self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "ayra-pet", "version": "1.1.3"},
            },
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def list_tools(self, cursor=None):
        params = {"cursor": cursor} if cursor else {}
        return self.request("tools/list", params)

    def call_tool(self, name, arguments):
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def close(self):
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except Exception:
            pass
        try:
            self._proc.terminate()
            self._proc.wait(timeout=1.5)
        except Exception:
            try:
                self._proc.kill()
                self._proc.wait(timeout=1.0)
            except Exception:
                pass


def _open_client(server_name, timeout):
    spec = SERVERS[server_name]
    cmd = _resolve_command(spec.command)
    if not cmd:
        raise MCPUnavailable("MCP command not found")
    client = _StdioMcpClient(cmd, spec.args, _server_env(server_name), timeout=timeout)
    try:
        client.initialize()
        return client
    except Exception:
        client.close()
        raise


def _discover(server_name):
    client = _open_client(server_name, timeout=6.0)
    names = set()
    try:
        cursor = None
        for _page in range(5):
            listed = client.list_tools(cursor=cursor)
            for tool in listed.get("tools") or ():
                if isinstance(tool, dict) and tool.get("name"):
                    names.add(str(tool["name"]))
            cursor = listed.get("nextCursor")
            if not cursor:
                break
    finally:
        client.close()
    return names


def _check(server_name):
    try:
        names = _discover(server_name)
    except Exception:
        names = set()
    _HEALTH_CACHE[server_name] = (time.monotonic(), names)
    return names


def _refresh_later(server_name):
    with _REFRESH_LOCK:
        running = _REFRESHING.get(server_name)
        if running is not None:
            return running
        done = threading.Event()
        running = _REFRESHING[server_name] = (done, time.monotonic())

    def run():
        try:
            _check(server_name)
        finally:
            with _REFRESH_LOCK:
                _REFRESHING.pop(server_name, None)
            done.set()

    threading.Thread(target=run, name=f"mcp-health-{server_name}", daemon=True).start()
    return running


def prewarm():
    """Start background discovery for available MCP servers without blocking launch."""
    started = []
    for server_name in SERVERS:
        if server_name not in _HEALTH_CACHE and _precondition(server_name):
            _refresh_later(server_name)
            started.append(server_name)
    return started


def available(server_name, tool_name=None):
    if not _precondition(server_name):
        return False
    cached = _HEALTH_CACHE.get(server_name)
    if cached is None:
        for other in SERVERS:
            if other != server_name and other not in _HEALTH_CACHE and _precondition(other):
                _refresh_later(other)
        done, started = _refresh_later(server_name)
        remaining = FIRST_CHECK_WAIT_SECONDS - (time.monotonic() - started)
        if remaining > 0:
            done.wait(remaining)
        cached = _HEALTH_CACHE.get(server_name)
        if cached is None:
            return False
    elif time.monotonic() - cached[0] >= HEALTH_TTL_SECONDS:
        _refresh_later(server_name)
    names = cached[1]
    return (tool_name in names if tool_name is not None
            else bool(names & SERVERS[server_name].allowed))


def http_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048:
        raise MCPUnavailable("URL must be 1-2048 characters")
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        raise MCPUnavailable("URL is invalid") from None
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise MCPUnavailable("only http(s) URLs without embedded credentials are allowed")
    return value


def _render(result):
    if isinstance(result, dict):
        is_error = bool(result.get("isError"))
        content = result.get("content") or ()
        structured = result.get("structuredContent")
    else:
        is_error = bool(getattr(result, "isError", False))
        content = getattr(result, "content", None) or ()
        structured = getattr(result, "structuredContent", None)
    if is_error:
        raise MCPUnavailable("MCP tool returned an error")
    parts = []
    for block in content:
        if isinstance(block, dict):
            btype, text = block.get("type"), block.get("text")
        else:
            btype, text = getattr(block, "type", None), getattr(block, "text", None)
        if btype == "text" and isinstance(text, str):
            parts.append(text)
    if not parts and structured is not None:
        parts = [json.dumps(structured, ensure_ascii=False)]
    if not parts:
        raise MCPUnavailable("MCP tool returned no text result")
    return "\n".join(parts)[:MAX_RESULT_CHARS]


def _invoke(server_name, tool_name, args):
    spec = SERVERS[server_name]
    client = _open_client(server_name, timeout=float(spec.timeout - 5))
    try:
        cursor = None
        for _page in range(5):
            listed = client.list_tools(cursor=cursor)
            tools_list = listed.get("tools") or ()
            if any(isinstance(t, dict) and t.get("name") == tool_name for t in tools_list):
                break
            cursor = listed.get("nextCursor")
            if not cursor:
                raise MCPUnavailable("MCP server did not advertise the selected tool")
        else:
            raise MCPUnavailable("MCP tool list exceeded page limit")
        result = client.call_tool(tool_name, args)
        return _render(result)
    finally:
        client.close()


def call(server_name, tool_name, args):
    spec = SERVERS.get(server_name)
    if spec is None or tool_name not in spec.allowed or not _precondition(server_name):
        raise MCPUnavailable("MCP tool is not available")
    if not isinstance(args, dict):
        raise MCPUnavailable("MCP arguments must be an object")
    try:
        encoded = json.dumps(args, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise MCPUnavailable("MCP arguments are invalid JSON") from None
    if len(encoded.encode()) > MAX_ARGUMENT_BYTES:
        raise MCPUnavailable("MCP arguments exceed the limit")
    try:
        return _invoke(server_name, tool_name, args)
    except MCPUnavailable:
        raise
    except (Exception, TimeoutError):
        raise MCPUnavailable(f"{server_name} MCP call did not complete") from None
