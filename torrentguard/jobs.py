"""Detached background jobs: run a download or a share without a window.

Each job is a normal `torrentguard` process started in its own session with its
output in a log file and a small JSON record under
`~/.local/state/torrentguard/jobs/`.  That keeps "run in the background" simple
and crash-transparent: no daemon, no socket protocol, and the record is still
there if the parent (GUI) exits.

Status is refreshed by:
  * the process itself (downloads update percent/rate; seeds write a status
    file), and
  * `refresh()` when a job is listed (checks the PID, merges the status file).
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import time

__all__ = ["state_dir", "spawn", "list_jobs", "load", "update", "stop",
           "refresh", "log_path", "new_id", "remove"]

STATE_DIR = os.path.join(os.path.expanduser("~"), ".local", "state", "torrentguard")
JOBS_DIR = os.path.join(STATE_DIR, "jobs")
LOGS_DIR = os.path.join(STATE_DIR, "logs")


def state_dir() -> str:
    os.makedirs(STATE_DIR, exist_ok=True)
    return STATE_DIR


def _ensure() -> None:
    os.makedirs(JOBS_DIR, exist_ok=True)
    os.makedirs(LOGS_DIR, exist_ok=True)


def log_path(job_id: str) -> str:
    return os.path.join(LOGS_DIR, f"{job_id}.log")


def _path(job_id: str) -> str:
    return os.path.join(JOBS_DIR, f"{job_id}.json")


def _write(job: dict) -> None:
    _ensure()
    tmp = _path(job["id"]) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    os.replace(tmp, _path(job["id"]))


def new_id(kind: str, label: str) -> str:
    return hashlib.sha1(f"{kind}|{label}|{time.time()}".encode()).hexdigest()[:10]


_new_id = new_id


def spawn(argv: list[str], *, kind: str, label: str,
          status_path: str = "", cwd: str | None = None,
          job_id: str = "", extra: dict | None = None,
          extra_env: dict[str, str] | None = None) -> dict:
    """Start a detached process and record it as a job."""
    _ensure()
    job_id = job_id or new_id(kind, label)
    log = log_path(job_id)
    env = dict(os.environ)
    env["TG_JOB_ID"] = job_id
    env.update(extra_env or {})
    env.setdefault("PYTHONPATH", os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    with open(log, "ab") as fh:
        proc = subprocess.Popen(
            argv, stdout=fh, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True, env=env,
            cwd=cwd or os.getcwd())
    job = {
        "id": job_id, "kind": kind, "label": label, "pid": proc.pid,
        "started": time.time(), "status": "running", "log": log,
        "status_path": status_path, "argv": argv,
    }
    job.update(extra or {})
    _write(job)
    return job


def load(job_id: str) -> dict | None:
    try:
        with open(_path(job_id), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def update(job_id: str, **fields) -> None:
    job = load(job_id)
    if job is None:
        return
    job.update(fields)
    job["updated"] = time.time()
    try:
        _write(job)
    except OSError:
        pass


def _alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    # a zombie has exited but still has a /proc entry; treat it as finished
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            state = fh.read().rsplit(b")", 1)[1].strip().split(b" ", 1)[0]
        if state == b"Z":
            return False
    except (OSError, IndexError):
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def refresh(job: dict) -> dict:
    """Merge liveness and the optional status file into a job record."""
    if job.get("status") == "running" and not _alive(job.get("pid", 0)):
        job["status"] = "stopped"
    status_path = job.get("status_path") or ""
    if status_path and os.path.exists(status_path):
        try:
            if os.path.getmtime(status_path) < job.get("started", 0) - 2:
                status_path = ""      # stale file from an earlier run
        except OSError:
            status_path = ""
    if status_path:
        try:
            with open(status_path, "r", encoding="utf-8") as fh:
                extra = json.load(fh)
            if isinstance(extra, dict):
                for key in ("state", "uploaded", "peers", "slots", "served",
                            "verified_pieces", "piece_count", "error", "name"):
                    if key in extra:
                        job[key] = extra[key]
                if extra.get("state") in ("stopped", "error"):
                    job["status"] = extra["state"]
        except (OSError, ValueError):
            pass
    return job


def list_jobs(active_only: bool = False, keep_finished: float = 3600.0) -> list[dict]:
    """List jobs; stale finished records older than an hour are pruned."""
    _ensure()
    jobs = []
    now = time.time()
    for name in os.listdir(JOBS_DIR):
        if not name.endswith(".json"):
            continue
        job = load(name[:-5])
        if job is None:
            continue
        job = refresh(job)
        age = now - job.get("updated", job.get("started", now))
        if job.get("status") != "running" and age > keep_finished:
            try:
                os.unlink(_path(job["id"]))
            except OSError:
                pass
            continue
        if active_only and job.get("status") != "running":
            continue
        jobs.append(job)
    jobs.sort(key=lambda j: j.get("started", 0), reverse=True)
    return jobs


def remove(job_id: str) -> bool:
    try:
        os.unlink(_path(job_id))
        return True
    except OSError:
        return False


def stop(job_id: str) -> bool:
    job = load(job_id)
    if job is None:
        return False
    pid = job.get("pid")
    if not _alive(pid):
        update(job_id, status="stopped")
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.time() + 5
    while time.time() < deadline:
        if not _alive(pid):
            break
        time.sleep(0.1)
    if _alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    update(job_id, status="stopped")
    return True
