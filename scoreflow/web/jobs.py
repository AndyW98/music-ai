"""Run Scoreflow commands in the background, one transcription at a time."""

from collections import deque
import os
from pathlib import Path
import queue
from secrets import token_hex
import signal
import subprocess
import sys
import threading
import time

from ..studio import READY, SAY
from .store import Store

KEEP_JOBS, KEEP_LINES = 100, 300
STOP_WAIT_S = 3
SAVED = ("id", "kind", "run", "form", "state", "created", "started", "ended", "exit", "path",
         "warning", "error")


def command_environment():
    package = str(Path(__file__).resolve().parents[2])
    paths = [package, *filter(None, [os.environ.get("PYTHONPATH")])]
    return dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1", PYTHONPATH=os.pathsep.join(paths))


def stop_process(process):
    """End a command and every process that it started."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
        if process.poll() is None:
            process.kill()
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            pass
        os.killpg(process.pid, signal.SIGKILL)  # helpers that ignored the first signal
    except (ProcessLookupError, PermissionError):
        pass


class Job:
    def __init__(self, kind, argv, run=None, form=None, target=None, secrets=None):
        self.id, self.kind, self.argv = token_hex(6), kind, argv
        self.run, self.form, self.target = run, form, target
        self.secrets = secrets or {}  # environment variables, never saved or shown
        self.state, self.created = "queued", time.time()
        self.started = self.ended = self.exit = self.path = self.warning = self.error = None
        self.process, self.cancelled = None, False
        self.lines, self.output = deque(maxlen=KEEP_LINES), ""

    def saved(self):
        return {name: getattr(self, name) for name in SAVED} | {"log": list(self.lines)[-40:]}


class Jobs:
    def __init__(self, root, program):
        self.root, self.program = root, program
        self.store = Store(root / "work" / "web" / "jobs.json")
        self.lock, self.jobs = threading.RLock(), {}
        old = self.store.data.get("jobs")
        for data in old if isinstance(old, list) else []:
            if isinstance(data, dict) and data.get("id"):
                job = Job(data.get("kind"), [], data.get("run"), data.get("form"))
                for name in SAVED:
                    setattr(job, name, data.get(name))
                job.lines.extend(data.get("log") or [])
                if job.state in ("queued", "running"):
                    job.state = "interrupted"
                    job.error = "The server stopped before this finished."
                self.jobs[job.id] = job
        # Inference fills the processor, so it gets one lane. Short jobs do not wait for it.
        self.lanes = {"transcribe": queue.Queue(), "other": queue.Queue()}
        self.threads = [threading.Thread(target=self.work, args=(lane,), daemon=True)
                        for lane in self.lanes.values()]
        for thread in self.threads:
            thread.start()

    def save(self):
        with self.lock:
            kept = list(self.jobs.values())[-KEEP_JOBS:]
            self.jobs = {job.id: job for job in kept}
            self.store.update(jobs=[job.saved() for job in kept])

    def start(self, kind, argv, program=None, **details):
        job = Job(kind, [*(self.program if program is None else program), *argv], **details)
        with self.lock:
            self.jobs[job.id] = job
        self.save()
        self.lanes.get(kind, self.lanes["other"]).put(job)
        return job

    def active_runs(self):
        with self.lock:
            return {j.run for j in self.jobs.values()
                    if j.kind == "transcribe" and j.state in ("queued", "running")}

    def list(self):
        with self.lock:
            return [self.view(job) for job in reversed(self.jobs.values())]

    def view(self, job):
        found = job.saved() | {"log": list(job.lines), "stage": None, "elapsed_s": None}
        if job.started:
            found["elapsed_s"] = (job.ended or time.time()) - job.started
        if job.kind == "transcribe" and job.state == "running":
            # The run folder appears once the model is loaded.
            ready = (self.root / "runs" / job.run).is_dir()
            last = next(reversed(found["log"]), "")
            found["stage"] = ("transcribing" if ready else "separating"
                              if last.startswith(SAY) and last != READY else "loading")
        return found

    def work(self, lane):
        while (job := lane.get()) is not None:
            try:
                self.execute(job)
            except Exception as exc:  # a lane must outlive any one job
                job.state, job.error = "failed", f"{type(exc).__name__}: {exc}"
            job.ended = job.ended or time.time()
            self.save()

    def execute(self, job):
        with self.lock:
            if job.cancelled:
                return
            options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                       else {"start_new_session": True})
            job.process = subprocess.Popen(
                [str(a) for a in job.argv], cwd=self.root, env=command_environment() | job.secrets,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", **options)
            job.state, job.started = "running", time.time()
        self.save()
        errors = []

        def read(stream, keep):
            for line in stream:
                if line := line.rstrip()[:2000]:
                    keep(line)
                    job.lines.append(line)

        def last(line):
            job.output = line

        readers = [threading.Thread(target=read, args=a, daemon=True)
                   for a in ((job.process.stdout, last), (job.process.stderr, errors.append))]
        for reader in readers:
            reader.start()
        code = job.process.wait()
        for reader in readers:
            reader.join(5)
        for stream in (job.process.stdout, job.process.stderr):
            if not any(reader.is_alive() for reader in readers):
                stream.close()
        with self.lock:
            job.exit, job.ended = code, time.time()
            path = self.root / (job.target or job.output or ".")
            made = path.is_file()
            if made:
                path = path.resolve()
                job.path = (path.relative_to(self.root).as_posix()
                            if path.is_relative_to(self.root) else str(path))
            if job.cancelled:
                job.state = "cancelled"
            elif code == 0:
                job.state = "done"
            elif code == 2 and job.kind == "score" and made:
                # The score is written and only its PDF failed.
                job.state, job.warning = "done", errors[-1] if errors else "The PDF failed."
            else:
                job.state = "failed"
                job.error = "\n".join(
                    [e for e in errors if not e.startswith(SAY)][-3:]) or f"The command stopped with code {code}."
            if job.target and job.state != "done":
                # A half-made copy would look like a usable upload.
                target, job.path = self.root / job.target, None
                target.unlink(missing_ok=True)
                target.parent.rmdir()

    def cancel(self, job):
        with self.lock:
            if job.state not in ("queued", "running"):
                return False
            job.cancelled = True
            if job.state == "queued":
                job.state, job.ended = "cancelled", time.time()
        if job.process:
            stop_process(job.process)
        else:
            self.save()
        return True

    def close(self):
        """Stop everything, so that no command outlives the server unseen."""
        for job in list(self.jobs.values()):
            self.cancel(job)
        for lane in self.lanes.values():
            lane.put(None)
        for thread in self.threads:
            thread.join(10)


def cli_program():
    return [sys.executable, "-m", "scoreflow"]
