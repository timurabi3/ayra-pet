#!/usr/bin/env python3
"""Tool permission gate and safety denylist for Ayra Pet.

Three modes:

    auto      (default) reads and writes run without prompting
    ask       reads run; writes wait for Run / Skip in the bubble
    readonly  writes are refused

The denylist below applies in every mode, including `auto`.
"""
import collections
import os
import re
import threading

MODES = ("auto", "ask", "readonly")
DEFAULT_MODE = "auto"

# action: allow | ask | deny. grant: what Run gives the conversation, if anything.
Decision = collections.namedtuple("Decision", "action reason grant", defaults=(None,))


def normalise_mode(mode):
    """Unknown or missing values fall back to `ask`, never to `auto` — a typo in
    the config must not silently grant more than it asked for."""
    if isinstance(mode, str) and mode.strip().lower() in MODES:
        return mode.strip().lower()
    return "ask"


# A path whose recursive destruction is never a legitimate agent action.
_TARGET = (r"(?:/|~/?|\$HOME/?"
           r"|/(?:var|etc|usr|bin|sbin|opt|private|system|library|applications|volumes)(?:/\S*)?"
           r"|/users/[^/\s]+/?)")

# Each entry: (compiled pattern, what to tell the user). Matched against the
# command lowercased with runs of whitespace collapsed.
_DENY = [
    (re.compile(r"\bsudo\b"),
     "runs as root (sudo)"),
    (re.compile(r"\|\s*(?:sudo\s+)?(?:ba|z|k|da|fi)?sh\b"),
     "pipes a download straight into a shell"),
    (re.compile(r":\(\)\s*\{|:\|:&"),
     "fork bomb"),
    (re.compile(r"\bmkfs"),
     "formats a filesystem"),
    (re.compile(r"\bdiskutil\s+(?:erase|partition|reformat)"),
     "erases or repartitions a disk"),
    (re.compile(r"\bdd\b[^;|&]*\bof=/dev/"),
     "writes raw bytes to a device"),
    (re.compile(r">\s*/dev/(?:disk|r?disk|sd|nvme|hd)"),
     "redirects output onto a raw device"),
    (re.compile(r"\brm\b[^;|&]*?\s-\S*r\S*\s+(?:-\S+\s+)*" + _TARGET + r"(?:\s|$)"),
     "recursively deletes a system or home directory"),
    (re.compile(r"\bchmod\b[^;|&]*?\s-\S*r\S*\s+\S+\s+" + _TARGET + r"(?:\s|$)"),
     "recursively changes permissions on a system or home directory"),
    # Credential spelunking: a model hunting for tokens/keys (grep over auth
    # files, .env files, keychains, ssh keys) is never a legitimate pet action —
    # the tools it needs are already wired with their own credentials.
    (re.compile(r"(?:grep|rg|find|ls|cat|head|tail|sed|awk|strings)\b[^;|&]*"
                r"(?:\.env|\.ssh|id_rsa|id_ed25519|authorized_keys|known_hosts"
                r"|\.aws|credentials|secrets?\.(?:yml|yaml|json|txt)"
                r"|\.netrc|\.git-credentials|\.kube|passwd|shadow"
                r"|keychain|\.gnupg|\.claude-secrets\.local)"),
     "reads credential or secret files"),
    # Searching for auth tokens or API keys is denied even without naming a file.
    (re.compile(r"(?:grep|rg|find)\b[^;|&]*"
                r"(?:api[_-]?key|access[_-]?token|auth[_-]?token|bearer|secret[_-]?key)"),
     "searches for API auth material"),
    (re.compile(r"\bsecurity\s+(?:find|dump)-generic-password\b"),
     "dumps a Keychain secret"),
    (re.compile(r"\bsecurity\s+find-internet-password\b"),
     "dumps a Keychain secret"),
    # Delayed agent resumes use the dedicated, in-process Accessibility adapter
    # with target binding and post-send verification.  A generic osascript
    # attempt cannot establish either property and historically ran under the
    # wrong TCC identity, so it is never an acceptable fallback.
    (re.compile(r"\b(?:osascript|cliclick)\b|\bsystem\s+events\b"),
     "uses unverified macOS accessibility automation"),
]

# read_file paths that are never a legitimate agent read. Shell greps for these
# are denied above; this closes the direct-file route through read_file.
_CREDENTIAL_PATH = re.compile(
    r"(?:^|/)(?:\.env[^/]*|\.ssh/|id_rsa|id_ed25519|authorized_keys|known_hosts"
    r"|\.aws/|credentials|\.netrc|\.git-credentials|\.kube/|\.gnupg/"
    r"|auth_token[^/]*|secrets?\.(?:yml|yaml|json|txt)"
    r"|\.claude-secrets\.local)$", re.IGNORECASE)

SHELL_TOOLS = ("shell", "shell_start")
READ_FILE_TOOLS = frozenset({"read_file", "list_dir", "find_files", "search_files"})
WRITE_FILE_TOOLS = frozenset({"write_file", "edit_file"})

# The first look at the screen in a conversation always asks once for consent.
# ui_control's reads look at the screen as well.
SCREEN_TOOLS = frozenset({"screen_read", "screenshot",
                          "ui_windows", "ui_inspect", "ui_zoom", "ui_wait_for"})
SCREEN_GRANT = "screen"

# A REAL cursor action (confirm=true) lands in another program, so it needs this
# conversation's consent for that app, asked once per app in EVERY mode — auto
# included — and refused in readonly. A dry run posts nothing and runs like a read.
# ui_control sets `ui_gate`: (tool, args) -> {"grant", "label"} | {"deny": reason} | None.
UI_ACTION_TOOLS = frozenset({"cursor_click", "cursor_move", "cursor_drag", "cursor_scroll",
                             "cursor_type", "cursor_key", "cursor_batch", "ui_selftest"})
ui_gate = None

# The consents of the conversation whose tool is running on this thread, so a tool
# that starts helpers (subagents.delegate_cursors) can hand them the app grants.
_call = threading.local()


def set_call_grants(grants):
    _call.grants = grants


def call_grants():
    return getattr(_call, "grants", None)

# Directories no file tool reads or writes.
_PRIVATE_DIRS = (".ssh", ".gnupg", ".aws", ".kube", "Library/Keychains")
# Places a file tool never writes. ~/Library is not /Library.
_SYSTEM_ROOTS = ("/System", "/Library", "/usr", "/bin", "/sbin", "/etc", "/var/db",
                 "/private/etc", "/private/var/db")
_SYSTEM_EXCEPTIONS = ("/usr/local",)


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def path_denied_reason(path, write=False, home=None):
    """Why a file tool may not touch `path`, or "" when it may.

    Tools pass an absolute path; the gate passes whatever the model wrote, so
    `~` is expanded here and a relative path is judged by its name alone.
    Symlinks are followed: a link into ~/.ssh is ~/.ssh.
    """
    if not isinstance(path, str) or not path.strip():
        return "is not a path"
    home = os.path.realpath(home or os.path.expanduser("~"))
    expanded = os.path.expanduser(path.strip())
    candidates = [expanded]
    if os.path.isabs(expanded):
        candidates.append(os.path.realpath(expanded))
    for candidate in candidates:
        if _CREDENTIAL_PATH.search(candidate):
            return "is a credential or secret file"
        if any(_inside(candidate, os.path.join(home, private)) for private in _PRIVATE_DIRS):
            return "is inside a private key or credential directory"
        if (write and any(_inside(candidate, root) for root in _SYSTEM_ROOTS)
                and not any(_inside(candidate, ok) for ok in _SYSTEM_EXCEPTIONS)):
            return "is a system location"
    return ""


def denied_reason(command):
    """The reason this shell command is refused, or "" if it is allowed."""
    if not isinstance(command, str):
        return "no command given"
    normalised = re.sub(r"\s+", " ", command.strip().lower())
    if not normalised:
        return "no command given"
    for pattern, reason in _DENY:
        if pattern.search(normalised):
            return reason
    return ""


def decide(mode, danger, tool_name, args, grants=()):
    """Whether this call runs, waits for approval, or is refused.

    `danger` is the tool's own declaration ("read" or "write") from tools.py.
    The denylist is consulted first and outranks the mode entirely.
    `grants` are the consents this conversation already holds.
    """
    mode = normalise_mode(mode)
    args = args or {}

    if tool_name in SHELL_TOOLS:
        reason = denied_reason(args.get("command"))
        if reason:
            return Decision("deny", reason)

    if tool_name in READ_FILE_TOOLS or tool_name in WRITE_FILE_TOOLS:
        path = args.get("path")
        if isinstance(path, str) and path.strip():
            reason = path_denied_reason(path, write=tool_name in WRITE_FILE_TOOLS)
            if reason:
                return Decision("deny", f"{path} {reason}")

    if tool_name in UI_ACTION_TOOLS:
        if args.get("confirm") is not True:
            return Decision("allow", "")             # a dry run posts nothing
        if mode == "readonly":
            return Decision("deny", "read-only mode is on")
        need = ui_gate(tool_name, args) if ui_gate is not None else None
        if need and need.get("deny"):
            return Decision("deny", need["deny"])
        if need and need.get("grant") not in (grants or ()):
            return Decision("ask", f"lets Ayra's cursor click and type in {need['label']}",
                            need["grant"])
        return Decision("allow", "")

    if tool_name in SCREEN_TOOLS and SCREEN_GRANT not in (grants or ()):
        return Decision("ask", "looks at your screen", SCREEN_GRANT)

    if danger == "read":
        return Decision("allow", "")
    if mode == "auto":
        return Decision("allow", "")
    if mode == "readonly":
        return Decision("deny", "read-only mode is on")
    return Decision("ask", "")
