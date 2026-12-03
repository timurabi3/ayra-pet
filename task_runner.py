#!/usr/bin/env python3
"""Runs due tasks (tasks.py) as background agent turns.

One task at a time, never overlapping an active chat turn. Runs use auto mode
with no interactive prompts; results deliver via chat notes and macOS
notifications.
"""
import argparse
import json
import os
import sys
import threading
import time

import agent_runner
import tasks
from transcript import Transcript

POLL_SEC = 15.0
QUIET_REPLY = "NOTHING"
_local = threading.local()


def in_task():
    """True on the thread of a running task: schedule_task refuses there."""
    return bool(getattr(_local, "task_id", None))


def frame(task, now):
    """The user row of one scheduled task run."""
    head = (f'[Scheduled task #{task["id"]} "{task["title"]}", '
            f'run {max(1, task.get("runs") or 0)}, {tasks.when_text(now)}. The user is not '
            "watching: do the work, then tell them what they should know in a few lines.")
    if task.get("quiet"):
        head += f" If there is nothing new to report, reply exactly {QUIET_REPLY}."
    if task.get("every"):
        head += f' To end this task for good, call cancel_task with #{task["id"]}.'
    return f'{head}]\n{task["prompt"]}'


def run_task(task, cfg_data, now=None, turn=None):
    """One run of `task` → (status, report); status is ok, quiet or error."""
    now = time.time() if now is None else now
    turn = turn or agent_runner.run_local_turn
    transcript = Transcript()
    transcript.add_user(frame(task, now))
    _local.task_id = task["id"]
    try:
        turn(transcript, cfg_data, mode="auto", ask=lambda event: False)
    except Exception as exc:
        return "error", f"{type(exc).__name__}: {exc}"
    finally:
        _local.task_id = None
    replies = [str(event.get("text") or "").strip() for event in transcript.events
               if event["kind"] == "reply" and str(event.get("text") or "").strip()]
    if replies:
        if task.get("quiet") and replies[-1].strip(" .!\n").upper() == QUIET_REPLY:
            return "quiet", ""
        return "ok", replies[-1]
    errors = [event["text"] for event in transcript.events if event["kind"] == "error"]
    return "error", (errors[-1] if errors else "the run ended without an answer")


def note_text(title, status, report):
    """The chat note for one delivered run."""
    if status == "error":
        return f"⏰ {title} failed: {report}"
    return f"⏰ {title}: {report}"


class TaskRunner:
    """The pet's task thread. `cfg_data` is a zero-argument function (the pet's
    configuration at run time), `busy` says whether a chat turn is running."""

    def __init__(self, cfg_data, deliver, busy, path=None, clock=time.time, turn=None):
        self._cfg_data = cfg_data
        self._deliver = deliver
        self._busy = busy
        self._path = path
        self._clock = clock
        self._turn = turn
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, name="ayra-tasks", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(POLL_SEC):
            self.tick()

    def tick(self):
        """One pass that never raises: a broken store is logged and retried."""
        try:
            return self.run_due()
        except Exception as exc:
            print(f"[ayra-pet] tasks: {exc}", flush=True)
            return 0

    def run_due(self):
        ran = 0
        for task in tasks.due(self._clock(), path=self._path):
            if self._busy():
                break
            claimed = tasks.claim(task["id"], self._clock(), path=self._path)
            if claimed is None:
                continue                                   # cancelled meanwhile
            status, report = run_task(claimed, self._cfg_data(), now=self._clock(),
                                      turn=self._turn)
            tasks.finish(claimed["id"], status, report, path=self._path)
            if status != "quiet":
                self._deliver(claimed["title"], status, report)
            ran += 1
        return ran


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run one prompt now, as a task would.")
    parser.add_argument("prompt")
    parser.add_argument("--quiet", action="store_true",
                        help="as a watcher: a NOTHING answer delivers nothing")
    parser.add_argument("--config", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "pet-behaviour.json"))
    args = parser.parse_args(argv)
    with open(args.config, encoding="utf-8") as handle:
        cfg_data = json.load(handle)
    task = {"id": "headless", "title": tasks.title_for(args.prompt),
            "prompt": args.prompt, "every": 0, "quiet": args.quiet, "runs": 0}
    status, report = run_task(task, cfg_data)
    print("(nothing to report)" if status == "quiet"
          else note_text(task["title"], status, report), flush=True)
    return 1 if status == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
