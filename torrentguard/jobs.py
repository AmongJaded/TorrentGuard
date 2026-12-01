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

__all__ = ["state_dir", "spawn", "enqueue", "start_queued", "list_jobs",
           "load", "update", "stop", "refresh", "log_path", "new_id", "remove",
           "pause", "resume", "restart"]

def _default_state_dir() -> str:
    if os.name == "nt":
        base = (os.environ.get("LOCALAPPDATA")
                or os.path.join(os.path.expanduser("~"), "AppData", "Local"))
        return os.path.join(base, "TorrentGuard")
    return os.path.join(os.path.expanduser("~"), ".local", "state",
                        "torrentguard")


STATE_DIR = os.environ.get("TORRENTGUARD_STATE_DIR") or _default_state_dir()
JOBS_DIR = os.path.join(STATE_DIR, "jobs")
LOGS_DIR = os.path.join(STATE_DIR, "logs")


def state_dir() -> str:
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    return STATE_DIR


def _ensure() -> None:
    os.makedirs(JOBS_DIR, mode=0o700, exist_ok=True)
    os.makedirs(LOGS_DIR, mode=0o700, exist_ok=True)


def log_path(job_id: str) -> str:
    return os.path.join(LOGS_DIR, f"{job_id}.log")


def _valid_id(job_id: object) -> bool:
    return (isinstance(job_id, str) and bool(job_id)
            and os.path.basename(job_id) == job_id
            and job_id not in (".", ".."))


def _path(job_id: str) -> str:
    return os.path.join(JOBS_DIR, f"{job_id}.json")


def _write(job: dict) -> None:
    _ensure()
    tmp = _path(job["id"]) + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    os.replace(tmp, _path(job["id"]))


def new_id(kind: str, label: str) -> str:
    return hashlib.sha1(f"{kind}|{label}|{time.time()}".encode()).hexdigest()[:10]


_new_id = new_id


def enqueue(argv: list[str], *, kind: str = "download", label: str = "",
            extra: dict | None = None, job_id: str = "") -> dict:
    """Record a job as queued; start_queued() launches it later."""
    _ensure()
    job_id = job_id or new_id(kind, label)
    job = {
        "id": job_id, "kind": kind, "label": label or os.path.basename(argv[0]),
        "pid": 0, "started": time.time(), "status": "queued",
        "log": log_path(job_id), "status_path": "", "argv": list(argv),
    }
    job.update(extra or {})
    _write(job)
    return job


def start_queued(job_id: str) -> dict | None:
    job = load(job_id)
    if job is None or job.get("status") != "queued":
        return None
    base = {"id", "kind", "label", "pid", "started", "status", "log",
            "status_path", "argv", "updated"}
    extra = {key: value for key, value in job.items() if key not in base}
    extra.pop("queue_reason", None)
    return spawn(list(job.get("argv") or []),
                 kind=job.get("kind", "download"),
                 label=job.get("label", ""),
                 status_path=job.get("status_path", ""),
                 extra=extra, job_id=job_id)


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
    app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if env.get("PYTHONPATH"):
        env["PYTHONPATH"] = app_root + os.pathsep + env["PYTHONPATH"]
    else:
        env["PYTHONPATH"] = app_root
    log_fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(log_fd, "ab") as fh:
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(
            argv, stdout=fh, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, env=env, cwd=cwd or os.getcwd(),
            **kwargs)
    job = {
        "id": job_id, "kind": kind, "label": label, "pid": proc.pid,
        "started": time.time(), "status": "running", "log": log,
        "status_path": status_path, "argv": argv,
    }
    job.update(extra or {})
    _write(job)
    return job


def load(job_id: str) -> dict | None:
    if not _valid_id(job_id):
        return None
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


def _windows_alive(pid: int) -> bool:
    """Liveness check for Windows without os.kill (which would terminate)."""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                                ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok and code.value == 259)  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError, ValueError, TypeError):
        return False


def _windows_set_suspended(pid: int, suspend: bool) -> bool:
    """Freeze/resume a whole Windows process tree via NtSuspend/NtResume."""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        # PROCESS_SUSPEND_RESUME (0x0800)
        handle = kernel32.OpenProcess(0x0800, False, int(pid))
        if not handle:
            return False
        try:
            func = (ntdll.NtSuspendProcess if suspend
                    else ntdll.NtResumeProcess)
            func.argtypes = [wintypes.HANDLE]
            func.restype = ctypes.c_long
            return func(handle) == 0
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError, TypeError, ValueError):
        return False


def _alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        return _windows_alive(pid)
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
    except OSError:
        return False


def _proc_stat(pid: int) -> tuple[str, int] | None:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            rest = fh.read().rsplit(b")", 1)[1].strip().split()
        return rest[0].decode(), int(rest[1])
    except (OSError, IndexError, ValueError):
        return None


def _windows_process_parents() -> dict[int, int]:
    """Map PID -> parent PID via the Toolhelp process snapshot."""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE,
                                         ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE,
                                        ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        return {}
    entries: dict[int, int] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return {}
        while True:
            entries[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return entries


def _tree(pid: int) -> list[int]:
    """pid plus all of its descendants (sudo -> bwrap -> python)."""
    if not _alive(pid):
        return []
    if os.name == "nt":
        parents = _windows_process_parents()
        seen: list[int] = [pid]
        index = 0
        while index < len(seen) and len(seen) < 64:
            current = seen[index]
            index += 1
            for child, parent in parents.items():
                if parent == current and child not in seen:
                    seen.append(child)
        return seen
    seen: list[int] = [pid]
    index = 0
    while index < len(seen) and len(seen) < 64:
        current = seen[index]
        index += 1
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            stat = _proc_stat(int(entry))
            if stat is not None and stat[1] == current and int(entry) not in seen:
                seen.append(int(entry))
    return seen


def _signal_tree(pid: int, sig: int) -> list[int]:
    pids = _tree(pid)
    for target in pids:
        try:
            os.kill(target, sig)
        except OSError:
            pass
    return pids


def _wait_stopped(pids: list[int], timeout: float = 2.0) -> bool:
    """Wait until every live pid reports state T (stopped)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        states = [_proc_stat(pid) for pid in pids]
        if all(state is None or state[0] == "T" for state in states):
            return True
        time.sleep(0.01)
    return False


def pause(job_id: str) -> bool:
    """Freeze a running job (and its sandbox children) with SIGSTOP."""
    if os.name == "nt":
        job = load(job_id)
        if job is None:
            return False
        if job.get("status") == "paused":
            return True
        pid = job.get("pid", 0)
        pids = _tree(pid)
        if not pids or not all(_windows_set_suspended(target, True)
                               for target in pids):
            for target in pids:
                _windows_set_suspended(target, False)
            return False
        update(job_id, status="paused", paused_pids=pids)
        return True
    job = load(job_id)
    if job is None:
        return False
    if job.get("status") == "paused":
        return True
    pid = job.get("pid", 0)
    if not _alive(pid):
        return False
    pids = _signal_tree(pid, signal.SIGSTOP)
    if not _wait_stopped(pids):
        # Partial stop: resume everything before reporting failure, otherwise
        # a record that still says "running" could hide a frozen process.
        for target in pids:
            try:
                os.kill(target, signal.SIGCONT)
            except OSError:
                pass
        if any(_alive(target) for target in pids):
            return False
    update(job_id, status="paused", paused_pids=pids)
    return True


def resume(job_id: str) -> dict | None:
    """Continue a paused job, or relaunch a stopped one from its record."""
    job = load(job_id)
    if job is None:
        return None
    if job.get("status") == "paused":
        if os.name == "nt":
            pids = [p for p in (job.get("paused_pids") or [job.get("pid", 0)])
                    if _alive(p)]
            for target in pids:
                _windows_set_suspended(target, False)
            update(job_id, status="running", paused_pids=[])
            return load(job_id)
        pids = [p for p in (job.get("paused_pids") or [job.get("pid", 0)])
                if _alive(p)]
        if pids:
            for target in pids:
                try:
                    os.kill(target, signal.SIGCONT)
                except OSError:
                    pass
            update(job_id, status="running", paused_pids=[])
            return load(job_id)
    if _alive(job.get("pid", 0)):
        return job
    return restart(job_id)


def restart(job_id: str) -> dict | None:
    """Stop (if needed) and relaunch a job with the same command."""
    job = load(job_id)
    if job is None:
        return None
    if _alive(job.get("pid", 0)):
        stop(job_id)
    argv = list(job.get("argv") or [])
    if not argv:
        return None
    # Keep the immutable launch metadata, not the old live progress fields
    # (a restarted job must not show its previous percentages).
    extra = {key: job[key] for key in
             ("download_dir", "source", "data_path", "files", "size",
              "scan_after") if key in job}
    return spawn(argv, kind=job.get("kind", "download"),
                 label=job.get("label", ""),
                 status_path=job.get("status_path", ""),
                 extra=extra, job_id=job_id)


def refresh(job: dict) -> dict:
    """Merge liveness and the optional status file into a job record."""
    status = job.get("status")
    if status in ("running", "paused") and not _alive(job.get("pid", 0)):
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
                if (job.get("status") == "paused"
                        and _alive(job.get("pid", 0))):
                    job["status"] = "paused"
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
        job_id = name[:-5]
        job = load(job_id)
        if job is None:
            continue
        if not isinstance(job.get("id"), str):
            job["id"] = job_id       # tolerate an older/partial record
        job = refresh(job)
        age = now - job.get("updated", job.get("started", now))
        if (job.get("status") not in ("running", "paused", "queued")
                and age > keep_finished):
            try:
                os.unlink(_path(job["id"]))
            except OSError:
                pass
            continue
        if active_only and job.get("status") not in ("running", "paused",
                                                     "queued"):
            continue
        jobs.append(job)
    jobs.sort(key=lambda j: j.get("started", 0), reverse=True)
    return jobs


def remove(job_id: str) -> bool:
    if not _valid_id(job_id):
        return False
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
        update(job_id, status="stopped", paused_pids=[])
        return True
    if job.get("status") == "paused":
        if os.name == "nt":
            _windows_set_suspended(pid, False)
        else:
            for target in (job.get("paused_pids") or [pid]):
                try:
                    os.kill(target, signal.SIGCONT)
                except OSError:
                    pass
    pids = _signal_tree(pid, signal.SIGTERM)
    deadline = time.time() + 5
    while time.time() < deadline:
        if not any(_alive(p) for p in pids):
            break
        time.sleep(0.1)
    for target in pids:
        if _alive(target):
            try:
                os.kill(target, signal.SIGKILL)
            except OSError:
                pass
    update(job_id, status="stopped", paused_pids=[])
    return True
