#!/usr/bin/env python3
"""Running commands for the pet's shell tools.

`subprocess.run(command, shell=True)` was the whole shell tool until 2026-10-11,
and it had four problems, each measured on the live pet:

* launchd starts the pet with PATH=/usr/bin:/bin:/usr/sbin:/sbin, so rg, uv,
  node, gh, brew, docker and the framework python3 were "command not found";
* a running command could not be stopped — Esc landed when it returned;
* `cd` was forgotten between calls, every command started in ~;
* only the first 4,000 characters of output survived, so the end of a build
  log — the part with the error — was the part that got cut.

Pure stdlib, no AppKit, no tool registry: tools.py owns the tool definitions
and calls in here.
"""
import atexit
import os
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager

LOGIN_PATH_TIMEOUT_SEC = 5
EXTRA_PATH = ("/opt/homebrew/bin", "/opt/homebrew/sbin", "~/.local/bin", "/usr/local/bin")
POLL_SEC = 0.1
KILL_GRACE_SEC = 2.0
MAX_CAPTURE_BYTES = 2_000_000
KEEP_OUTPUT_FILES = 40
MAX_JOBS = 8
MAX_FINISHED_JOBS = 24
OUTPUT_DIR = os.path.expanduser(
    os.environ.get("AYRA_PET_TOOL_OUTPUT") or "~/.ayra/pet-tool-output")

_login_path = None


class Cancelled(Exception):
    """The caller's cancel probe fired; the command's process group is gone."""


class JobError(Exception):
    """A background job could not be started or does not exist."""


class Result:
    """What tools.shell reads: the attributes of subprocess.CompletedProcess.
    stdout carries stderr too, in the order the command produced them."""

    def __init__(self, returncode, stdout, stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


# ---------- PATH ----------

def resolve_login_path(run=subprocess.run, environ=None):
    """Resolve the user's login zsh PATH plus common tool directories."""
    environ = os.environ if environ is None else environ
    current = environ.get("PATH") or "/usr/bin:/bin:/usr/sbin:/sbin"
    found = ""
    try:
        result = run(["/bin/zsh", "-lc", 'printf "%s\\n" "$PATH"'],
                     capture_output=True, text=True, stdin=subprocess.DEVNULL,
                     timeout=LOGIN_PATH_TIMEOUT_SEC)
        lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
        if result.returncode == 0 and lines:
            found = lines[-1]
    except (OSError, subprocess.SubprocessError):
        found = ""
    parts = []
    for entry in (found or current).split(":") + list(EXTRA_PATH) + current.split(":"):
        entry = os.path.expanduser(entry)
        if entry and entry not in parts:
            parts.append(entry)
    return ":".join(parts)


def login_path():
    """resolve_login_path(), asked once per process."""
    global _login_path
    if _login_path is None:
        _login_path = resolve_login_path()
    return _login_path


# ---------- process plumbing ----------

def _kill_group(proc):
    """TERM the whole process group, then KILL whatever ignored it.

    start_new_session=True made the child its own group leader, so the group
    id is its pid and the children it spawned die with it.
    """
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=KILL_GRACE_SEC)
        except subprocess.TimeoutExpired:
            pass


def _read(sink):
    """Everything the command wrote, or its head and tail when it wrote more
    than MAX_CAPTURE_BYTES."""
    sink.flush()
    size = sink.seek(0, os.SEEK_END)
    sink.seek(0)
    if size <= MAX_CAPTURE_BYTES:
        data = sink.read()
    else:
        half = MAX_CAPTURE_BYTES // 2
        head = sink.read(half)
        sink.seek(size - half)
        data = head + f"\n… [{size - 2 * half} bytes not captured] …\n".encode() + sink.read()
    return data.decode("utf-8", "replace")


def _with_cwd_report(command, marker):
    """The command, followed by a note of where it ended up. A command that
    calls `exit` or is killed never reaches the note; the directory then
    simply stays what it was."""
    return f'{command}\n__ayra_rc=$?\npwd -P > "{marker}" 2>/dev/null\nexit $__ayra_rc\n'


class ShellRunner:
    """One command at a time, in a working directory that persists."""

    def __init__(self, cwd=None, environ=None, *, workspace=None):
        self.workspace = workspace
        self.cwd = cwd or os.path.expanduser("~")
        self._environ = environ

    def environment(self):
        env = dict(os.environ if self._environ is None else self._environ)
        env["PATH"] = login_path()
        return env

    def working_directory(self):
        """The persistent directory, or home if it has been deleted meanwhile."""
        if not os.path.isdir(self.cwd):
            if self.workspace and not os.path.isdir(self.workspace):
                raise JobError("The selected workspace is unavailable.")
            self.cwd = self.workspace or os.path.expanduser("~")
        return self.cwd

    def run(self, command, timeout, cancelled=None):
        """Run `command` to its end and return a Result.

        Raises subprocess.TimeoutExpired (carrying the output so far) or
        Cancelled; in both cases the whole process group was killed first.
        """
        marker = os.path.join(tempfile.gettempdir(), f"ayra-pet-cwd-{uuid.uuid4().hex}")
        with tempfile.TemporaryFile() as sink:
            proc = subprocess.Popen(
                ["/bin/bash", "-c", _with_cwd_report(command, marker)],
                stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                cwd=self.working_directory(), env=self.environment(),
                start_new_session=True)
            deadline = time.monotonic() + float(timeout)
            try:
                while True:
                    try:
                        proc.wait(timeout=POLL_SEC)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if cancelled is not None and cancelled():
                        _kill_group(proc)
                        raise Cancelled(command)
                    if time.monotonic() >= deadline:
                        _kill_group(proc)
                        raise subprocess.TimeoutExpired(command, timeout, output=_read(sink))
            finally:
                self._adopt_directory(marker)
            return Result(proc.returncode, _read(sink))

    def _adopt_directory(self, marker):
        try:
            with open(marker, encoding="utf-8") as handle:
                reported = handle.read().strip()
            os.unlink(marker)
        except OSError:
            return
        if reported and os.path.isdir(reported):
            self.cwd = reported


# ---------- output too long for the model ----------

def spill(text, directory=None, keep=KEEP_OUTPUT_FILES):
    """Save output in full and return the file's path. The newest `keep` files
    stay; older ones are removed."""
    directory = directory or OUTPUT_DIR
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(
        directory, f"shell-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.txt")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    saved = sorted((os.path.join(directory, name) for name in os.listdir(directory)
                    if name.startswith("shell-") and name.endswith(".txt")),
                   key=os.path.getmtime)
    for old in saved[:-keep]:
        try:
            os.unlink(old)
        except OSError:
            pass
    return path


# ---------- background jobs ----------

class JobTable:
    """Commands that outlive a turn: a dev server, a watcher, a long build."""

    def __init__(self, runner, limit=MAX_JOBS, directory=None):
        self.runner = runner
        self.limit = limit
        self.directory = directory
        self._jobs = {}                          # id -> job, in start order
        self._lock = threading.Lock()

    def _log_directory(self):
        directory = self.directory or os.path.join(OUTPUT_DIR, "jobs")
        os.makedirs(directory, exist_ok=True)
        return directory

    def start(self, command, *, runner=None):
        runner = runner or self.runner
        with self._lock:
            running = [job for job in self._jobs.values() if job["proc"].poll() is None]
            if len(running) >= self.limit:
                raise JobError(f"{len(running)} background jobs are already running "
                               f"(limit {self.limit}); stop one with shell_kill first")
            job_id = uuid.uuid4().hex[:8]
            log_path = os.path.join(self._log_directory(), f"job-{job_id}.log")
            sink = open(log_path, "wb")
            try:
                proc = subprocess.Popen(
                    ["/bin/bash", "-c", command], stdout=sink, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL, cwd=runner.working_directory(),
                    env=runner.environment(), start_new_session=True)
            except OSError as exc:
                raise JobError(f"could not start: {exc}")
            finally:
                sink.close()                     # the child keeps its own copy
            self._jobs[job_id] = {"id": job_id, "command": command, "proc": proc,
                                  "log": log_path, "started": time.monotonic()}
            finished = [key for key, job in self._jobs.items()
                        if job["proc"].poll() is not None]
            for key in finished[:-MAX_FINISHED_JOBS]:
                del self._jobs[key]
            return job_id

    def _job(self, job_id):
        job = self._jobs.get(str(job_id))
        if job is None:
            known = ", ".join(self._jobs) or "none"
            raise JobError(f"no background job {job_id!r} (known: {known})")
        return job

    def status(self, job_id, tail_chars=4000):
        job = self._job(job_id)
        code = job["proc"].poll()
        return {"id": job["id"], "command": job["command"],
                "state": "running" if code is None else "exited",
                "returncode": code,
                "seconds": round(time.monotonic() - job["started"], 1),
                "output": _tail_of(job["log"], tail_chars), "log": job["log"]}

    def kill(self, job_id):
        job = self._job(job_id)
        if job["proc"].poll() is None:
            _kill_group(job["proc"])
        return self.status(job_id)

    def kill_all(self):
        for job in list(self._jobs.values()):
            if job["proc"].poll() is None:
                _kill_group(job["proc"])

    def listing(self):
        return [self.status(job_id, tail_chars=0) for job_id in list(self._jobs)]


def _tail_of(path, chars):
    if chars <= 0:
        return ""
    try:
        with open(path, "rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - chars * 4))
            return handle.read().decode("utf-8", "replace")[-chars:]
    except OSError:
        return ""


RUNNER = ShellRunner()
JOBS = JobTable(RUNNER)
_turn = threading.local()


def current_runner():
    return getattr(_turn, "runner", None) or RUNNER


@contextmanager
def use_workspace(path):
    """Start at the workspace for this turn without changing other threads' CWD."""
    previous = getattr(_turn, "runner", None)
    if path:
        _turn.runner = ShellRunner(cwd=path, workspace=path)
    try:
        yield
    finally:
        _turn.runner = previous
atexit.register(JOBS.kill_all)       # best effort: a killed pet leaves its jobs running
