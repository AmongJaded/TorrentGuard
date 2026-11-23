"""UI-independent application state: everything the GUI needs, testable.

The tkinter layer only renders this object and forwards clicks.  All the
decisions -- what is selected, whether the download may start, what the risk
badges say, what happens after the download -- live here, so they can be
tested without a display.
"""

from __future__ import annotations

import asyncio
import os
import sys
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from enum import Enum

from . import guard, jobs, magnet, metainfo, netshield, signatures
from .engine import Engine, EngineConfig, EngineError, make_peer_id
from .metainfo import MetaInfo, TorrentError
from .signatures import Risk
from .storage import Storage

DEFAULT_DIR = os.path.join(os.path.expanduser("~"), "Downloads", "TorrentGuard")


class Phase(str, Enum):
    IDLE = "idle"
    METADATA = "metadata"
    PREFLIGHT = "preflight"
    DOWNLOADING = "downloading"
    SCANNING = "scanning"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class Settings:
    download_dir: str = DEFAULT_DIR
    safe_mode: bool = True
    scan_after: bool = True
    quarantine_caution: bool = False
    vpn_iface: str | None = None
    require_vpn: bool = False
    only_ext: str = ""
    announce_interval: int = 900
    read_timeout: float = 90.0
    no_peers_timeout: float = 90.0
    peer_hints: list[tuple[str, int]] = field(default_factory=list)
    recheck: bool = False
    magnet_timeout: float = 30.0
    max_download_kbps: float = 0.0
    max_upload_kbps: float = 0.0
    share_after: bool = False


@dataclass(slots=True)
class FileRow:
    index: int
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


class AppState:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.phase: Phase = Phase.IDLE
        self.meta: MetaInfo | None = None
        self.source: str = ""
        self.selection: list[bool] = []
        self.rows: list[FileRow] = []
        self.snapshot: dict = {}
        self.log_lines: list[str] = []
        self.scan_report = None
        self.error: str = ""
        self.engine: Engine | None = None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._cancel_requested = False
        self._audit: dict = {}
        self._audit_at = 0.0
        self._magnet_peers: list[tuple[str, int]] = []
        self._choke_warned = False
        self.on_change = None
        self.refresh_audit()

    # -- housekeeping ----------------------------------------------------
    def log(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            self.log_lines.append(f"{stamp}  {message}")
            del self.log_lines[:-400]
        self._changed()

    def _changed(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                pass

    @property
    def busy(self) -> bool:
        return self.phase in (Phase.DOWNLOADING, Phase.SCANNING, Phase.METADATA)

    def refresh_audit(self, force: bool = True) -> None:
        """Re-read interfaces/listeners, but not on every UI repaint."""
        now = time.monotonic()
        if not force and now - self._audit_at < 2.0:
            return
        self._audit_at = now
        try:
            self._audit = netshield.audit(require_vpn=self.settings.require_vpn,
                                          vpn_iface=self.settings.vpn_iface)
        except netshield.InterfaceError as exc:
            self._audit = {"error": str(exc), "notes": [], "interfaces": [],
                           "vpn_ifaces": [], "no_listener": True,
                           "listening_sockets": [], "mesh_ifaces": []}

    def badges(self) -> list[tuple[str, bool]]:
        """(label, is_good) chips for the header."""
        clam = guard.find_clamscan()
        self.refresh_audit(force=False)
        vpn_ok = self._audit.get("vpn_ok", True)
        vpn_label = "VPN: off" if not self.settings.vpn_iface else (
            f"VPN: {self.settings.vpn_iface}" if vpn_ok
            else f"VPN DOWN: {self.settings.vpn_iface}")
        return [
            ("no upload", True),
            ("no open port", self._audit.get("no_listener", True)),
            ("hash-verified", True),
            (vpn_label, vpn_ok),
            ("ClamAV on" if clam else "heuristics only", bool(clam)),
            ("safe mode" if self.settings.safe_mode else "ALL files", True),
        ]

    # -- opening a torrent -----------------------------------------------
    def open_torrent(self, path: str) -> bool:
        path = (path or "").strip().strip("'\"")
        if not path:
            return False
        if metainfo.looks_like_magnet(path):
            try:
                info = metainfo.parse_magnet(path)
            except TorrentError as exc:
                self.error = str(exc)
                self.log(f"bad magnet link: {exc}")
                self.phase = Phase.ERROR
                self._changed()
                return False
            self.meta = None
            self.rows = []
            self.selection = []
            self.error = ""
            self._magnet_peers = []
            self.phase = Phase.METADATA
            self.source = path
            self.log(f"magnet {info.info_hash_hex}: fetching metadata from peers")
            threading.Thread(target=self._resolve_magnet, args=(info,),
                             name="tg-magnet", daemon=True).start()
            self._changed()
            return True
        try:
            meta = metainfo.read_torrent_file(path)
        except (TorrentError, OSError) as exc:
            self.error = str(exc)
            self.log(f"cannot open torrent: {exc}")
            self.phase = Phase.ERROR
            self._changed()
            return False
        self.meta = meta
        self.source = path
        self.error = ""
        self.scan_report = None
        self.phase = Phase.PREFLIGHT
        self._apply_selection()
        counts = meta.risk_summary()["counts"]
        self.log(f"opened {meta.name}: {human(meta.total_length)}, "
                 f"{len(meta.files)} file(s) — safe={counts['safe']} "
                 f"caution={counts['caution']} danger={counts['danger']}")
        if counts["danger"]:
            self.log(f"{counts['danger']} executable/script file(s) are BLOCKED "
                     f"by safe mode and will not be downloaded")
        self._changed()
        return True

    def _resolve_magnet(self, info) -> None:
        try:
            meta = asyncio.run(magnet.metadata_from_magnet(
                info, timeout=self.settings.magnet_timeout,
                peer_hints=self.settings.peer_hints or None,
                peer_sink=self._magnet_peers,
                log=lambda msg: self.log(msg)))
        except magnet.MagnetError as exc:
            self.error = str(exc)
            self.log(f"magnet failed: {exc}")
            self.phase = Phase.ERROR
            self._changed()
            return
        except Exception as exc:                      # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self.log(f"magnet failed: {self.error}")
            self.phase = Phase.ERROR
            self._changed()
            return
        self.meta = meta
        self.phase = Phase.PREFLIGHT
        self._apply_selection()
        counts = meta.risk_summary()["counts"]
        self.log(f"metadata verified: {meta.name}, {len(meta.files)} file(s), "
                 f"{human(meta.total_length)} — safe={counts['safe']} "
                 f"caution={counts['caution']} danger={counts['danger']}")
        self._changed()

    def _apply_selection(self) -> None:
        assert self.meta is not None
        only = {e.strip().lower().lstrip(".")
                for e in self.settings.only_ext.split(",") if e.strip()}
        self.selection = []
        for f in self.meta.files:
            keep = True
            if self.settings.safe_mode and f.risk == Risk.DANGER:
                keep = False
            if only:
                keep = keep and signatures.extension_of(f.path[-1]) in only
            self.selection.append(keep)
        self.rows = [
            FileRow(index=i, relpath=f.relpath, size=f.length, risk=int(f.risk),
                    selected=self.selection[i],
                    reasons="; ".join((f.assessment.reasons if f.assessment else [])[:2]))
            for i, f in enumerate(self.meta.files)]

    def toggle_row(self, index: int) -> None:
        if not self.meta or not (0 <= index < len(self.rows)) or self.busy:
            return
        self.selection[index] = not self.selection[index]
        self.rows[index].selected = self.selection[index]
        self._changed()

    def select_all(self, value: bool) -> None:
        if not self.meta or self.busy:
            return
        self.selection = [value] * len(self.meta.files)
        for i, row in enumerate(self.rows):
            row.selected = value
        self._changed()

    def select_safe_only(self) -> None:
        if not self.meta or self.busy:
            return
        self.settings.safe_mode = True
        self._apply_selection()
        self._changed()

    def clear(self) -> None:
        if self.busy:
            return
        self.meta = None
        self.rows = []
        self.selection = []
        self.error = ""
        self.scan_report = None
        self.snapshot = {}
        self.phase = Phase.IDLE
        self._changed()

    # -- derived numbers -------------------------------------------------
    def selected_files(self) -> int:
        return sum(1 for s in self.selection if s)

    def selected_bytes(self) -> int:
        if not self.meta:
            return 0
        return sum(f.length for f, s in zip(self.meta.files, self.selection) if s)

    def blocked_count(self) -> int:
        if not self.meta:
            return 0
        return sum(1 for f, s in zip(self.meta.files, self.selection)
                   if not s and f.risk == Risk.DANGER)

    def can_start(self) -> tuple[bool, str]:
        if not self.meta:
            if self.phase == Phase.METADATA:
                return False, "resolving magnet metadata…"
            return False, "open a .torrent first"
        if self.busy:
            return False, "already running"
        if self.selected_files() == 0:
            return False, "no files selected"
        if not self.meta.trackers:
            return False, "this torrent has no usable tracker"
        if self.settings.require_vpn:
            ok, reason = netshield.make_vpn_guard(
                self.settings.vpn_iface, require=True)()
            if not ok:
                return False, f"VPN guard: {reason}"
        free = shutil.disk_usage(os.path.dirname(self.settings.download_dir)
                                 or ".").free
        if self.selected_bytes() > free:
            return False, f"not enough disk space ({human(free)} free)"
        return True, ""

    # -- running ---------------------------------------------------------
    def start(self) -> bool:
        ok, reason = self.can_start()
        if not ok:
            self.log(f"cannot start: {reason}")
            self._changed()
            return False
        assert self.meta is not None
        self._cancel_requested = False
        self.error = ""
        self.phase = Phase.DOWNLOADING
        self.snapshot = {}
        self.log("starting download (download-only: no upload, no listening port)")
        self._thread = threading.Thread(target=self._run, name="tg-app", daemon=True)
        self._thread.start()
        self._changed()
        return True

    def _run(self) -> None:
        try:
            asyncio.run(self._run_async())
        except Exception as exc:                       # never kill the GUI
            self.error = f"{type(exc).__name__}: {exc}"
            self.phase = Phase.ERROR
            self.log(f"engine crashed: {self.error}")
            self._changed()

    async def _run_async(self) -> None:
        assert self.meta is not None
        self._loop = asyncio.get_running_loop()
        if self._cancel_requested:
            self.phase = Phase.CANCELLED
            self._changed()
            return
        settings = self.settings
        os.makedirs(settings.download_dir, exist_ok=True)
        bind = None
        vpn_guard = None
        if settings.vpn_iface:
            try:
                bind = netshield.bind_address_for(settings.vpn_iface)
            except netshield.InterfaceError as exc:
                self.error = f"VPN guard: {exc}"
                self.phase = Phase.ERROR
                self.log(self.error)
                self._changed()
                return
            vpn_guard = netshield.make_vpn_guard(settings.vpn_iface,
                                                 require=settings.require_vpn)
            ok, reason = vpn_guard()
            self.log(f"network: {reason}")
            if settings.require_vpn and not ok:
                self.error = f"VPN guard: {reason}"
                self.phase = Phase.ERROR
                self._changed()
                return
        store = Storage(self.meta, settings.download_dir, selection=self.selection)
        cfg = EngineConfig(
            download_dir=settings.download_dir,
            peer_id=make_peer_id(),
            bind_address=bind,
            require_vpn=bool(vpn_guard and settings.require_vpn),
            announce_interval=settings.announce_interval,
            read_timeout=settings.read_timeout,
            no_peers_timeout=settings.no_peers_timeout,
            recheck=settings.recheck,
            max_download_bps=int(settings.max_download_kbps * 1024),
        )
        engine = Engine(self.meta, cfg, store=store, vpn_check=vpn_guard)
        hints = list(settings.peer_hints or []) + list(self._magnet_peers)
        if hints:
            engine.add_peer_hints(hints)
        self.engine = engine
        engine.on_progress = self._on_progress
        snap = await engine.run()
        with self._lock:
            self.snapshot = snap
        if snap["error"] and not snap["complete"]:
            self.error = snap["error"]
            self.log(f"stopped: {snap['error']}")
            self.phase = Phase.ERROR if not self._cancel_requested else Phase.CANCELLED
            self._changed()
            return
        if not snap["complete"]:
            self.phase = Phase.CANCELLED
            self.log("cancelled — verified pieces are kept for a later resume")
            self._changed()
            return
        self.log(f"download complete: {human(snap['verified'])} verified, "
                 f"uploaded {snap['uploaded']} bytes")
        if not settings.scan_after:
            self.phase = Phase.DONE
            self._changed()
            return
        self.phase = Phase.SCANNING
        self._changed()
        report = await asyncio.to_thread(
            guard.scan_download, settings.download_dir, self.meta,
            policy=guard.Policy(quarantine_caution=settings.quarantine_caution))
        self.scan_report = report
        for verdict in report.verdicts:
            if verdict.action == "quarantine":
                self.log(f"QUARANTINED {verdict.relpath}: {'; '.join(verdict.reasons[:2])}")
        self.log(f"scan: {len(report.verdicts)} checked, "
                 f"{len(report.dangerous)} dangerous, "
                 f"{len(report.quarantined)} quarantined")
        self.phase = Phase.DONE
        if self.settings.share_after:
            self.share_current()
        self._changed()

    def _on_progress(self, snap: dict) -> None:
        with self._lock:
            self.snapshot = snap
        peers = snap.get("peers", 0)
        choked = snap.get("choked", 0)
        if peers >= 5 and choked >= peers and not self._choke_warned:
            self._choke_warned = True
            self.log(f"all {peers} connected peers are choking us — this swarm "
                     f"is not sending data to a download-only client "
                     f"(it may be fake, or its upload slots are saturated). "
                     f"The app keeps trying fresh peers.")
        elif choked < peers:
            self._choke_warned = False
        self._changed()

    def cancel(self) -> None:
        if not self.busy:
            return
        self._cancel_requested = True
        loop = self._loop
        engine = self.engine
        if loop is not None and engine is not None:
            try:
                loop.call_soon_threadsafe(engine.request_stop)
            except RuntimeError:
                pass
        self.log("cancel requested")

    # -- sharing / background -------------------------------------------
    def _torrent_file_for_sharing(self) -> str:
        source = self.source
        if source.lower().endswith(".torrent") and os.path.isfile(source):
            return os.path.abspath(source)
        if self.meta is None:
            raise RuntimeError("no torrent loaded")
        out_dir = os.path.join(jobs.state_dir(), "torrents")
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, self.meta.info_hash_hex + ".torrent")
        if not os.path.exists(path):
            with open(path, "wb") as fh:
                fh.write(metainfo.to_torrent_bytes(self.meta))
            os.chmod(path, 0o600)
        return path

    def share_current(self) -> str:
        """Share the torrent just downloaded (upload only, sandboxed)."""
        if self.meta is None:
            return ""
        try:
            torrent = self._torrent_file_for_sharing()
        except Exception as exc:                       # noqa: BLE001
            self.log(f"cannot prepare sharing: {exc}")
            return ""
        return self.start_sharing(torrent, self.settings.download_dir,
                                  self.settings.max_upload_kbps)

    def start_sharing(self, torrent_path: str, share_dir: str,
                      limit_kbps: float = 0) -> str:
        share_dir = os.path.abspath(share_dir)
        label = os.path.basename(share_dir.rstrip("/")) or "share"
        job_id = jobs.new_id("seed", label)
        status = os.path.join(jobs.state_dir(), "jobs", f"seed-{job_id}.json")
        argv = [sys.executable, "-m", "torrentguard", "seed",
                os.path.abspath(torrent_path), "--share", share_dir,
                "--limit", str(float(limit_kbps or 0)), "--isolated",
                "--status-file", status, "--quiet"]
        job = jobs.spawn(argv, kind="seed", label=label, status_path=status,
                         job_id=job_id)
        self.log(f"sharing {share_dir} in the background (job {job['id']}, "
                 f"sandboxed, {('%g KiB/s' % limit_kbps) if limit_kbps else 'no'} "
                 f"upload limit)")
        self._changed()
        return job["id"]

    def start_background(self) -> str:
        """Start the current download as a detached background job."""
        if not self.source:
            self.log("nothing to download yet")
            return ""
        params = [sys.executable, "-m", "torrentguard", "download", self.source,
                  "-d", self.settings.download_dir, "--yes", "--quiet"]
        if self.settings.max_download_kbps:
            params += ["--max-download", str(self.settings.max_download_kbps)]
        if not self.settings.safe_mode:
            params.append("--all")
        if self.settings.only_ext:
            params += ["--only-ext", self.settings.only_ext]
        if not self.settings.scan_after:
            params.append("--no-scan")
        if self.settings.quarantine_caution:
            params.append("--quarantine-caution")
        if self.settings.vpn_iface:
            params += ["--vpn", self.settings.vpn_iface]
        if self.settings.require_vpn:
            params.append("--require-vpn")
        job = jobs.spawn(params, kind="download",
                         label=os.path.basename(self.source.rstrip("/"))[:60])
        self.log(f"download started in the background (job {job['id']}); "
                 f"it keeps running when this window closes")
        self._changed()
        return job["id"]

    def background_jobs(self) -> list[dict]:
        return jobs.list_jobs()

    def stop_job(self, job_id: str) -> bool:
        ok = jobs.stop(job_id)
        self.log(f"job {job_id} {'stopped' if ok else 'not found'}")
        self._changed()
        return ok

    def scan_existing(self) -> None:
        """Scan the download directory without a torrent (folder mode)."""
        if self.busy:
            return
        folder = self.settings.download_dir
        if not os.path.isdir(folder):
            self.log(f"no such folder: {folder}")
            return
        self.phase = Phase.SCANNING
        self._changed()
        try:
            report = guard.scan_download(
                folder, None,
                policy=guard.Policy(quarantine_caution=self.settings.quarantine_caution))
        finally:
            self.phase = Phase.DONE
        self.scan_report = report
        self.log(f"scan of {folder}: {len(report.verdicts)} files, "
                 f"{len(report.quarantined)} quarantined")
        self._changed()

    # -- post-download ---------------------------------------------------
    def open_folder(self) -> None:
        folder = self.settings.download_dir
        if not os.path.isdir(folder):
            return
        for opener in ("xdg-open", "kioclient6", "kioclient"):
            exe = shutil.which(opener)
            if exe:
                try:
                    subprocess.Popen([exe, folder], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                    return
                except OSError:
                    continue
        self.log(f"downloads are in {folder}")

    def progress_text(self) -> str:
        snap = self.snapshot
        if self.phase == Phase.METADATA:
            return "resolving magnet metadata from peers…"
        if not snap:
            if self.meta:
                return (f"ready: {self.selected_files()}/{len(self.meta.files)} files, "
                        f"{human(self.selected_bytes())}")
            return "open a .torrent file to begin"
        if snap.get("complete"):
            return (f"complete — {human(snap['verified'])} verified, "
                    f"{len(self.scan_report.quarantined) if self.scan_report else 0} "
                    f"quarantined")
        choked = snap.get("choked", 0)
        choke_note = f" ({choked} choking)" if choked else ""
        return (f"{snap.get('percent', 0):.1f}%   "
                f"{human(snap.get('rate', 0))}/s   "
                f"peers {snap.get('peers', 0)}{choke_note}   "
                f"{human(snap.get('left', 0))} left   "
                f"eta {human_time(snap.get('eta'))}")

    def summary_text(self) -> str:
        meta = self.meta
        if meta is None:
            if self.phase == Phase.METADATA:
                return "magnet link received — asking peers for the file list …"
            return "Download-only torrent client with a malware firewall."
        counts = meta.risk_summary()["counts"]
        return (f"{meta.name}\n"
                f"{human(meta.total_length)} · {len(meta.files)} file(s) · "
                f"{len(meta.trackers)} tracker(s)\n"
                f"risk: safe={counts['safe']} caution={counts['caution']} "
                f"danger={counts['danger']} · selected "
                f"{self.selected_files()}/{len(meta.files)} "
                f"({human(self.selected_bytes())})\n"
                f"sha1 {meta.info_hash_hex}")

    @property
    def audit(self) -> dict:
        return self._audit
