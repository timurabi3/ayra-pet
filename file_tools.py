#!/usr/bin/env python3
"""Writing, editing and finding files — the half of file work the pet lacked.

Until 2026-10-11 the only way to change a file was a shell heredoc, and the
only way to look for one was `find` through a shell whose denylist refuses half
of the obvious greps. These are ordinary registry tools (tools.register): the
agent loop, the permission gate and the transcript need no change.

Every path goes through tools.guard_path, so the protected locations in
permissions.py hold here even for a caller that skipped the gate.
"""
import difflib
import fnmatch
import os
import re
import tempfile
import time

import permissions
import tools
from tools import ToolError, register

TOOL_NAMES = ("write_file", "edit_file", "find_files", "search_files")
MAX_EDIT_BYTES = 2_000_000
MAX_SEARCH_BYTES = 1_000_000
FIND_LIMIT = 200
SEARCH_LIMIT = 100
FIND_SECONDS = 5.0
SEARCH_SECONDS = 8.0
LINE_CLIP = 240
DIFF_LINES = 40
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__",
                       ".mypy_cache", ".ruff_cache", ".pytest_cache", ".tox",
                       "DerivedData", ".Trash"})


class _OutOfTime(Exception):
    """A walk reached its time budget."""


# ---------- write ----------

@register("write_file", danger="write",
          description=("Create a text file or replace its whole content. Parent "
                       "directories are created. To change part of a file use edit_file."),
          schema={"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "content": {"type": "string"}},
                  "required": ["path", "content"]})
def write_file(path, content):
    if not isinstance(content, str):
        raise ToolError("write_file: `content` must be a string")
    shown = tools.guard_path("write_file", path, write=True)
    target = os.path.realpath(shown) if os.path.islink(shown) else shown
    if os.path.isdir(target):
        raise ToolError(f"write_file: {shown} is a directory")
    previous = os.path.getsize(target) if os.path.isfile(target) else None
    os.makedirs(os.path.dirname(target) or "/", exist_ok=True)
    _atomic_write(target, content)
    lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    verb = (f"Created {shown}" if previous is None
            else f"Overwrote {shown} (was {previous} bytes)")
    return f"{verb}: {len(content.encode('utf-8'))} bytes, {lines} lines."


def _atomic_write(target, text):
    """Write beside the target, then rename over it: a crash mid-write leaves
    the old file, never half of the new one. An existing file keeps its mode; a
    new one gets what `open()` would have given it, not mkstemp's 0600."""
    try:
        mode = os.stat(target).st_mode & 0o7777
    except OSError:
        mask = os.umask(0)
        os.umask(mask)
        mode = 0o666 & ~mask
    handle, temporary = tempfile.mkstemp(prefix=".ayra-", dir=os.path.dirname(target) or ".")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


# ---------- edit ----------

@register("edit_file", danger="write",
          description=("Replace an exact piece of text in a file. `old_text` must occur "
                       "exactly once unless replace_all is true — read the file first and "
                       "copy the text, whitespace included."),
          schema={"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "old_text": {"type": "string"},
                                 "new_text": {"type": "string"},
                                 "replace_all": {"type": "boolean"}},
                  "required": ["path", "old_text", "new_text"]})
def edit_file(path, old_text, new_text, replace_all=False):
    if not isinstance(old_text, str) or not old_text:
        raise ToolError("edit_file: `old_text` must be a non-empty string")
    if not isinstance(new_text, str):
        raise ToolError("edit_file: `new_text` must be a string")
    if old_text == new_text:
        raise ToolError("edit_file: old_text and new_text are the same")
    shown = tools.guard_path("edit_file", path, write=True)
    target = os.path.realpath(shown) if os.path.islink(shown) else shown
    if not os.path.isfile(target):
        raise ToolError(f"edit_file: not a file: {shown}")
    before = _read_for_edit(target)
    count = before.count(old_text)
    if count == 0:
        raise ToolError(f"edit_file: old_text was not found in {shown}. Read the file and "
                        "copy the text exactly, whitespace included.")
    if count > 1 and not replace_all:
        raise ToolError(f"edit_file: old_text matches {count} places in {shown}. Add "
                        "surrounding lines to make it unique, or set replace_all.")
    after = before.replace(old_text, new_text) if replace_all \
        else before.replace(old_text, new_text, 1)
    _atomic_write(target, after)
    done = count if replace_all else 1
    return (f"Edited {shown} ({done} replacement{'s' if done != 1 else ''}).\n"
            + _short_diff(before, after))


def _read_for_edit(target):
    if os.path.getsize(target) > MAX_EDIT_BYTES:
        raise ToolError(f"edit_file: {target} is larger than {MAX_EDIT_BYTES} bytes")
    with open(target, "rb") as handle:
        raw = handle.read()
    if b"\0" in raw[:8192]:
        raise ToolError(f"edit_file: {target} is a binary file")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"edit_file: {target} is not UTF-8 text")


def _short_diff(before, after):
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                      lineterm="", n=2))[2:]       # drop the ---/+++ lines
    if len(lines) > DIFF_LINES:
        lines = lines[:DIFF_LINES] + [f"… {len(lines) - DIFF_LINES} more diff lines"]
    return "\n".join(lines)


# ---------- find / search ----------

def _files_under(root, seconds):
    """Every file below `root`, skipping caches and ~/Library. Raises
    _OutOfTime once `seconds` have passed."""
    deadline = time.monotonic() + seconds
    library = os.path.join(os.path.realpath(os.path.expanduser("~")), "Library")
    for directory, subdirs, files in os.walk(root):
        subdirs[:] = sorted(
            name for name in subdirs
            if name not in SKIP_DIRS
            and not (name == "Library"
                     and os.path.realpath(os.path.join(directory, name)) == library))
        for name in sorted(files):
            if time.monotonic() > deadline:
                raise _OutOfTime()
            yield os.path.join(directory, name)


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


@register("find_files", danger="read",
          description=("Find files by name. `pattern` is a glob such as *.py or "
                       "test_*.py; with a / in it (src/*.py) it is matched against the "
                       "path below `path`. Newest first."),
          schema={"type": "object",
                  "properties": {"pattern": {"type": "string"},
                                 "path": {"type": "string",
                                          "description": "Directory to look in. Default: "
                                                         "the shell's working directory."}},
                  "required": ["pattern"]})
def find_files(pattern, path="."):
    if not isinstance(pattern, str) or not pattern.strip():
        raise ToolError("find_files: `pattern` must be a non-empty string")
    root = tools.guard_path("find_files", path)
    if not os.path.isdir(root):
        raise ToolError(f"find_files: not a directory: {root}")
    glob = pattern.strip()
    while glob.startswith("**/"):
        glob = glob[3:]
    by_path = "/" in glob
    found, note = [], ""
    try:
        for candidate in _files_under(root, FIND_SECONDS):
            name = os.path.relpath(candidate, root) if by_path else os.path.basename(candidate)
            if fnmatch.fnmatch(name, glob):
                found.append(candidate)
                if len(found) >= FIND_LIMIT * 5:
                    note = f"[more than {len(found)} matches — narrow the pattern or the path]"
                    break
    except _OutOfTime:
        note = f"[stopped after {FIND_SECONDS:.0f} s — narrow the path]"
    if not found:
        return f"No files match {pattern!r} under {root}." + (f"\n{note}" if note else "")
    found.sort(key=_mtime, reverse=True)
    if len(found) > FIND_LIMIT and not note:
        note = f"[showing the newest {FIND_LIMIT} of {len(found)} matches]"
    lines = [f"{root} ({len(found)} match{'es' if len(found) != 1 else ''}, newest first)"]
    lines += [os.path.relpath(item, root) for item in found[:FIND_LIMIT]]
    return "\n".join(lines + ([note] if note else []))


@register("search_files", danger="read",
          description=("Search file contents for a regular expression. Returns "
                       "path:line: text. `glob` (e.g. *.py) limits which files are read."),
          schema={"type": "object",
                  "properties": {"pattern": {"type": "string",
                                             "description": "A Python regular expression."},
                                 "path": {"type": "string",
                                          "description": "Directory or file. Default: the "
                                                         "shell's working directory."},
                                 "glob": {"type": "string"}},
                  "required": ["pattern"]})
def search_files(pattern, path=".", glob=None):
    try:
        regex = re.compile(pattern)
    except (re.error, TypeError) as exc:
        raise ToolError(f"search_files: bad regular expression: {exc}")
    root = tools.guard_path("search_files", path)
    if os.path.isfile(root):
        candidates, base = iter([root]), os.path.dirname(root)
    elif os.path.isdir(root):
        candidates, base = _files_under(root, SEARCH_SECONDS), root
    else:
        raise ToolError(f"search_files: no such file or directory: {root}")
    hits = []
    note = _collect(candidates, base, regex, glob, hits)
    if not hits:
        return f"No match for {pattern!r} under {root}." + (f"\n{note}" if note else "")
    return "\n".join(hits + ([note] if note else []))


def _collect(candidates, base, regex, glob, hits):
    """Fill `hits`; return the note explaining an early stop, or ""."""
    try:
        for candidate in candidates:
            if glob and not fnmatch.fnmatch(os.path.basename(candidate), glob):
                continue
            if permissions.path_denied_reason(candidate):
                continue                         # never quote a credential file
            for number, line in _matching_lines(candidate, regex):
                hits.append(f"{os.path.relpath(candidate, base)}:{number}: {line[:LINE_CLIP]}")
                if len(hits) >= SEARCH_LIMIT:
                    return (f"[stopped at {SEARCH_LIMIT} matches — narrow the pattern "
                            "or the path]")
    except _OutOfTime:
        return f"[stopped after {SEARCH_SECONDS:.0f} s — narrow the path]"
    return ""


def _matching_lines(path, regex):
    """(line number, text) for each matching line of a text file; nothing for a
    binary, an oversized or an unreadable one."""
    try:
        if os.path.getsize(path) > MAX_SEARCH_BYTES:
            return
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return
    if b"\0" in raw[:4096]:
        return
    for number, line in enumerate(raw.decode("utf-8", "replace").splitlines(), start=1):
        if regex.search(line):
            yield number, line.strip()
