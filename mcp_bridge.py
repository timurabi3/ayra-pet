"""Curated MCP stdio client for Ayra's Mac browser and web tools.

Only exact server/tool pairs listed here can be invoked. Each call performs a
fresh protocol handshake and verifies the advertised tool name; one broken
server does not remove the other servers or the local scheduler.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from datetime import timedelta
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


def _precondition(server_name):
    spec = SERVERS.get(server_name)
    if spec is None or not Path(spec.command).is_file():
        return False
    # Exa starts and advertises tools without a key, then fails on every real
    # query. Do not offer it to the model unless this process can authenticate.
    if server_name == "exa" and not os.environ.get("EXA_API_KEY"):
        return False
    return True


def _params(server_name):
    from mcp import StdioServerParameters

    spec = SERVERS[server_name]
    env = os.environ.copy()
    # launchd gives the Pet only /usr/bin:/bin:/usr/sbin:/sbin. Exa's
    # /usr/bin/env node shebang (and browser child processes) need the local
    # Node installation even though interactive-shell handshakes work.
    search_path = [str(Path.home() / ".local/bin"), "/opt/homebrew/bin"]
    env["PATH"] = os.pathsep.join(search_path + [env.get("PATH", "")])
    if server_name == "scrapling":
        env["PYTHONPATH"] = ""
    if server_name == "agent-browser":
        env["AGENT_BROWSER_SESSION"] = "ayra-standby"
    return StdioServerParameters(command=spec.command, args=list(spec.args), env=env)


async def _discover(server_name):
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    names = set()
    with open(os.devnull, "w") as errors:
        async with stdio_client(_params(server_name), errlog=errors) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                cursor = None
                for _page in range(5):
                    listed = await session.list_tools(cursor=cursor)
                    names.update(tool.name for tool in listed.tools)
                    cursor = listed.nextCursor
                    if not cursor:
                        break
    return names


def available(server_name, tool_name=None):
    if not _precondition(server_name):
        return False
    cached = _HEALTH_CACHE.get(server_name)
    if cached and time.monotonic() - cached[0] < HEALTH_TTL_SECONDS:
        names = cached[1]
    else:
        try:
            names = asyncio.run(asyncio.wait_for(_discover(server_name), timeout=6))
        except Exception:
            names = set()
        _HEALTH_CACHE[server_name] = (time.monotonic(), names)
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
    if result.isError:
        raise MCPUnavailable("MCP tool returned an error")
    parts = [block.text for block in result.content
             if getattr(block, "type", None) == "text" and isinstance(block.text, str)]
    if not parts and result.structuredContent is not None:
        parts = [json.dumps(result.structuredContent, ensure_ascii=False)]
    if not parts:
        raise MCPUnavailable("MCP tool returned no text result")
    return "\n".join(parts)[:MAX_RESULT_CHARS]


async def _invoke(server_name, tool_name, args):
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    spec = SERVERS[server_name]
    with open(os.devnull, "w") as errors:
        async with stdio_client(_params(server_name), errlog=errors) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                cursor = None
                for _page in range(5):
                    listed = await session.list_tools(cursor=cursor)
                    if any(tool.name == tool_name for tool in listed.tools):
                        break
                    cursor = listed.nextCursor
                    if not cursor:
                        raise MCPUnavailable("MCP server did not advertise the selected tool")
                else:
                    raise MCPUnavailable("MCP tool list exceeded page limit")
                result = await session.call_tool(
                    tool_name, args, read_timeout_seconds=timedelta(seconds=spec.timeout - 5))
                return _render(result)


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
        return asyncio.run(asyncio.wait_for(
            _invoke(server_name, tool_name, args), timeout=spec.timeout))
    except MCPUnavailable:
        raise
    except (Exception, TimeoutError):
        raise MCPUnavailable(f"{server_name} MCP call did not complete") from None
