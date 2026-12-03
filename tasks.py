#!/usr/bin/env python3
"""Scheduled tasks: prompts the pet runs later or repeatedly on its own.

A run is claimed before execution so a crash never repeats a side effect.
"""
import datetime
import json
import os
import re
import tempfile
import time
import uuid

PATH = os.path.expanduser(os.environ.get("AYRA_PET_TASKS") or "~/.ayra/pet-tasks.json")
MIN_EVERY = 300
MAX_TASKS = 20
REPORT_CHARS = 500
TITLE_CHARS = 60
DAY = 86400
_EVERY = re.compile(r"^\s*(\d+)\s*([mhd])\s*$", re.IGNORECASE)
_UNITS = {"m": 60, "h": 3600, "d": DAY}


class TaskError(ValueError):
    """The task cannot be scheduled, read or found; the message says why."""


# ---------- time ----------

def parse_every(text):
    """'30m', '2h', '1d' → seconds; nothing → 0 (a one-time task)."""
    if text in (None, "", 0):
        return 0
    match = _EVERY.match(str(text))
    if not match:
        raise TaskError(f"every: say 30m, 2h or 1d — not {text!r}")
    seconds = int(match.group(1)) * _UNITS[match.group(2).lower()]
    if seconds < MIN_EVERY:
        raise TaskError("every: at least 5 minutes")
    return seconds


def parse_at(text, now):
    """Local 'YYYY-MM-DD HH:MM' → epoch; more than a minute in the past is an error."""
    try:
        moment = datetime.datetime.strptime(str(text).strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        raise TaskError(f"at: local time as YYYY-MM-DD HH:MM — not {text!r}")
    epoch = time.mktime(moment.timetuple())
    if epoch < now - 60:
        raise TaskError(f"at: {text} is in the past")
    return epoch


def next_slot(task, now):
    """The first slot after `now` on the task's grid. Whole days keep their
    wall-clock time across a daylight-saving change; a slot missed while the
    Mac slept is not run again — only the next one counts."""
    anchor, every = task["anchor"], task["every"]
    if now < anchor:
        return anchor
    if every % DAY == 0:
        days = every // DAY
        start = datetime.datetime.fromtimestamp(anchor)
        step = (datetime.datetime.fromtimestamp(now) - start).days // days + 1
        while True:
            slot = time.mktime((start + datetime.timedelta(days=step * days)).timetuple())
            if slot > now:
                return slot
            step += 1
    return anchor + (int((now - anchor) // every) + 1) * every


def title_for(text):
    """At most TITLE_CHARS, cut at a word with an ellipsis — the title is what
    the macOS notification shows (live, 2026-10-17: "… Oktober 202")."""
    text = " ".join(str(text or "").split())
    if len(text) <= TITLE_CHARS:
        return text
    cut = text[:TITLE_CHARS - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > TITLE_CHARS // 2 else cut).rstrip(" ,.;:") + "…"


def when_text(epoch):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch))


def every_text(seconds):
    for unit, size in (("d", DAY), ("h", 3600), ("m", 60)):
        if seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


# ---------- the store ----------

def _path(path):
    return os.path.expanduser(path or PATH)


def load(path=None):
    try:
        with open(_path(path), encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise TaskError(f"cannot read the task list: {exc}")
    found = data.get("tasks") if isinstance(data, dict) else None
    return [task for task in (found or []) if isinstance(task, dict) and task.get("id")]


def _save(tasks, path=None):
    path = _path(path)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".pet-tasks-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "tasks": tasks}, handle, ensure_ascii=False, indent=1)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def add(prompt, at=None, every=None, title=None, quiet=False, now=None, path=None):
    now = time.time() if now is None else now
    prompt = str(prompt or "").strip()
    if not prompt:
        raise TaskError("a task needs a prompt — what should Ayra do?")
    seconds = parse_every(every)
    if at:
        anchor = parse_at(at, now)
    elif seconds:
        anchor = now + seconds
    else:
        raise TaskError("say when: at (YYYY-MM-DD HH:MM), every (30m, 2h, 1d) or both")
    tasks = load(path)
    if len(tasks) >= MAX_TASKS:
        raise TaskError(f"{MAX_TASKS} tasks already — cancel one first")
    task = {"id": uuid.uuid4().hex[:8],
            "title": title_for(title or prompt),
            "prompt": prompt, "anchor": anchor, "every": seconds, "quiet": bool(quiet),
            "created": now, "next_run": max(anchor, now), "last_run": None,
            "last_status": None, "last_report": "", "runs": 0}
    tasks.append(task)
    _save(tasks, path)
    return task


def due(now=None, path=None):
    now = time.time() if now is None else now
    return sorted((task for task in load(path) if task["next_run"] <= now),
                  key=lambda task: task["next_run"])


def claim(task_id, now=None, path=None):
    """Take one run before it starts: a one-time task leaves the store, a
    repeating one moves to its next slot. None if the task is gone."""
    now = time.time() if now is None else now
    tasks = load(path)
    task = next((task for task in tasks if task["id"] == task_id), None)
    if task is None:
        return None
    if task["every"]:
        task.update(next_run=next_slot(task, now), last_run=now, last_status="running",
                    runs=task["runs"] + 1)
    else:
        tasks.remove(task)
    _save(tasks, path)
    return task


def finish(task_id, status, report, path=None):
    """Record how a claimed run ended. None if the task is gone (a one-time
    task, or one cancelled while it ran)."""
    tasks = load(path)
    task = next((task for task in tasks if task["id"] == task_id), None)
    if task is None:
        return None
    task.update(last_status=status, last_report=str(report or "")[:REPORT_CHARS])
    _save(tasks, path)
    return task


def remove(ref, path=None):
    ref = str(ref or "").strip()
    tasks = load(path)
    wanted = ref.lstrip("#").lower()
    hits = ([task for task in tasks if task["id"] == wanted]
            or [task for task in tasks if task["title"] == ref])
    if not hits:
        raise TaskError(f"no task {ref!r} — list_tasks shows them")
    if len(hits) > 1:
        raise TaskError(f"{len(hits)} tasks are called {ref!r} — use the #id")
    tasks.remove(hits[0])
    _save(tasks, path)
    return hits[0]


def describe(task):
    line = f'#{task["id"]} "{task["title"]}": next {when_text(task["next_run"])}'
    if task["every"]:
        line += f', then every {every_text(task["every"])}'
    if task.get("quiet"):
        line += ", reports only news"
    if task.get("last_status"):
        line += f'; last run {when_text(task["last_run"])}: {task["last_status"]}'
        if task.get("last_report"):
            line += f' — {task["last_report"][:120]}'
    return line
