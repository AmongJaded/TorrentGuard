"""Application logic for the GUI: resolve a source, pick files, start a job.

The GUI no longer runs a torrent engine inside its own process.  Every download
is a detached `torrentguard download` job (`jobs.py`), which gives the main
window exactly what it should show — *downloads*, not their file tables — and
makes background running, multiple concurrent downloads and crash-transparency
fall out for free.

File selection happens once per torrent, in a dialog fed by this module:
`resolve()` parses a .torrent or resolves a magnet, `rows_from_meta()` applies
safe-mode defaults, and `start_download()` turns the ticks into an explicit
`--files` list for the CLI job.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from dataclasses import dataclass, field
from enum import Enum

from . import runtime, config as config_mod
from . import jobs, magnet, metainfo, netshield, upload_user, win_sandbox
from .metainfo import MetaInfo
from .paths import DEFAULT_DIR, resolve_download_dir
from .signatures import Risk


class Phase(str, Enum):
    IDLE = "idle"
    RESOLVING = "resolving"
    SELECTING = "selecting"
    RUNNING = "running"
    ERROR = "error"


@dataclass(slots=True)
class Settings:
    download_dir: str = DEFAULT_DIR
    safe_mode: bool = True
    scan_after: bool = True
    incremental_scan: bool = False
    scan_workers: int = 0          # 0 = automatic (quarter of cores)
    scan_adaptive: bool = True     # auto-drop to 1 worker when CPU is busy
    quarantine_caution: bool = False
    max_download_kbps: float = 0.0
    max_active_downloads: int = 0
    only_on_ac: bool = False
    night: str = ""
    max_upload_kbps: float = 0.0
    sandbox_downloads: bool = False
    sandbox_uploads: bool = True
    notify: bool = True
    vpn_iface: str | None = None
    require_vpn: bool = False
    magnet_timeout: float = 40.0
    theme: str = "linen"
    theme_chosen: bool = False
    window_geometry: str = ""
    magnet_peer_hints: list[tuple[str, int]] = field(default_factory=list)


@dataclass(slots=True)
class FileRow:
    number: int                 # 1-based, what the user sees
    relpath: str
    size: int
    risk: int
    selected: bool
    reasons: str = ""

    @property
    def badge(self) -> str:
        return {0: "safe", 1: "warn", 2: "BLOCK"}[self.risk]

    @property
    def mark(self) -> str:
        return "[x]" if self.selected else "[ ]"


def download_totals(job: dict) -> tuple[int, int]:
    """(verified/total bytes) for a download job.

    ``downloaded`` is this session's wire bytes; after a resume it starts near
    zero even when most pieces are already on disk. Prefer the persistent
    ``verified`` byte count so a resumed 81% job never looks like a new one.
    """
    total = int(job.get("size") or 0)
    raw = job.get("verified")
    if raw is None:
        verified = int(job.get("downloaded") or 0)
        try:
            percent = float(job.get("percent") or 0)
        except (TypeError, ValueError):
            percent = 0.0
        if total and 0 < percent < 100 and job.get("status") != "done":
            # Legacy records have no verified byte count; percent is derived
            # from verified pieces, so use it rather than session bytes.
            verified = max(verified, int(total * percent / 100))
    else:
        try:
            verified = int(raw)
        except (TypeError, ValueError):
            verified = 0
    if job.get("status") == "done" and total:
        verified = max(verified, total)
    return verified, total


def context_action(job: dict | None) -> tuple[str, str]:
    """Label and action for the single primary job button.

    Everything else lives in the Actions menu; this keeps the main window from
    presenting one button per operation.
    """
    if not job:
        return "No selection", ""
    status = job.get("status", "")
    kind = job.get("kind", "download")
    if status == "running":
        return ("Stop", "stop") if kind == "seed" else ("Pause", "pause")
    if status == "done":
        return "Open folder", "open_folder"
    return "Resume", "resume"


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TiB"


def human_time(seconds: float | None) -> str:
    if seconds is None or seconds <= 0 or seconds > 86400 * 30:
        return "--:--"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"


def load_settings() -> Settings:
    return config_mod.apply_dict(Settings(), config_mod.load())


class AppState:
    def __init__(self, settings: Settings | None = None) -> None:
        loaded_from_config = settings is None
        self.settings = settings or load_settings()
        changed = False
        legacy = {"sakura": "rose", "moonlit": "indigo", "matcha": "sage"}
        if self.settings.theme in legacy:
            self.settings.theme = legacy[self.settings.theme]
            changed = True
        if loaded_from_config and not self.settings.theme_chosen:
            # Daylight was the old unselected default; migrate once to Linen.
            if self.settings.theme == "daylight":
                self.settings.theme = "linen"
            self.settings.theme_chosen = True
            changed = True
        if changed:
            try:
                self.save_settings()
            except Exception:
                pass
        self.phase = Phase.IDLE
        self.meta: MetaInfo | None = None
        self.source = ""
        self.torrent_path = ""
        self.rows: list[FileRow] = []
        self.error = ""
        self.log_lines: list[str] = []
        self.selected_job = ""
        self.on_change = None
        self._lock = threading.Lock()
        # Guards against a slow magnet A overwriting torrent B resolved later.
        self._resolve_generation = 0

    def save_settings(self) -> bool:
        return config_mod.save(config_mod.settings_dict(self.settings))

    def export_settings(self, path: str) -> bool:
        import shutil
        self.save_settings()
        try:
            shutil.copy2(config_mod.CONFIG_PATH, path)
            os.chmod(path, 0o600)
        except OSError as exc:
            self.log(f"export failed: {exc}")
            return False
        self.log(f"settings exported to {path}")
        return True

    def import_settings(self, path: str) -> bool:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            self.log(f"import failed: {exc}")
            return False
        if not isinstance(data, dict):
            self.log("import failed: not a settings file")
            return False
        self.save_settings()
        try:
            import shutil
            shutil.copy2(config_mod.CONFIG_PATH,
                         config_mod.CONFIG_PATH + ".bak")
        except OSError:
            pass
        config_mod.apply_dict(self.settings, data)
        self.save_settings()
        self.log(f"settings imported from {path}")
        self._changed()
        return True

    # -- plumbing --------------------------------------------------------
    def log(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            self.log_lines.append(f"{stamp}  {message}")
            del self.log_lines[:-500]
        self._changed()

    def _changed(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                pass

    # -- resolving -------------------------------------------------------
    def resolve(self, source: str) -> bool:
        source = (source or "").strip().strip("'\"")
        if not source:
            return False
        self.error = ""
        self.source = source
        self.meta = None
        self.rows = []
        self.torrent_path = ""
        self._resolve_generation += 1
        generation = self._resolve_generation
        if metainfo.looks_like_magnet(source):
            try:
                info = metainfo.parse_magnet(source)
            except metainfo.TorrentError as exc:
                self._fail(str(exc))
                return False
            self.phase = Phase.RESOLVING
            self.log(f"magnet {info.info_hash_hex}: fetching metadata")
            threading.Thread(target=self._resolve_magnet, args=(info, generation),
                             name="tg-magnet", daemon=True).start()
            self._changed()
            return True
        if not os.path.isfile(source):
            self._fail(f"no such file: {source}")
            return False
        try:
            meta = metainfo.read_torrent_file(source)
        except (metainfo.TorrentError, OSError) as exc:
            self._fail(str(exc))
            return False
        self._ready(meta, source)
        return True

    def _resolve_magnet(self, info, generation: int) -> None:
        try:
            hints = self.settings.magnet_peer_hints or None
            meta = asyncio.run(magnet.metadata_from_magnet(
                info, timeout=self.settings.magnet_timeout,
                peer_hints=hints, log=lambda msg: self.log(msg)))
        except Exception as exc:                       # noqa: BLE001
            if generation == self._resolve_generation:
                self._fail(str(exc))
            return
        if generation != self._resolve_generation:
            return                      # a newer source replaced this request
        try:
            out_dir = os.path.join(jobs.state_dir(), "torrents")
            os.makedirs(out_dir, exist_ok=True)
        except OSError as exc:
            if generation == self._resolve_generation:
                self._fail(f"cannot store the resolved torrent: {exc}")
            return
        path = os.path.join(out_dir, meta.info_hash_hex + ".torrent")
        try:
            with open(path, "wb") as fh:
                fh.write(metainfo.to_torrent_bytes(meta))
            os.chmod(path, 0o600)
        except OSError as exc:
            if generation == self._resolve_generation:
                self._fail(f"cannot store the resolved torrent: {exc}")
            return
        if generation == self._resolve_generation:
            self._ready(meta, path, log_prefix="metadata verified: ")

    def _ready(self, meta: MetaInfo, torrent_path: str,
               log_prefix: str = "opened: ") -> None:
        self.meta = meta
        self.torrent_path = torrent_path
        self.phase = Phase.SELECTING
        self.rows = self.rows_from_meta(meta)
        counts = meta.risk_summary()["counts"]
        self.log(f"{log_prefix}{meta.name}: {len(meta.files)} file(s), "
                 f"{human(meta.total_length)} — safe={counts['safe']} "
                 f"caution={counts['caution']} danger={counts['danger']}")
        self._changed()

    def _fail(self, message: str) -> None:
        self.error = message
        self.phase = Phase.ERROR
        self.log(f"error: {message}")
        self._changed()

    # -- file rows -------------------------------------------------------
    def rows_from_meta(self, meta: MetaInfo) -> list[FileRow]:
        rows = []
        for index, entry in enumerate(meta.files):
            selected = True
            if self.settings.safe_mode and entry.risk == Risk.DANGER:
                selected = False
            rows.append(FileRow(
                number=index + 1, relpath=entry.relpath, size=entry.length,
                risk=int(entry.risk), selected=selected,
                reasons="; ".join((entry.assessment.reasons
                                   if entry.assessment else [])[:2])))
        return rows

    def toggle_row(self, number: int) -> None:
        for row in self.rows:
            if row.number == number:
                row.selected = not row.selected
                self._changed()
                return

    def select_all(self, value: bool) -> None:
        for row in self.rows:
            row.selected = value
        self._changed()

    def select_safe_only(self) -> None:
        for row in self.rows:
            row.selected = row.risk != int(Risk.DANGER)
        self._changed()

    def selected_rows(self) -> list[FileRow]:
        return [row for row in self.rows if row.selected]

    def selected_bytes(self) -> int:
        return sum(row.size for row in self.rows if row.selected)

    def selected_numbers(self) -> list[int]:
        return [row.number for row in self.rows if row.selected]

    def danger_selected(self) -> int:
        return sum(1 for row in self.rows
                   if row.selected and row.risk == int(Risk.DANGER))

    # -- starting --------------------------------------------------------
    def can_start(self) -> tuple[bool, str]:
        if self.meta is None or self.phase != Phase.SELECTING:
            if self.phase == Phase.RESOLVING:
                return False, "resolving magnet metadata…"
            return False, "open a torrent or magnet first"
        if not self.selected_rows():
            return False, "no files selected"
        if not self.meta.trackers:
            return False, "this torrent has no usable tracker"
        free = 0
        try:
            import shutil
            free = shutil.disk_usage(os.path.dirname(
                self.settings.download_dir) or ".").free
        except OSError:
            free = 1 << 62
        if self.selected_bytes() > free:
            return False, f"not enough disk space ({human(free)} free)"
        if self.settings.require_vpn:
            ok, reason = netshield.make_vpn_guard(
                self.settings.vpn_iface, require=True)()
            if not ok:
                return False, f"VPN guard: {reason}"
        return True, ""

    def _job_data_key(self, job: dict) -> str:
        return self._job_data_path(job)

    def _progress_key(self, job: dict) -> tuple[float, int]:
        percent = job.get("percent")
        try:
            percent = float(percent)
        except (TypeError, ValueError):
            percent = 0.0
        pieces = str(job.get("pieces") or "")
        try:
            done = int(pieces.split("/", 1)[0])
        except (ValueError, IndexError):
            done = 0
        return percent, done

    def duplicate_jobs(self) -> list[dict]:
        if not self.torrent_path:
            return []
        target = os.path.abspath(os.path.join(
            self.settings.download_dir,
            self.meta.name if self.meta is not None else ""))
        found = []
        for job in self.jobs():
            if job.get("status") not in ("running", "paused", "stopped",
                                         "error", "done"):
                continue
            if (job.get("source") == self.torrent_path
                    or self._job_data_key(job) == target):
                found.append(job)
        return found

    def best_resume_job(self, job_id: str) -> dict | None:
        """Pick the same-data job with the most verified progress.

        A paused/stopped job from a missing intermediate state can sit at 0%
        while a sibling record for the same download already has most pieces.
        Resuming the 0% record looks like starting over, so prefer the sibling.
        """
        job = self.job(job_id)
        if job is None:
            return None
        key = self._job_data_key(job)
        candidates = [
            item for item in self.jobs()
            if self._job_data_key(item) == key
            and item.get("status") in ("running", "paused", "stopped",
                                       "error", "failed")
        ]
        if not candidates:
            return job
        return max(candidates, key=self._progress_key)

    def data_path_for(self, job: dict) -> str:
        return self._job_data_path(job)

    def _job_data_path(self, job: dict) -> str:
        """Best path for a job's own data, even for records with a short label.

        Older records have no `data_path`; recover the real torrent name from
        the source file instead of using the 60-character display label.
        """
        explicit = job.get("data_path")
        if explicit:
            return os.path.abspath(explicit)
        folder = job.get("download_dir") or self.settings.download_dir
        source = job.get("source") or ""
        name = ""
        if source.lower().endswith(".torrent") and os.path.isfile(source):
            try:
                name = metainfo.read_torrent_file(source).name
            except (metainfo.TorrentError, OSError):
                name = ""
        if not name:
            name = str(job.get("name") or "")
        return os.path.abspath(os.path.join(
            folder, name or job.get("label") or ""))

    def delete_data(self, job_id: str) -> tuple[bool, str]:
        """Delete one download's data (and its record); never running jobs."""
        job = self.job(job_id)
        if job is None:
            return False, "no such job"
        if job.get("status") in ("running", "paused"):
            return False, "stop the job first"
        if job.get("kind") not in (None, "download"):
            return False, "only downloaded files are removed here"
        folder = os.path.abspath(job.get("download_dir")
                                 or self.settings.download_dir)
        target = os.path.abspath(self.data_path_for(job))
        if not target.startswith(folder + os.sep):
            return False, "refusing to delete outside the download folder"
        import shutil
        try:
            if os.path.islink(target):
                os.unlink(target)
            elif os.path.isdir(target):
                shutil.rmtree(target)
            elif os.path.exists(target):
                os.unlink(target)
            else:
                jobs.remove(job_id)
                self.log(f"record removed (data was already gone): {job_id}")
                self._changed()
                return True, target
        except OSError as exc:
            return False, f"delete failed: {exc}"
        jobs.remove(job_id)
        self.log(f"deleted data and record: {target}")
        if self.selected_job == job_id:
            self.selected_job = ""
        self._changed()
        return True, target

    def start_download(self, *, scan_after: bool | None = None) -> str:
        ok, reason = self.can_start()
        if not ok:
            self.log(f"cannot start: {reason}")
            return ""
        assert self.meta is not None
        try:
            folder, notice = resolve_download_dir(self.settings.download_dir)
        except OSError as exc:
            self.error = str(exc)
            self.log(f"cannot start: {self.error}")
            return ""
        if notice:
            self.log(notice)
        scan = self.settings.scan_after if scan_after is None else bool(scan_after)
        argv = runtime.command("download",
                self.torrent_path, "-d", folder,
                "--yes", "--quiet",
                "--files", ",".join(str(n) for n in self.selected_numbers()))
        if self.settings.max_download_kbps:
            argv += ["--max-download", str(self.settings.max_download_kbps)]
        if not scan:
            argv.append("--no-scan")
        if self.settings.quarantine_caution:
            argv.append("--quarantine-caution")
        if self.settings.scan_workers > 0:
            argv += ["--workers", str(self.settings.scan_workers)]
        if not self.settings.scan_adaptive:
            argv.append("--no-adaptive")
        if self.settings.sandbox_downloads and (
                os.name != "nt" or win_sandbox.available()):
            argv.append("--isolated")
        if self.settings.vpn_iface:
            argv += ["--vpn", self.settings.vpn_iface]
        if self.settings.require_vpn:
            argv.append("--require-vpn")
        env = {"TG_NO_NOTIFY": "1"} if not self.settings.notify else {}
        extra = {"source": self.torrent_path,
                 "download_dir": folder,
                 "data_path": os.path.join(folder, self.meta.name),
                 "files": len(self.selected_numbers()),
                 "scan_after": bool(scan),
                 "size": self.selected_bytes()}
        running = [job for job in jobs.list_jobs(active_only=True)
                   if job.get("kind") == "download"
                   and job.get("status") == "running"]
        limit = int(self.settings.max_active_downloads or 0)
        allowed, why = self.schedule_allows()
        if limit > 0 and len(running) >= limit:
            queued_extra = dict(extra, queue_reason="active limit reached")
            job = jobs.enqueue(argv, kind="download",
                               label=self.meta.name[:60], extra=queued_extra)
            self.log(f"queued as job {job['id']} ({len(running)}/{limit} active)")
        elif not allowed:
            queued_extra = dict(extra, queue_reason=why)
            job = jobs.enqueue(argv, kind="download",
                               label=self.meta.name[:60], extra=queued_extra)
            self.log(f"queued as job {job['id']} — {why}")
        else:
            job = jobs.spawn(argv, kind="download",
                             label=self.meta.name[:60], extra_env=env,
                             extra=extra)
        self.selected_job = job["id"]
        self.phase = Phase.RUNNING
        self.log(f"download started as job {job['id']} "
                 f"({len(self.selected_rows())} file(s), "
                 f"{human(self.selected_bytes())})")
        self._changed()
        return job["id"]

    # -- jobs ------------------------------------------------------------
    def jobs(self) -> list[dict]:
        return jobs.list_jobs(active_only=False)

    def active_jobs(self) -> list[dict]:
        return [job for job in self.jobs() if job.get("status") == "running"]

    def job(self, job_id: str) -> dict | None:
        return next((job for job in self.jobs() if job["id"] == job_id), None)

    def schedule_allows(self) -> tuple[bool, str]:
        if self.settings.only_on_ac:
            supplies = []
            try:
                for name in os.listdir("/sys/class/power_supply"):
                    path = os.path.join("/sys/class/power_supply", name,
                                        "online")
                    if os.path.exists(path):
                        with open(path) as fh:
                            supplies.append(fh.read().strip() == "1")
            except OSError:
                supplies = []
            if supplies and not any(supplies):
                return False, "on battery (only-on-AC is set)"
        window = (self.settings.night or "").strip()
        if window:
            try:
                start_text, end_text = window.split("-", 1)
                start, end = int(start_text), int(end_text)
                if not (0 <= start <= 23 and 0 <= end <= 23):
                    raise ValueError("hour outside 0..23")
                hour = time.localtime().tm_hour
                allowed = (start <= hour < end if start <= end
                           else hour >= start or hour < end)
                if not allowed:
                    return False, f"outside the {window} download window"
            except (ValueError, TypeError):
                pass
        return True, ""

    def process_queue(self) -> int:
        """Start queued downloads while there are free slots."""
        if not self.schedule_allows()[0]:
            return 0
        limit = int(self.settings.max_active_downloads or 0)
        all_jobs = [job for job in jobs.list_jobs(active_only=True)
                    if job.get("kind") == "download"]
        running = [job for job in all_jobs if job.get("status") == "running"]
        queued = sorted((job for job in all_jobs
                         if job.get("status") == "queued"),
                        key=lambda job: job.get("started", 0))
        slots = len(queued) if limit <= 0 else max(0, limit - len(running))
        started = 0
        for job in queued[:slots]:
            try:
                started_job = jobs.start_queued(job["id"])
            except Exception as exc:                 # noqa: BLE001
                jobs.update(job["id"], status="error",
                            error=f"could not start queued job: {exc}")
                self.log(f"queued job {job['id']} failed to start: {exc}")
                continue
            if started_job is not None:
                started += 1
                self.log(f"started queued job {job['id']}")
        if started:
            self._changed()
        return started

    def pause_job(self, job_id: str) -> bool:
        ok = jobs.pause(job_id)
        self.log(f"job {job_id} {'paused' if ok else 'cannot be paused'}")
        self._changed()
        return ok

    def resume_job(self, job_id: str) -> bool:
        target = self.best_resume_job(job_id)
        if target is None:
            self.log(f"job {job_id} cannot be resumed")
            self._changed()
            return False
        resumed_id = target["id"]
        job = jobs.resume(resumed_id)
        if job is None:
            self.log(f"job {resumed_id} cannot be resumed")
        else:
            self.selected_job = resumed_id
            if resumed_id != job_id:
                self.log(f"resumed {resumed_id} instead of {job_id}: "
                         "same data has more progress")
            else:
                self.log(f"job {resumed_id} resumed")
        self._changed()
        return job is not None

    def restart_job(self, job_id: str) -> bool:
        job = jobs.restart(job_id)
        self.log(f"job {job_id} {'restarted' if job else 'cannot be restarted'}")
        self._changed()
        return job is not None

    def stop_job(self, job_id: str) -> bool:
        ok = jobs.stop(job_id)
        self.log(f"job {job_id} {'stopped' if ok else 'not found'}")
        self._changed()
        return ok

    def clear_finished(self) -> int:
        removed = 0
        for job in self.jobs():
            # Never drop a record whose process is still alive (paused jobs
            # would otherwise be stranded with no way to resume or stop them).
            if job.get("status") in ("running", "paused", "queued"):
                continue
            if jobs.remove(job["id"]):
                removed += 1
        self.log(f"removed {removed} finished job record(s)")
        self._changed()
        return removed

    def remove_job(self, job_id: str) -> bool:
        job = self.job(job_id)
        if job is not None and job.get("status") in ("running", "paused",
                                                      "queued"):
            self.log(f"job {job_id} is still active; stop it before removing "
                     "its record")
            self._changed()
            return False
        ok = jobs.remove(job_id)
        if self.selected_job == job_id:
            self.selected_job = ""
        self._changed()
        return ok

    def open_folder(self, job: dict | None = None) -> None:
        folder = (job or {}).get("download_dir") or self.settings.download_dir
        if not os.path.isdir(folder):
            self.log(f"folder does not exist yet: {folder}")
            return
        self._open_path(folder)

    def share_job(self, job: dict) -> str:
        """Share a finished download (upload only, sandboxed)."""
        folder = job.get("download_dir") or self.settings.download_dir
        candidate = self._job_data_path(job)
        if os.path.isdir(candidate):
            folder = candidate          # multi-file torrent: share only its folder
        elif os.path.isfile(candidate):
            folder = os.path.dirname(candidate)   # single file: share its parent
        return self.share_paths(job.get("source") or "", folder)

    def share_paths(self, torrent: str, folder: str, *,
                    limit_kbps: float | None = None,
                    listen_port: int = 0,
                    share_bytes: int = 0) -> str:
        source, folder = torrent, folder
        if not (source.lower().endswith(".torrent") and os.path.isfile(source)):
            self.log("no .torrent file to share")
            return ""
        limit = self.settings.max_upload_kbps if limit_kbps is None else limit_kbps
        argv = runtime.command("seed", source,
                "--share", folder, "--limit", str(limit), "--quiet")
        if listen_port:
            argv += ["--listen", str(listen_port)]
        if share_bytes:
            argv += ["--share-bytes", str(share_bytes)]
        if self.settings.notify:
            argv.append("--notify")
        # bubblewrap only exists on POSIX; Windows shares as the current user
        # with the seeder's read-only, hash-checked file access.
        if self.settings.sandbox_uploads and (
                os.name != "nt" or win_sandbox.available()):
            argv.append("--isolated")
        status = upload_user.status_path("seed")
        argv += ["--status-file", status]
        env = {"TG_NO_NOTIFY": "1"} if not self.settings.notify else {}
        share = jobs.spawn(argv, kind="seed", status_path=status,
                           label=os.path.basename(folder.rstrip("/"))[:60],
                           extra_env=env,
                           extra={"download_dir": folder, "source": source})
        self.log(f"sharing {folder} as job {share['id']}")
        self._changed()
        return share["id"]

    def scan_path(self, folder: str) -> str:
        target = os.path.abspath(folder)
        if not os.path.isdir(target) and not os.path.isfile(target):
            self.log(f"no such file or folder: {target}")
            return ""
        argv = runtime.command("scan", target)
        if self.settings.incremental_scan:
            argv.append("--incremental")
        if self.settings.scan_workers > 0:
            argv += ["--workers", str(self.settings.scan_workers)]
        if not self.settings.scan_adaptive:
            argv.append("--no-adaptive")
        job = jobs.spawn(argv, kind="scan",
                         label=os.path.basename(target.rstrip("/"))[:60],
                         extra={"download_dir": target})
        self.log(f"scanning {target} as job {job['id']}")
        self._changed()
        return job["id"]

    def scan_folder(self) -> str:
        return self.scan_path(self.settings.download_dir)

    def scan_job(self, job: dict) -> str:
        """Scan only the completed download's own folder or single file."""
        folder = job.get("download_dir") or self.settings.download_dir
        candidate = self._job_data_path(job)
        if os.path.isdir(candidate) or os.path.isfile(candidate):
            return self.scan_path(candidate)
        return self.scan_path(folder)

    def watch_folder(self) -> str:
        folder = self.settings.download_dir
        os.makedirs(folder, exist_ok=True)
        argv = runtime.command("watch", folder,
                "-d", folder)
        job = jobs.spawn(argv, kind="watch", label="watch folder",
                         extra={"download_dir": folder})
        self.log(f"watching {folder} for new torrents as job {job['id']}")
        self._changed()
        return job["id"]

    def verify_job(self, job: dict) -> str:
        source = job.get("source") or ""
        if not (source.lower().endswith(".torrent") and os.path.isfile(source)):
            self.log("this job has no .torrent file to verify")
            return ""
        folder = job.get("download_dir") or self.settings.download_dir
        argv = runtime.command("verify", source,
                "-d", folder)
        verify = jobs.spawn(argv, kind="verify",
                            label=(job.get("label") or "verify")[:60],
                            extra={"download_dir": folder, "source": source})
        self.log(f"verifying {job.get('label', '')} as job {verify['id']}")
        self._changed()
        return verify["id"]

    def open_report(self, job: dict | None) -> None:
        path = (job or {}).get("report") or ""
        if not (path and os.path.isfile(path)):
            self.log("this job has no scan report")
            return
        self._open_path(path)

    def _open_path(self, path: str) -> None:
        import shutil
        import subprocess
        if os.name == "nt":
            try:
                os.startfile(path)  # type: ignore[attr-defined]
                return
            except OSError as exc:
                self.log(f"cannot open {path}: {exc}")
                return
        for opener in ("xdg-open", "kioclient6", "kioclient"):
            exe = shutil.which(opener)
            if exe:
                try:
                    subprocess.Popen([exe, path], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                    return
                except OSError:
                    continue
        self.log(f"file is at {path}")

    # -- display helpers -------------------------------------------------
    def job_progress_text(self, job: dict | None) -> str:
        if not job:
            return "no download selected"
        status = job.get("status", "")
        if status == "running":
            percent = job.get("percent", 0)
            rate = job.get("rate", 0) or 0
            peers = job.get("peers", 0)
            downloaded, total = download_totals(job)
            left = max(0, total - downloaded) if total else 0
            eta = left / rate if rate and left else None
            return (f"{percent:.1f}%   {human(rate)}/s   peers {peers}   "
                    f"{human(downloaded)} of {human(total) if total else '?'}   "
                    f"eta {human_time(eta)}")
        if status == "done":
            downloaded, _total = download_totals(job)
            return (f"complete — {human(downloaded)} downloaded, "
                    f"{human(job.get('uploaded', 0))} uploaded")
        if status == "error":
            return f"stopped: {job.get('error') or 'see log'}"
        return status or "idle"
