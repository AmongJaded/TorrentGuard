"""Automatic ClamAV definition updates (freshclam) and definition status.

The GUI starts one background updater: a freshclam run immediately, then every
six hours.  Nothing here raises into the UI; network/process failures are
recorded in a status file and a log line.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone

from . import guard

INTERVAL = 6 * 60 * 60
STALE_AFTER = 3 * 24 * 60 * 60
UPDATE_TIMEOUT = 900
DATABASE_SUFFIXES = (".cvd", ".cld", ".cud")
STATUS_VERSION = 1
_STATUS_CACHE: dict = {"at": 0.0, "value": None, "key": None}


def state_dir() -> str:
    if os.environ.get("TORRENTGUARD_STATE_DIR"):
        return os.environ["TORRENTGUARD_STATE_DIR"]
    if os.name == "nt":
        base = (os.environ.get("LOCALAPPDATA")
                or os.path.join(os.path.expanduser("~"), "AppData", "Local"))
        return os.path.join(base, "TorrentGuard")
    return os.path.join(os.path.expanduser("~"), ".local", "state",
                        "torrentguard")


def db_dir() -> str:
    return os.path.join(state_dir(), "clamdb")


def status_path() -> str:
    return os.path.join(state_dir(), "clamav-status.json")


def _config_path() -> str:
    return os.path.join(state_dir(), "freshclam.conf")


def _database_files(directory: str | None) -> list[str]:
    if not directory:
        return []
    try:
        return [os.path.join(directory, name)
                for name in os.listdir(directory)
                if name.endswith(DATABASE_SUFFIXES)
                and os.path.isfile(os.path.join(directory, name))]
    except OSError:
        return []


def _vendored_db_dir() -> str | None:
    clam = guard.find_clamscan()
    if not clam:
        return None
    root = guard.vendored_root(clam)
    if root:
        candidate = os.path.join(root, "db")
        if _database_files(candidate):
            return candidate
    env_db = os.environ.get("TORRENTGUARD_CLAMDB")
    if env_db and _database_files(env_db):
        return env_db
    return None


def _parse_header_date(path: str) -> datetime | None:
    """Read the `ClamAV-VDB:dd Mon yyyy HH-MM +zzzz:...` header."""
    try:
        with open(path, "rb") as fh:
            line = fh.readline(300).decode("ascii", "replace").strip()
    except OSError:
        return None
    if not line.startswith("ClamAV-VDB:"):
        return None
    fields = line[len("ClamAV-VDB:"):].split(":", 1)[0].strip()
    try:
        return datetime.strptime(fields, "%d %b %Y %H-%M %z")
    except ValueError:
        return None


def database_date(directory: str | None = None) -> datetime | None:
    """Newest definition header date; falls back to file mtime."""
    files = _database_files(directory or db_dir())
    dates = [d for d in (_parse_header_date(path) for path in files) if d]
    if dates:
        return max(dates)
    if files:
        try:
            return datetime.fromtimestamp(max(os.path.getmtime(p)
                                              for p in files), timezone.utc)
        except OSError:
            pass
    return None


def _load_status() -> dict:
    try:
        with open(status_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_status(data: dict) -> None:
    _STATUS_CACHE["at"] = 0.0
    _STATUS_CACHE["value"] = None
    os.makedirs(state_dir(), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".clamav-", dir=state_dir())
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, status_path())
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _record_failure(error: str) -> None:
    old = _load_status()
    _save_status({
        "version": STATUS_VERSION,
        "last_attempt": time.time(),
        "last_success": old.get("last_success"),
        "error": error[:500],
    })


def find_freshclam(clamscan: str | None = None) -> str | None:
    clamscan = clamscan or guard.find_clamscan()
    override = os.environ.get("TORRENTGUARD_FRESHCLAM")
    if override and os.path.isfile(override) and os.access(override, os.X_OK):
        return override
    if clamscan:
        folder = os.path.dirname(clamscan)
        for name in ("freshclam", "freshclam.exe"):
            sibling = os.path.join(folder, name)
            if os.path.isfile(sibling) and os.access(sibling, os.X_OK):
                return sibling
        root = guard.vendored_root(clamscan)
        if root:
            for rel in (("usr", "bin", "freshclam"),
                        ("freshclam.exe",)):
                candidate = os.path.join(root, *rel)
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    return candidate
    for candidate in ("freshclam", "freshclam.exe", "/usr/bin/freshclam",
                      "/usr/local/bin/freshclam",
                      r"C:\Program Files\ClamAV\freshclam.exe",
                      r"C:\Program Files (x86)\ClamAV\freshclam.exe"):
        found = (candidate if os.path.isabs(candidate) else
                 shutil.which(candidate))
        if found and os.path.isfile(found) and os.access(found, os.X_OK):
            return found
    return None


def _write_config(freshclam: str | None = None) -> None:
    os.makedirs(db_dir(), exist_ok=True)
    config = (
        f"DatabaseDirectory {db_dir()}\n"
        "DatabaseMirror database.clamav.net\n"
        "Checks 1\nLogTime yes\n"
        "CompressLocalDatabase no\n"
    )
    root = guard.vendored_root(freshclam) if freshclam else None
    certs = guard.clamav_certs_dir(root) if root else None
    if certs:
        config += f"CVDCertsDirectory {certs}\n"
    with open(_config_path(), "w", encoding="utf-8") as fh:
        fh.write(config)
    os.chmod(_config_path(), 0o600)


def _environment(freshclam: str) -> dict:
    env = dict(os.environ)
    root = guard.vendored_root(freshclam)
    if root:
        if os.name != "nt":
            lib = os.path.join(root, "usr", "lib")
            env["LD_LIBRARY_PATH"] = lib + (
                ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        certs = guard.clamav_certs_dir(root)
        if certs:
            env["CVD_CERTS_DIR"] = certs
    return env


def _tail(text: str, limit: int = 300) -> str:
    text = " ".join((text or "").split())
    return text[-limit:] if text else "no output"


def update_once(*, clamscan: str | None = None,
                freshclam: str | None = None, log=None,
                timeout: float = UPDATE_TIMEOUT) -> bool:
    """Run freshclam once.  Never raises; records success/failure."""
    try:
        freshclam = freshclam or find_freshclam(clamscan)
        if not freshclam:
            _record_failure("freshclam not found")
            if log:
                log("ClamAV definitions: update failed — freshclam not found")
            return False
        _write_config(freshclam)
        cmd = [freshclam, "--stdout", "--no-warnings",
               "--config-file=" + _config_path(),
               "--datadir=" + db_dir()]
        root = guard.vendored_root(freshclam)
        certs = guard.clamav_certs_dir(root) if root else None
        if certs:
            cmd.append("--cvdcertsdir=" + certs)
        try:
            result = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=timeout, env=_environment(freshclam),
                check=False)
        except subprocess.TimeoutExpired:
            _record_failure(f"freshclam timed out after {timeout:g}s")
            if log:
                log(f"ClamAV definitions: update timed out after {timeout:g}s; "
                    "using existing definitions")
            return False
        except Exception as exc:                       # noqa: BLE001
            _record_failure(f"freshclam error: {exc}")
            if log:
                log(f"ClamAV definitions: update failed — {exc}")
            return False
        if result.returncode != 0:
            detail = _tail(result.stderr or result.stdout)
            _record_failure(detail)
            if log:
                log(f"ClamAV definitions: update failed — {detail}")
            return False
        date = database_date(db_dir())
        if date is None:
            _record_failure("freshclam succeeded but no database files")
            if log:
                log("ClamAV definitions: update failed — no database files")
            return False
        now = time.time()
        _save_status({
            "version": STATUS_VERSION,
            "last_attempt": now,
            "last_success": now,
            "error": "",
        })
        if log:
            log(f"ClamAV definitions: updated ({date:%Y-%m-%d})")
            if now - date.timestamp() > STALE_AFTER:
                log(f"ClamAV definitions: warning — {date:%Y-%m-%d} is "
                    f"{(now - date.timestamp()) / 86400:.1f} days old")
        return True
    except Exception as exc:                           # noqa: BLE001
        try:
            _record_failure(f"updater crashed: {exc}")
        except Exception:
            pass
        if log:
            try:
                log(f"ClamAV definitions: update failed — {exc}")
            except Exception:
                pass
        return False


def load_status(*, force: bool = False) -> dict:
    cache_key = state_dir()
    if (not force and _STATUS_CACHE["value"] is not None
            and _STATUS_CACHE["key"] == cache_key
            and time.monotonic() - _STATUS_CACHE["at"] < 15):
        return _STATUS_CACHE["value"]
    st = _load_status()
    ready = bool(st.get("last_success")) and bool(_database_files(db_dir()))
    user_date = database_date(db_dir())
    date = user_date or database_date(_vendored_db_dir())
    if date is None and st.get("last_success"):
        try:
            date = datetime.fromtimestamp(float(st["last_success"]),
                                          timezone.utc)
        except (TypeError, ValueError, OSError):
            date = None
    now = time.time()
    age_days = ((now - date.timestamp()) / 86400) if date else None
    result = {
        "ready": ready,
        "date": date,
        "date_text": date.strftime("%Y-%m-%d") if date else "",
        "age_days": age_days,
        "stale": bool(age_days is not None and age_days > 3),
        "not_updated": not ready,
        "error": str(st.get("error") or ""),
        "last_success": st.get("last_success"),
    }
    _STATUS_CACHE["at"] = time.monotonic()
    _STATUS_CACHE["value"] = result
    _STATUS_CACHE["key"] = cache_key
    return result


def refresh_if_stale(log=None, timeout: float = UPDATE_TIMEOUT) -> bool:
    """CLI entry point: update before scanning when definitions are stale."""
    try:
        status = load_status()
        if status["ready"] and not status["stale"]:
            return False
        if log:
            log("ClamAV definitions are stale; updating before scan")
        return update_once(log=log, timeout=timeout)
    except Exception as exc:                       # noqa: BLE001
        if log:
            try:
                log(f"ClamAV definitions: update failed — {exc}")
            except Exception:
                pass
        return False


def definitions_ready() -> bool:
    try:
        return bool(load_status()["ready"])
    except Exception:
        return False


def usable_db_dir() -> str | None:
    """Directory for clamscan only after a successful app update."""
    try:
        st = load_status()
        if st["ready"] and _database_files(db_dir()):
            return db_dir()
    except Exception:
        pass
    return None


class Updater:
    """One daemon thread: update now, then every six hours."""

    def __init__(self, log, interval: int = INTERVAL) -> None:
        self.log = log
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="torrentguard-clam-updater")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.log:
                    self.log("ClamAV definitions: checking for updates")
                update_once(log=self.log)
            except Exception as exc:                   # noqa: BLE001
                try:
                    if self.log:
                        self.log(f"ClamAV definitions: update failed — {exc}")
                except Exception:
                    pass
            self._stop.wait(self.interval)
