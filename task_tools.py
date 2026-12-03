#!/usr/bin/env python3
"""schedule_task, list_tasks, cancel_task — the agent's hands on tasks.py.

Scheduling and cancelling are writes: auto runs them, ask asks, read-only
refuses. A running task may cancel itself (a watcher whose watch is over) but
never schedule another — no task breeds tasks.
"""
import tasks
from tools import ToolError, register

TOOL_NAMES = ("schedule_task", "list_tasks", "cancel_task")


@register("schedule_task", danger="write",
          description=("Run a prompt later or repeatedly as a background agent turn; the "
                       "result arrives as a chat note and a macOS notification. "
                       "at: local time YYYY-MM-DD HH:MM. every: 30m, 2h or 1d "
                       "(at least 5 minutes). quiet=true for a watcher that reports only news."),
          schema={"type": "object",
                  "properties": {"prompt": {"type": "string"},
                                 "at": {"type": "string"},
                                 "every": {"type": "string"},
                                 "title": {"type": "string"},
                                 "quiet": {"type": "boolean"}},
                  "required": ["prompt"]})
def schedule_task(prompt, at=None, every=None, title=None, quiet=False):
    import task_runner                       # late: task_runner imports agent_runner
    if task_runner.in_task():
        raise ToolError("schedule_task: a task cannot start another task")
    try:
        task = tasks.add(prompt, at=at, every=every, title=title, quiet=bool(quiet))
    except tasks.TaskError as exc:
        raise ToolError(f"schedule_task: {exc}")
    return "Scheduled " + tasks.describe(task)


@register("list_tasks", danger="read",
          description="The scheduled tasks: when each runs next and how its last run went.",
          schema={"type": "object", "properties": {}})
def list_tasks():
    try:
        everything = tasks.load()
    except tasks.TaskError as exc:
        raise ToolError(f"list_tasks: {exc}")
    if not everything:
        return "No scheduled tasks."
    return "\n".join(tasks.describe(task)
                     for task in sorted(everything, key=lambda task: task["next_run"]))


@register("cancel_task", danger="write",
          description="Cancel a scheduled task by its #id or its exact title.",
          schema={"type": "object", "properties": {"task": {"type": "string"}},
                  "required": ["task"]})
def cancel_task(task):
    try:
        gone = tasks.remove(task)
    except tasks.TaskError as exc:
        raise ToolError(f"cancel_task: {exc}")
    return f'Cancelled #{gone["id"]} "{gone["title"]}".'
