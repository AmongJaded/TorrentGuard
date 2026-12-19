"""Command-line interface.

    torrentguard info <file.torrent>
    torrentguard download <file.torrent> [--dir DIR] [--all] [--no-scan] ...
    torrentguard scan <dir>
    torrentguard audit
    torrentguard doctor

The CLI is the same engine as the GUI, with the same defaults: safe mode on
(executables are not downloaded), scanning on, VPN binding optional but
fail-closed when requested.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import time
from typing import Iterable

from . import (__version__, guard, magnet, metainfo, mktorrent, netshield,
               runtime, signatures, storage, upload_user, watch as watch_mod)
from .engine import Engine, EngineConfig, EngineError, make_peer_id
from .metainfo import MetaInfo, TorrentError
from .paths import DEFAULT_DIR, resolve_download_dir
from .signatures import Risk
from .storage import Storage

PROG = "torrentguard"


def _refresh_clamav_if_stale(policy: guard.Policy) -> None:
    if policy.effective_clamav() is None:
        return
    from . import clamupdate
    clamupdate.refresh_if_stale(
        log=lambda message: print(f"{PROG}: {message}", file=sys.stderr),
        timeout=90)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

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


def load_source(source: str, *, magnet_timeout: float = 30.0,
                peer_hints: list[tuple[str, int]] | None = None,
                extra_trackers: list[str] | None = None,
                peers_out: list[tuple[str, int]] | None = None) -> MetaInfo:
    source = source.strip().strip("'\"")
    if metainfo.looks_like_magnet(source):
        info = metainfo.parse_magnet(source)
        print(f"  magnet {info.info_hash_hex} — fetching metadata from peers …")
        try:
            meta = asyncio.run(magnet.metadata_from_magnet(
                info, timeout=magnet_timeout, peer_hints=peer_hints,
                extra_trackers=extra_trackers, peer_sink=peers_out,
                log=lambda msg: print(f"    {msg}")))
        except magnet.MagnetError as exc:
            raise TorrentError(str(exc)) from None
        print(f"  metadata verified: {meta.name}, {len(meta.files)} file(s), "
              f"{human(meta.total_length)}")
        return meta
    if not os.path.exists(source):
        raise TorrentError(f"no such file: {source}")
    ext = os.path.splitext(source)[1].lower()
    if ext == ".torrent":
        return metainfo.read_torrent_file(source)
    # a directory or single file: offer to make a torrent out of it
    raise TorrentError(
        f"{source} is not a .torrent file. Create one with:\n"
        f"  {PROG} create {source}")


def select_files(meta: MetaInfo, *, safe: bool, only_ext: str | None,
                 all_files: bool, files: str | None = None) -> list[bool]:
    if files:
        wanted: set[int] = set()
        for token in files.replace(" ", "").split(","):
            if not token:
                continue
            try:
                number = int(token)
            except ValueError:
                raise TorrentError(
                    f"--files expects file numbers, got {token!r}") from None
            if not 1 <= number <= len(meta.files):
                raise TorrentError(
                    f"--files number {number} is out of range (1..{len(meta.files)})")
            wanted.add(number - 1)
        if not wanted:
            raise TorrentError("--files selected no files")
        return [index in wanted for index in range(len(meta.files))]
    wanted_exts = None
    if only_ext:
        wanted_exts = {e.strip().lower().lstrip(".")
                       for e in only_ext.split(",") if e.strip()}
    selection: list[bool] = []
    for f in meta.files:
        keep = True
        if safe and f.risk == Risk.DANGER:
            keep = False
        if wanted_exts is not None:
            keep = keep and signatures.extension_of(f.path[-1]) in wanted_exts
        selection.append(keep)
    if all_files:
        selection = [True] * len(meta.files)
    return selection


def print_preflight(meta: MetaInfo, selection: list[bool]) -> None:
    summary = meta.risk_summary()
    print(f"\n  {meta.name}")
    print(f"  {human(meta.total_length)}   {len(meta.files)} file(s)   "
          f"{meta.piece_count} pieces   {len(meta.trackers)} tracker(s)")
    print(f"  info hash {meta.info_hash_hex}")
    if meta.comment:
        print(f"  comment   {meta.comment[:120]}")
    chosen = sum(1 for s in selection if s)
    chosen_bytes = sum(f.length for f, s in zip(meta.files, selection) if s)
    print(f"\n  risk: {summary['overall'].upper()}   "
          f"danger={summary['counts']['danger']} "
          f"caution={summary['counts']['caution']} "
          f"safe={summary['counts']['safe']}")
    for line in summary["lines"]:
        print("  " + line)
    print(f"\n  selected: {chosen}/{len(meta.files)} files, {human(chosen_bytes)}")
    blocked = [f for f, s in zip(meta.files, selection)
               if not s and f.risk == Risk.DANGER]
    if blocked:
        print(f"  SAFE MODE: {len(blocked)} executable/script file(s) will NOT "
              "be downloaded at all")
    for w in meta.warnings:
        print(f"  warning: {w}")


class ProgressPrinter:
    def __init__(self, quiet: bool = False) -> None:
        self.quiet = quiet
        self._last = 0.0
        self._tty = sys.stderr.isatty()
        self._last_line = ""

    def __call__(self, snap: dict) -> None:
        if self.quiet:
            return
        now = time.monotonic()
        if now - self._last < 0.5 and snap["percent"] < 100:
            return
        self._last = now
        line = (f"  {snap['percent']:5.1f}%  {human(snap['rate'])}/s  "
                f"peers {snap['peers']}/{snap['peers_known']}  "
                f"pieces {snap['pieces_done']}/{snap['pieces_total']}  "
                f"left {human(snap['left'])}  eta {human_time(snap['eta'])}  "
                f"up {snap['uploaded']}B")
        if self._tty:
            sys.stderr.write("\r" + line + " " * 6)
            sys.stderr.flush()
        elif line != self._last_line:
            print(line, flush=True)
        self._last_line = line

    def finish(self) -> None:
        if self._tty and not self.quiet:
            sys.stderr.write("\n")
            sys.stderr.flush()


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_info(args: argparse.Namespace) -> int:
    meta = load_source(args.source, magnet_timeout=args.magnet_timeout,
                       extra_trackers=args.tracker)
    selection = select_files(meta, safe=not args.all, only_ext=None,
                             all_files=args.all, files=getattr(args, "files", None))
    print_preflight(meta, selection)
    if meta.trackers:
        print("\n  trackers:")
        for url in meta.trackers:
            print(f"    {url}")
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    from . import jobs
    job_id = os.environ.get("TG_JOB_ID", "")
    if args.dry_run:
        return _cmd_download(args)      # show the plan, start nothing
    if args.isolated and not os.environ.get("TG_SANDBOXED"):
        return _run_isolated_download(args)
    if args.detach and not job_id:
        return _spawn_download(args)
    try:
        code = _cmd_download(args)
    except Exception as exc:                       # noqa: BLE001
        if job_id:
            jobs.update(job_id, status="error", error=f"{type(exc).__name__}: {exc}")
        raise
    if job_id:
        jobs.update(job_id, status="done" if code == 0 else "error")
        from .notify import notify
        label = os.path.basename(args.source.rstrip("/")) or "download"
        folder = os.path.abspath(os.path.expanduser(args.dir or DEFAULT_DIR))
        if code == 0:
            notify("TorrentGuard", f"{label}: download finished",
                   path=folder, label="Open folder")
        else:
            notify("TorrentGuard", f"{label}: stopped (see job log)",
                   path=folder, label="Open folder")
    return code


def _spawn_download(args: argparse.Namespace) -> int:
    """Start this download as a detached background job and return at once."""
    from . import jobs
    source = (os.path.abspath(args.source)
              if os.path.isfile(args.source) else args.source)
    argv = runtime.command("download", source)
    argv += ["-d", os.path.abspath(os.path.expanduser(args.dir or DEFAULT_DIR))]
    if args.all:
        argv.append("--all")
    if args.only_ext:
        argv += ["--only-ext", args.only_ext]
    if args.no_scan:
        argv.append("--no-scan")
    if args.quarantine_caution:
        argv.append("--quarantine-caution")
    if args.vpn:
        argv += ["--vpn", args.vpn]
    if args.require_vpn:
        argv.append("--require-vpn")
    if args.max_download:
        argv += ["--max-download", str(args.max_download)]
    if args.files:
        argv += ["--files", args.files]
    if args.isolated:
        argv.append("--isolated")
    if args.announce_port:
        argv += ["--announce-port", str(args.announce_port)]
    if args.magnet_timeout:
        argv += ["--magnet-timeout", str(args.magnet_timeout)]
    if args.tracker:
        for tracker_url in args.tracker:
            argv += ["--tracker", tracker_url]
    if args.peer:
        argv += ["--peer", str(args.peer[0]), str(args.peer[1])]
    if args.clamav:
        argv += ["--clamav", args.clamav]
    if args.stop_after:
        argv += ["--stop-after", str(args.stop_after)]
    if args.no_resume:
        argv.append("--no-resume")
    if args.recheck:
        argv.append("--recheck")
    if args.give_up_after:
        argv += ["--give-up-after", str(args.give_up_after)]
    if args.announce_interval != 900:
        argv += ["--announce-interval", str(args.announce_interval)]
    if args.read_timeout != 90.0:
        argv += ["--read-timeout", str(args.read_timeout)]
    if args.max_file_mb:
        argv += ["--max-file-mb", str(args.max_file_mb)]
    if args.workers:
        argv += ["--workers", str(args.workers)]
    if args.no_adaptive:
        argv.append("--no-adaptive")
    if args.peer_min_kbps != 32.0:
        argv += ["--peer-min-kbps", str(args.peer_min_kbps)]
    if args.no_peer_churn:
        argv.append("--no-peer-churn")
    argv += ["--yes", "--quiet"]
    download_dir = os.path.abspath(os.path.expanduser(args.dir or DEFAULT_DIR))
    status_path = os.path.join(jobs.state_dir(), "jobs", "download-status.json")
    job = jobs.spawn(argv, kind="download",
                     label=os.path.basename(args.source.rstrip("/"))[:60],
                     status_path=status_path,
                     extra={"download_dir": download_dir,
                            "source": source,
                            "scan_after": not args.no_scan})
    print(f"  started in the background: job {job['id']}")
    print(f"  log: {job['log']}")
    print(f"  stop with: torrentguard jobs stop {job['id']}")
    return 0


def _run_isolated_download(args: argparse.Namespace) -> int:
    """Re-exec this download inside bubblewrap (only the target folder is writable)."""
    from . import jobs
    from .sandbox import build_download_sandbox, bwrap_available
    if os.name != "nt" and not bwrap_available():
        print(f"{PROG}: --isolated needs bubblewrap (bwrap) installed",
              file=sys.stderr)
        return 1
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    state = jobs.state_dir()
    try:
        download_dir, notice = resolve_download_dir(args.dir or DEFAULT_DIR)
    except OSError as exc:
        print(f"{PROG}: {exc}", file=sys.stderr)
        return 1
    if notice:
        print(f"{PROG}: {notice}", file=sys.stderr)
    args.dir = download_dir
    source = os.path.abspath(args.source) if os.path.isfile(args.source) else args.source
    inner = runtime.command("download", source,
             "-d", download_dir, "--sandboxed")
    if args.all:
        inner.append("--all")
    if args.only_ext:
        inner += ["--only-ext", args.only_ext]
    if args.files:
        inner += ["--files", args.files]
    if args.no_scan:
        inner.append("--no-scan")
    if args.quarantine_caution:
        inner.append("--quarantine-caution")
    if args.max_download:
        inner += ["--max-download", str(args.max_download)]
    if args.tracker:
        for tracker_url in args.tracker:
            inner += ["--tracker", tracker_url]
    if args.peer:
        inner += ["--peer", str(args.peer[0]), str(args.peer[1])]
    if args.vpn:
        inner += ["--vpn", args.vpn]
    if args.require_vpn:
        inner.append("--require-vpn")
    if args.magnet_timeout:
        inner += ["--magnet-timeout", str(args.magnet_timeout)]
    if args.announce_port:
        inner += ["--announce-port", str(args.announce_port)]
    if args.clamav:
        inner += ["--clamav", args.clamav]
    if args.stop_after:
        inner += ["--stop-after", str(args.stop_after)]
    if args.no_resume:
        inner.append("--no-resume")
    if args.recheck:
        inner.append("--recheck")
    if args.give_up_after:
        inner += ["--give-up-after", str(args.give_up_after)]
    if args.announce_interval != 900:
        inner += ["--announce-interval", str(args.announce_interval)]
    if args.read_timeout != 90.0:
        inner += ["--read-timeout", str(args.read_timeout)]
    if args.max_file_mb:
        inner += ["--max-file-mb", str(args.max_file_mb)]
    if args.workers:
        inner += ["--workers", str(args.workers)]
    if args.no_adaptive:
        inner.append("--no-adaptive")
    if args.peer_min_kbps != 32.0:
        inner += ["--peer-min-kbps", str(args.peer_min_kbps)]
    if args.no_peer_churn:
        inner.append("--no-peer-churn")
    if args.yes:
        inner.append("--yes")
    if args.quiet:
        inner.append("--quiet")
    ro_files: list[str] = []
    if os.path.isfile(args.source):
        ro_files.append(os.path.abspath(args.source))
    if os.name == "nt":
        from . import win_sandbox
        if not win_sandbox.available():
            print(f"{PROG}: --isolated needs Windows AppContainer support",
                  file=sys.stderr)
            return 1
        try:
            print("  sandbox: Windows AppContainer; only the download folder, "
                  "state and app are visible", file=sys.stderr)
            return win_sandbox.run(
                inner, read_dirs=[download_dir], write_dirs=[state, download_dir],
                read_files=ro_files, cwd=root)
        except win_sandbox.SandboxError as exc:
            print(f"{PROG}: Windows sandbox failed: {exc}", file=sys.stderr)
            return 1
    # --clearenv would otherwise lose the job id and ClamAV settings, leaving
    # the parent job record at "running" until its PID disappears.
    extra_env = {"TORRENTGUARD_STATE_DIR": state}
    for key in ("TG_JOB_ID", "TG_NO_NOTIFY", "TORRENTGUARD_CLAMDB",
                "TORRENTGUARD_FRESHCLAM", "TORRENTGUARD_DISABLE_CLAMAV"):
        value = os.environ.get(key)
        if value:
            extra_env[key] = value
    argv = build_download_sandbox(download_dir, state, root, inner,
                                  ro_files=ro_files, extra_env=extra_env)
    print("  sandbox: only the download folder and app state are writable; "
          "the rest of your home is not visible", file=sys.stderr)
    os.execvp(argv[0], argv)
    return 1


def final_progress_fields(snap: dict, history: list[int]) -> dict:
    """Job fields written when the engine returns (no stale live numbers)."""
    history.append(0)
    del history[:-120]
    return {
        "percent": 100.0 if snap.get("complete") else round(snap.get("percent", 0), 1),
        "rate": 0, "peers": 0, "eta": None,
        "downloaded": snap.get("downloaded", 0), "uploaded": 0,
        "verified": snap.get("verified", 0),
        "size": snap.get("total", 0),
        "pieces": f"{snap.get('pieces_done', 0)}/{snap.get('pieces_total', 0)}",
        "peers_detail": [], "rate_history": history,
        "peers_kicked": snap.get("peers_kicked", 0),
        "churn_log": snap.get("churn_log", []),
    }


def _cmd_download(args: argparse.Namespace) -> int:
    hints: list[tuple[str, int]] = []
    if args.peer:
        try:
            hints.append((args.peer[0], int(args.peer[1])))
        except ValueError:
            print("  --peer PORT must be a number", file=sys.stderr)
            return 1
    magnet_peers: list[tuple[str, int]] = []
    meta = load_source(args.source, magnet_timeout=args.magnet_timeout,
                       peer_hints=hints, extra_trackers=args.tracker,
                       peers_out=magnet_peers)
    for extra in (args.tracker or []):
        if extra not in meta.trackers:
            meta.trackers.append(extra)
    selection = select_files(meta, safe=not args.all,
                             only_ext=args.only_ext, all_files=args.all,
                             files=args.files)
    print_preflight(meta, selection)
    if not any(selection):
        print("\n  nothing selected to download.")
        return 1
    if args.dry_run:
        return 0

    danger = any(f.risk == Risk.DANGER and s
                 for f, s in zip(meta.files, selection))
    if danger and not args.yes:
        if not sys.stdin.isatty():
            print("\n  refusing to download executables without --yes")
            return 1
        answer = input("\n  This selection includes executable/script files. "
                       "Download anyway? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("  cancelled (use --all only if you truly trust the source)")
            return 1

    try:
        download_dir, notice = resolve_download_dir(args.dir or DEFAULT_DIR)
    except OSError as exc:
        print(f"{PROG}: {exc}", file=sys.stderr)
        return 1
    if notice:
        print(f"{PROG}: {notice}", file=sys.stderr)
    args.dir = download_dir
    job_id = os.environ.get("TG_JOB_ID", "")
    if job_id:
        from . import jobs as jobs_mod
        jobs_mod.update(job_id, download_dir=download_dir,
                        data_path=os.path.join(download_dir, meta.name))

    vpn_guard = None
    bind = None
    if args.vpn or args.require_vpn:
        iface = args.vpn
        if not iface:
            # A mesh VPN (Tailscale, ZeroTier, ...) does NOT hide your IP from
            # peers, so it must never be auto-selected as the leak guard.
            candidates = netshield.vpn_candidates(include_mesh=False)
            if not candidates:
                mesh = [i.name for i in netshield.interfaces() if i.is_mesh]
                print("\n  --require-vpn: no anonymity VPN interface is up "
                      "(looked for tun/wg/ppp/nordlynx/proton/mullvad...).")
                if mesh:
                    print(f"  {', '.join(mesh)} is a mesh VPN for reaching your "
                          "own devices: it does not hide your IP from peers and "
                          "binding torrent traffic to it would break downloads.")
                print("  Bring up your VPN, or pass --vpn <iface> explicitly.")
                return 1
            iface = candidates[0].name
        try:
            bind = netshield.bind_address_for(iface)
        except netshield.InterfaceError as exc:
            print(f"\n  cannot bind to VPN interface: {exc}")
            return 1
        chosen = next((i for i in netshield.interfaces() if i.name == iface), None)
        if chosen is not None and chosen.is_mesh:
            print(f"\n  warning: {iface} is a mesh VPN; it may not hide your IP "
                  "from peers.")
        vpn_guard = netshield.make_vpn_guard(iface, require=True)
        ok, reason = vpn_guard()
        print(f"\n  VPN guard: {reason}")
        if not ok:
            return 1

    cfg = EngineConfig(
        download_dir=download_dir,
        peer_id=make_peer_id(),
        bind_address=bind,
        require_vpn=bool(vpn_guard),
        announce_interval=args.announce_interval,
        announce_port=args.announce_port,
        max_download_bps=int(args.max_download * 1024) if args.max_download else 0,
        resume=not args.no_resume,
        recheck=args.recheck,
        read_timeout=args.read_timeout,
        no_progress_timeout=args.give_up_after,
        no_peers_timeout=args.give_up_after,
        peer_min_kbps=max(0.0, args.peer_min_kbps),
        peer_churn=not args.no_peer_churn,
    )
    policy = guard.Policy(quarantine_caution=args.quarantine_caution,
                          clamav=args.clamav or None,
                          clamav_max_file_mb=args.max_file_mb,
                          scan_workers=args.workers,
                          scan_adaptive=not args.no_adaptive)
    if not args.no_scan:
        _refresh_clamav_if_stale(policy)
    scanner = None
    if not args.no_scan:
        from .livescan import LiveScanner
        scanner = LiveScanner(download_dir, policy).start()
    store = Storage(meta, download_dir, selection=selection)
    engine = Engine(meta, cfg, store=store, vpn_check=vpn_guard)
    for host, port in hints + magnet_peers:
        engine.add_peer_hint(host, port)
    printer = ProgressPrinter(quiet=args.quiet)
    history: list[int] = []
    if job_id:
        from . import jobs as jobs_mod

        last_write = {"at": 0.0}

        def _progress(snap: dict) -> None:
            printer(snap)
            now = time.monotonic()
            if now - last_write["at"] < 2.0 and snap["percent"] < 100:
                return
            last_write["at"] = now
            history.append(int(snap["rate"]))
            del history[:-120]
            jobs_mod.update(job_id, percent=round(snap["percent"], 1),
                            rate=round(snap["rate"], 0), peers=snap["peers"],
                            downloaded=snap["downloaded"],
                            verified=snap["verified"],
                            uploaded=snap["uploaded"],
                            pieces=f"{snap['pieces_done']}/{snap['pieces_total']}",
                            name=snap.get("name", ""),
                            rate_history=history,
                            peers_detail=snap.get("peers_detail", []),
                            peers_kicked=snap.get("peers_kicked", 0),
                            churn_log=snap.get("churn_log", []),
                            status="running")
        if scanner is not None:
            scanner.log = lambda message: jobs_mod.update(
                job_id, live_scan=message)
        engine.on_progress = _progress
    else:
        engine.on_progress = printer

    print(f"\n  saving to {download_dir}")
    print("  mode: download-only (no upload, no listening port)\n")
    stop_after = args.stop_after
    try:
        snap = asyncio.run(_run_with_limit(engine, printer, stop_after,
                                          scanner=scanner, meta=meta,
                                          root=download_dir))
    except KeyboardInterrupt:
        engine.request_stop()
        print("\n  interrupted")
        return 130
    printer.finish()
    if job_id:
        # Final snapshot: without this the job keeps the last pre-completion
        # rate/peers/percent forever, which the UI then shows as "stuck".
        jobs_mod.update(job_id, **final_progress_fields(snap, history))

    print()
    if snap["error"]:
        print(f"  stopped: {snap['error']}")
    print(f"  downloaded {human(snap['downloaded'])}  "
          f"verified {human(snap['verified'])}  "
          f"wasted {human(snap['wasted'])}  "
          f"bad pieces {snap['bad_pieces']}")
    print(f"  uploaded {snap['uploaded']} bytes (always 0)   "
          f"upload requests received {snap['requests_ignored']} (all ignored)")
    if not snap["complete"]:
        print("  download incomplete — pieces already verified are kept")
        return 2 if not snap["error"] else 1

    if args.no_scan:
        print("  scan skipped (--no-scan)")
        return 0
    verdicts: dict = {}
    if scanner is not None:
        verdicts = scanner.finish()
        if job_id:
            jobs_mod.update(job_id, live_scan="")
        if verdicts:
            print(f"  live scan: {len(verdicts)} file(s) already checked")
    print("\n  scanning downloaded files …")
    report = guard.scan_download(download_dir, meta, policy=policy,
                                 prescanned=verdicts)
    if scanner is not None and scanner.errors:
        report.errors.extend(scanner.errors)
    print()
    print(report.summary())
    return 2 if report.dangerous else 0


async def _run_with_limit(engine: Engine, printer: ProgressPrinter,
                          stop_after: int | None, *, scanner=None,
                          meta=None, root: str = "") -> dict:
    from .livescan import completed_files
    task = asyncio.create_task(engine.run())

    async def feed() -> None:
        if scanner is None or meta is None:
            return
        seen: set[str] = set()
        while not (engine.done.is_set() or engine.stopped.is_set()):
            for entry in completed_files(meta, engine.have, seen):
                scanner.add(entry)
            await asyncio.sleep(1.0)
        for entry in completed_files(meta, engine.have, seen):
            scanner.add(entry)

    feed_task = asyncio.create_task(feed()) if scanner is not None else None
    try:
        if stop_after:
            while not task.done():
                snap = engine.snapshot()
                if snap["verified"] >= stop_after:
                    engine.request_stop()
                    break
                await asyncio.sleep(0.3)
        return await task
    finally:
        if feed_task is not None:
            # Give the feeder a moment to see engine.done/stopped and hand
            # every completed file to the live scanner.  Cancelling it here
            # loses the last files on a fast download.
            if not feed_task.done():
                try:
                    await asyncio.wait_for(feed_task, timeout=5.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    feed_task.cancel()
            await asyncio.gather(feed_task, return_exceptions=True)


def cmd_scan(args: argparse.Namespace) -> int:
    target = os.path.abspath(os.path.expanduser(args.path))
    is_file = os.path.isfile(target)
    if not os.path.isdir(target) and not is_file:
        print(f"{PROG}: no such file or directory: {target}", file=sys.stderr)
        return 1
    policy = guard.Policy(quarantine_caution=args.quarantine_caution,
                          clamav=args.clamav or None,
                          clamav_max_file_mb=args.max_file_mb,
                          scan_workers=args.workers,
                          scan_adaptive=not args.no_adaptive)
    _refresh_clamav_if_stale(policy)
    job_id = os.environ.get("TG_JOB_ID", "")
    jobs_mod = None
    if job_id:
        from . import jobs as jobs_mod
    live = {"dangerous": 0, "caution": 0, "last": 0.0}

    def progress(done: int, total: int, verdict) -> None:
        if verdict.risk >= 2:
            live["dangerous"] += 1
        elif verdict.risk == 1:
            live["caution"] += 1
        if jobs_mod is None:
            return
        now = time.monotonic()
        if now - live["last"] < 0.8 and done != total:
            return
        live["last"] = now
        jobs_mod.update(
            job_id,
            percent=round(100.0 * done / max(1, total), 1),
            files_done=done, files_total=total,
            current=verdict.relpath[-120:],
            dangerous=live["dangerous"], caution=live["caution"],
            status="running",
        )

    scan_root = os.path.dirname(target) if is_file else target
    report = guard.scan_download(
        scan_root, None, policy=policy, progress=progress,
        incremental=args.incremental and not is_file,
        only_files=[target] if is_file else None)
    print(report.summary())
    if jobs_mod is not None:
        jobs_mod.update(
            job_id,
            percent=100.0,
            files_done=len(report.verdicts),
            files_total=len(report.verdicts),
            current="",
            dangerous=len(report.dangerous),
            caution=len(report.cautionary),
            type_warnings=report.type_warnings,
            advisories=report.advisories,
            content_scanned=report.content_scanned,
            not_scanned=report.not_scanned,
            chunked_files=report.chunked_files,
            max_file_mb=report.max_file_mb,
            workers=report.workers,
            clamav_used=report.clamav_used,
            clamav_verified=report.clamav_verified,
            scan_errors=len(report.errors),
            report=report.report_path,
        )
        if report.dangerous:
            from .notify import notify
            notify("TorrentGuard",
                   f"scan: {len(report.dangerous)} malware finding(s), "
                   f"{report.type_warnings} type warning(s)",
                   path=target, label="Open folder")
        elif report.errors or report.not_scanned:
            from .notify import notify
            detail = (f"{report.not_scanned} file(s) could not be content-"
                      f"scanned" if report.not_scanned else
                      "scan finished with a ClamAV problem")
            notify("TorrentGuard", detail + " — see the scan report",
                   path=target, label="Open folder")
    return 2 if report.dangerous else 0


def cmd_watch(args: argparse.Namespace) -> int:
    directory = os.path.abspath(os.path.expanduser(args.directory))
    if not os.path.isdir(directory):
        print(f"{PROG}: not a directory: {directory}", file=sys.stderr)
        return 1
    download_dir = os.path.abspath(os.path.expanduser(
        args.download_dir or DEFAULT_DIR))
    os.makedirs(download_dir, exist_ok=True)
    print(f"  watching {directory} for .torrent/.magnet files")
    print(f"  downloads go to {download_dir}")
    try:
        total = watch_mod.watch(directory, download_dir,
                                interval=args.interval, once=args.once,
                                log=print)
    except KeyboardInterrupt:
        print("\n  watcher stopped")
        return 130
    if args.once:
        print(f"  queued {total} file(s)")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    torrent = os.path.abspath(os.path.expanduser(args.torrent))
    if not os.path.isfile(torrent):
        print(f"{PROG}: no such torrent file: {torrent}", file=sys.stderr)
        return 1
    meta = metainfo.read_torrent_file(torrent)
    root = os.path.abspath(os.path.expanduser(args.dir or DEFAULT_DIR))
    if not os.path.isdir(root):
        print(f"{PROG}: no such folder: {root}", file=sys.stderr)
        return 1
    job_id = os.environ.get("TG_JOB_ID", "")
    jobs_mod = None
    if job_id:
        from . import jobs as jobs_mod
    store = storage.Storage(meta, root, read_only=True)
    wanted = store.wanted_pieces()
    skipped = {index for index in wanted
               if not store.piece_fully_selected(index)}
    verifiable = [index for index in wanted if index not in skipped]
    total = len(verifiable)
    state = {"last": 0.0}

    def progress(done: int, count: int) -> None:
        if jobs_mod is None:
            return
        now = time.monotonic()
        if now - state["last"] < 0.8 and done < count:
            return
        state["last"] = now
        jobs_mod.update(job_id, status="running",
                        percent=round(100.0 * done / max(1, count), 1),
                        pieces_done=done, pieces_total=count)

    try:
        verified = store.recheck(candidates=verifiable, progress=progress)
    finally:
        store.close()
    missing = set(verifiable) - verified
    files = []
    for entry in meta.files:
        if not entry.selected or entry.length == 0:
            continue
        first = entry.offset // meta.piece_length
        last = (entry.offset + entry.length - 1) // meta.piece_length
        cover = [i for i in range(first, last + 1) if i in wanted]
        bad = [i for i in cover if i not in verified and i not in skipped]
        files.append({"path": entry.relpath, "pieces": len(cover),
                      "missing": len(bad),
                      "skipped": len([i for i in cover if i in skipped])})
    ok_files = sum(1 for f in files if f["missing"] == 0)
    report_dir = os.path.join(root, guard.REPORT_DIRNAME)
    os.makedirs(report_dir, mode=0o700, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    report_path = os.path.join(report_dir, f"verify-{stamp}.json")
    try:
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump({"torrent": meta.name, "root": root,
                       "pieces_total": len(wanted), "pieces_ok": len(verified),
                       "pieces_missing": sorted(missing),
                       "pieces_skipped": sorted(skipped),
                       "files": files}, fh, indent=2)
        os.chmod(report_path, 0o600)
    except OSError:
        report_path = ""
    print(f"  verified {ok_files}/{len(files)} file(s), "
          f"{len(verified)}/{total} piece(s)")
    if skipped:
        print(f"  skipped {len(skipped)} piece(s) that overlap unselected "
              "files (they were never written, so they cannot be re-hashed)")
    for item in files:
        if item["missing"]:
            print(f"  MISSING {item['path']} ({item['missing']} piece(s))")
    if report_path:
        print(f"  report: {report_path}")
    if jobs_mod is not None:
        jobs_mod.update(
            job_id, percent=100.0,
            total_files=len(files), verified_files=ok_files,
            missing_pieces=len(missing), skipped_pieces=len(skipped),
            report=report_path, pieces=f"{len(verified)}/{total}",
        )
        if missing:
            from .notify import notify
            notify("TorrentGuard",
                   f"verify: {len(missing)} piece(s) missing from "
                   f"{meta.name[:40]}", path=root, label="Open folder")
    return 0 if not missing else 1


def cmd_quarantine(args: argparse.Namespace) -> int:
    root = os.path.abspath(os.path.expanduser(args.path))
    if not os.path.isdir(root):
        print(f"{PROG}: not a directory: {root}", file=sys.stderr)
        return 1
    entries = guard.list_quarantine(root, recursive=args.recursive)

    def resolve(token: str):
        if token.isdigit():
            index = int(token)
            if 1 <= index <= len(entries):
                return entries[index - 1]
            return None
        for entry in entries:
            if token in (entry.name, entry.relpath):
                return entry
        return None

    if args.restore_clean:
        restored, failures = guard.restore_clean_quarantine(
            root, recursive=args.recursive)
        print(f"  restored {restored} ClamAV-clean file(s)")
        for failure in failures:
            print(f"  kept: {failure}", file=sys.stderr)
        return 0 if not failures else 1

    if args.restore or args.delete:
        entry = resolve(args.restore or args.delete)
        if entry is None:
            print(f"{PROG}: no such quarantine entry", file=sys.stderr)
            return 1
        if args.restore:
            ok, message = guard.restore_quarantine(entry.root, entry.name)
            print(f"  {'restored' if ok else 'failed'}: {message}")
        else:
            ok, message = guard.delete_quarantine(entry.root, entry.name)
            print(f"  {'deleted' if ok else 'failed'}: {message}")
        return 0 if ok else 1

    if args.restore_all or args.delete_all:
        action = "restore" if args.restore_all else "delete"
        failed = 0
        for entry in entries:
            fn = guard.restore_quarantine if args.restore_all else guard.delete_quarantine
            ok, message = fn(entry.root, entry.name)
            if not ok:
                failed += 1
                print(f"  failed {action} {entry.relpath}: {message}",
                      file=sys.stderr)
        print(f"  {action}d {len(entries) - failed} of {len(entries)}")
        return 0 if not failed else 1

    if args.json:
        import dataclasses
        print(json.dumps([dataclasses.asdict(e) for e in entries], indent=2))
        return 0
    if not entries:
        print("  quarantine is empty")
        return 0
    print(f"  {'#':>2} {'risk':8} {'size':>9}  file")
    for number, entry in enumerate(entries, start=1):
        label = "clean" if entry.clamav == "clean" else entry.risk_label
        print(f"  {number:>2} {label:8} {entry.size:>9}  "
              f"{entry.relpath}")
        if entry.reasons:
            print(f"     {entry.reasons[0]}")
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    report = netshield.audit(require_vpn=args.require_vpn, vpn_iface=args.vpn)
    print("  interfaces:")
    for i in report["interfaces"]:
        flag = " (default)" if i["default"] else ""
        print(f"    {i['name']:16} {i['kind']:9} up={i['up']!s:5} "
              f"{','.join(i['ipv4']) or '-':16}{flag}")
    print(f"\n  listening sockets (this process): {len(report['listening_sockets'])}")
    print(f"  no inbound port open: {report['no_listener']}")
    print(f"  VPN interfaces up: {report['vpn_ifaces'] or 'none'}")
    if report["mesh_ifaces"]:
        print(f"  mesh VPNs (do NOT hide your IP): {report['mesh_ifaces']}")
    print(f"  VPN guard: {report['vpn_reason']}")
    for note in report["notes"]:
        print(f"  note: {note}")
    return 0


def cmd_seed(args: argparse.Namespace) -> int:
    """Share a finished torrent (upload only, no listening port)."""
    from . import seeder as seeder_mod
    torrent = os.path.abspath(os.path.expanduser(args.torrent))
    share = os.path.abspath(os.path.expanduser(args.share))
    if not os.path.isfile(torrent):
        print(f"{PROG}: no such torrent file: {torrent}", file=sys.stderr)
        return 1
    if not os.path.isdir(share):
        print(f"{PROG}: share folder does not exist: {share}", file=sys.stderr)
        return 1

    if args.detach and not os.environ.get("TG_JOB_ID"):
        from . import jobs as jobs_mod
        run_as = args.run_as
        if run_as is None and not args.no_run_as:
            info = upload_user.detect()
            run_as = info["user"] if info["available"] else ""
        status = (os.path.abspath(args.status_file) if args.status_file
                  else upload_user.status_path("seed"))
        argv = runtime.command("seed", torrent,
                "--share", share, "--slots", str(args.slots),
                "--limit", str(args.limit), "--duration", str(args.duration),
                "--announce-port", str(args.announce_port),
                "--status-file", status)
        if run_as:
            argv += ["--run-as", run_as]
        if args.no_run_as:
            argv.append("--no-run-as")
        if args.listen:
            argv += ["--listen", str(args.listen)]
        if args.share_bytes:
            argv += ["--share-bytes", str(args.share_bytes)]
        if args.share_ratio:
            argv += ["--share-ratio", str(args.share_ratio)]
        if args.only_on_ac:
            argv.append("--only-on-ac")
        if args.night:
            argv += ["--night", args.night]
        if args.notify:
            argv.append("--notify")
        if args.isolated:
            argv.append("--isolated")
        if args.peer:
            argv += ["--peer", str(args.peer[0]), str(args.peer[1])]
        if args.allow_partial:
            argv.append("--allow-partial")
        if args.quiet:
            argv.append("--quiet")
        job = jobs_mod.spawn(
            argv, kind="seed",
            label=os.path.basename(share.rstrip("/"))[:60],
            status_path=os.path.abspath(status),
            extra={"download_dir": share, "source": torrent})
        print(f"  sharing in the background: job {job['id']}")
        print(f"  log: {job['log']}")
        print(f"  stop with: torrentguard jobs stop {job['id']}")
        return 0

    inner_tail = [
        torrent, "--share", share,
        "--slots", str(args.slots),
        "--limit", str(args.limit),
        "--duration", str(args.duration),
        "--announce-port", str(args.announce_port),
    ]
    if args.listen:
        inner_tail += ["--listen", str(args.listen)]
    if args.share_bytes:
        inner_tail += ["--share-bytes", str(args.share_bytes)]
    if args.share_ratio:
        inner_tail += ["--share-ratio", str(args.share_ratio)]
    if args.only_on_ac:
        inner_tail.append("--only-on-ac")
    if args.night:
        inner_tail += ["--night", args.night]
    if args.notify:
        inner_tail.append("--notify")
    if args.peer:
        inner_tail += ["--peer", str(args.peer[0]), str(args.peer[1])]
    if args.allow_partial:
        inner_tail.append("--allow-partial")
    if args.status_file:
        inner_tail += ["--status-file", os.path.abspath(args.status_file)]
    if args.quiet:
        inner_tail.append("--quiet")

    run_as = args.run_as
    if run_as is None and not args.no_run_as:
        info = upload_user.detect()
        run_as = info["user"] if info["available"] else ""
    if run_as and not os.environ.get("TG_UPLOAD_ACTIVE"):
        return _run_as_upload_user(run_as, torrent, share, args)

    isolated = args.isolated and not os.environ.get("TG_SANDBOXED")
    if isolated and os.name == "nt":
        from . import jobs as jobs_mod
        from . import win_sandbox
        if not win_sandbox.available():
            print(f"{PROG}: --isolated needs Windows AppContainer support",
                  file=sys.stderr)
            return 1
        state_dir = jobs_mod.state_dir()
        tail = list(inner_tail)
        status_path = ""
        if args.status_file:
            status_path = os.path.abspath(args.status_file)
            if not status_path.startswith(state_dir + os.sep):
                status_path = os.path.join(state_dir, "seed-status.json")
                tail += ["--status-file", status_path]
        if not status_path:
            status_path = os.path.join(state_dir, "seed-status.json")
            tail += ["--status-file", status_path]
        inner = runtime.command("seed", *tail, "--sandboxed")
        if os.environ.get("TG_DEBUG"):
            print("seed paths", {"cwd": os.getcwd(), "file": __file__,
                                 "share": share, "torrent": torrent,
                                 "state": state_dir,
                                 "executable": sys.executable},
                  file=sys.stderr)
        print("  sandbox: Windows AppContainer; only the share is readable",
              file=sys.stderr)
        try:
            return win_sandbox.run(
                inner, read_dirs=[share], write_dirs=[state_dir],
                read_files=[torrent], cwd=os.path.dirname(
                    os.path.dirname(os.path.abspath(__file__))))
        except win_sandbox.SandboxError as exc:
            print(f"{PROG}: Windows sandbox failed: {exc}", file=sys.stderr)
            return 1
    if isolated:
        from .sandbox import build_bwrap_argv, bwrap_available
        if not bwrap_available():
            print(f"{PROG}: --isolated needs bubblewrap (bwrap) installed",
                  file=sys.stderr)
            return 1
        from .sandbox import SANDBOX_SHARE
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        state_dir = os.path.join(os.path.expanduser("~"), ".local", "state",
                                 "torrentguard")
        os.makedirs(state_dir, exist_ok=True)
        # inside the sandbox the share lives at a fixed path; status goes to
        # the one writable directory we expose
        inner_tail_sandboxed = list(inner_tail)
        share_index = inner_tail_sandboxed.index("--share") + 1
        inner_tail_sandboxed[share_index] = SANDBOX_SHARE
        status_path = ""
        if args.status_file:
            status_path = os.path.abspath(args.status_file)
            if not status_path.startswith(state_dir + os.sep):
                print("  note: the sandbox can only write to the app state "
                      "folder; status goes to " + state_dir, file=sys.stderr)
                status_path = os.path.join(state_dir, "seed-status.json")
        else:
            status_path = os.path.join(state_dir, "seed-status.json")
        inner_tail_sandboxed += ["--status-file", status_path]
        inner = runtime.command("seed",
                 *inner_tail_sandboxed, "--sandboxed")
        argv = build_bwrap_argv(share, root, inner, rw_dir=state_dir,
                                ro_files=[torrent])
        print("  sandbox: only the share folder is visible (read-only); "
              "network shared", file=sys.stderr)
        os.execvp(argv[0], argv)
        return 1
    return seeder_mod.main(inner_tail)


def cmd_jobs(args: argparse.Namespace) -> int:
    from . import jobs
    if args.action in ("stop", "pause", "resume", "restart"):
        if not args.job_id:
            print(f"usage: torrentguard jobs {args.action} <id>",
                  file=sys.stderr)
            return 1
        if args.action == "stop":
            ok = jobs.stop(args.job_id)
            print(f"  {'stopped' if ok else 'no such job'}: {args.job_id}")
        elif args.action == "pause":
            ok = jobs.pause(args.job_id)
            print(f"  {'paused' if ok else 'cannot pause'}: {args.job_id}")
        else:
            job = (jobs.resume if args.action == "resume"
                   else jobs.restart)(args.job_id)
            ok = job is not None
            past = "resumed" if args.action == "resume" else "restarted"
            print(f"  {past}: {args.job_id}" if ok
                  else f"  cannot {args.action}: {args.job_id}")
        return 0 if ok else 1
    entries = jobs.list_jobs(active_only=not getattr(args, "all", False))
    if not entries:
        print("  no background jobs" if not getattr(args, "all", False)
              else "  no jobs recorded")
        return 0
    print(f"  {'id':10} {'kind':8} {'status':8} {'peers':5} {'up':>9}  label")
    for job in entries:
        uploaded = job.get("uploaded", 0) or 0
        print(f"  {job['id']:10} {job.get('kind', '?'):8} "
              f"{job.get('status', '?'):8} {str(job.get('peers', '-')):5} "
              f"{uploaded:>9}  {job.get('label', '')[:40]}")
        if job.get("percent") is not None:
            rate = (job.get("rate") or 0) / 1024
            downloaded = (job.get("downloaded") or 0) / 1048576
            print(f"             {job['percent']}%  {rate:.0f} KiB/s"
                  f"  {downloaded:.1f} MiB")
    return 0


def _run_as_upload_user(user: str, torrent: str, share: str,
                        args: argparse.Namespace) -> int:
    """Launch the seeder as a separate Unix user inside bubblewrap."""
    from .sandbox import SANDBOX_SHARE, build_bwrap_argv
    info = upload_user.detect(user)
    if not info["available"]:
        print(f"{PROG}: cannot use upload user {user}: {info['reason']}",
              file=sys.stderr)
        return 1
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    state = upload_user.state_dir()
    ok, error = upload_user.prepare_acl([torrent, share, repo], user)
    if not ok:
        print(f"{PROG}: cannot grant the upload user read access: {error}",
              file=sys.stderr)
        return 1
    status_path = os.path.abspath(args.status_file) if args.status_file else \
        os.path.join(state, f"seed-{int(time.time())}.json")
    if not status_path.startswith(state + os.sep):
        status_path = os.path.join(state, f"seed-{int(time.time())}.json")
    tail = [torrent, "--share", SANDBOX_SHARE,
            "--slots", str(args.slots), "--limit", str(args.limit),
            "--duration", str(args.duration),
            "--announce-port", str(args.announce_port),
            "--status-file", status_path, "--sandboxed",
            "--share-bytes", str(args.share_bytes),
            "--share-ratio", str(args.share_ratio)]
    if args.peer:
        tail += ["--peer", str(args.peer[0]), str(args.peer[1])]
    if args.allow_partial:
        tail.append("--allow-partial")
    if args.listen:
        tail += ["--listen", str(args.listen)]
    if args.only_on_ac:
        tail.append("--only-on-ac")
    if args.night:
        tail += ["--night", args.night]
    if args.notify:
        tail.append("--notify")
    if args.quiet:
        tail.append("--quiet")
    inner = ["/usr/bin/python3", "-m", "torrentguard", "seed", *tail]
    sandbox = build_bwrap_argv(share, repo, inner, rw_dir=state,
                               ro_files=[torrent],
                               extra_env={"TG_UPLOAD_ACTIVE": "1"})
    argv = upload_user.run_as_prefix(user) + sandbox
    print(f"  upload user: {user} (uid {info['uid']}) — separate UID + "
          f"read-only sandbox, status {status_path}", file=sys.stderr)
    os.environ["TG_UPLOAD_ACTIVE"] = "1"
    os.execvp(argv[0], argv)
    return 1


def cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[tuple[str, bool, str]] = []
    checks.append(("python", True, sys.version.split()[0]))
    checks.append(("tkinter (GUI)", _has_tk(), ""))
    clam = guard.find_clamscan()
    if clam:
        verified, detail = guard.clamav_self_test(clam)
        checks.append(("ClamAV engine", bool(clam), clam))
        checks.append(("ClamAV self-test", verified,
                       detail or "EICAR test file was not detected"))
    else:
        checks.append(("ClamAV engine", False, "not found — type rules only "
                       "(see tools/install_clamav.sh)"))
    try:
        ifaces = netshield.interfaces()
        default = next((i.name for i in ifaces if i.default), "-")
        vpns = [i.name for i in ifaces if i.is_vpn and i.up]
        checks.append(("network", True, f"default={default} vpn={vpns or 'none'}"))
    except netshield.InterfaceError as exc:
        checks.append(("network", False, str(exc)))
    free = shutil.disk_usage(DEFAULT_DIR if os.path.isdir(DEFAULT_DIR)
                             else os.path.expanduser("~")).free
    checks.append(("disk space", free > 2 << 30, human(free)))
    from .sandbox import bwrap_available
    if os.name == "nt":
        from . import win_sandbox
        if win_sandbox.available():
            checks.append(("sandbox (sharing)", True,
                           "Windows AppContainer filesystem sandbox"))
        else:
            checks.append(("sandbox (sharing)", False,
                           "Windows: AppContainer unavailable; seeder runs as you"))
    else:
        checks.append(("sandbox (sharing)", bwrap_available(),
                       "bubblewrap" if bwrap_available() else "bwrap missing — "
                       "sharing will run without isolation"))
    upload_info = upload_user.detect()
    if os.name == "nt":
        from . import win_sandbox
        if win_sandbox.available():
            checks.append(("upload user", True,
                           "AppContainer sandbox (current user, restricted "
                           "to granted folders)"))
        else:
            checks.append(("upload user", False,
                           "Windows: seeder runs as the current user"))
    else:
        checks.append(("upload user", upload_info["available"],
                       (f"{upload_info['user']} (uid {upload_info['uid']})"
                        if upload_info["available"]
                        else "optional: run tools/install_upload_user.sh with sudo")))
    checks.append(("no listener", not netshield.our_listening_sockets(), ""))
    checks.append(("upload", True, "off by default; opt in per torrent "
                   "(Share in the main window, or `torrentguard seed`)"))
    width = max(len(c[0]) for c in checks)
    for name, ok, detail in checks:
        print(f"  {'OK ' if ok else '!! '} {name:<{width}}  {detail}")
    return 0


def _has_tk() -> bool:
    try:
        import tkinter  # noqa: F401
        return True
    except Exception:
        return False


def cmd_create(args: argparse.Namespace) -> int:
    src = os.path.abspath(os.path.expanduser(args.path))
    if not os.path.exists(src):
        print(f"{PROG}: no such path: {src}", file=sys.stderr)
        return 1
    try:
        if os.path.isdir(src):
            data = mktorrent.build_from_directory(src, announce=args.announce)
            name = os.path.basename(src.rstrip(os.sep))
        else:
            data = mktorrent.build_from_file(src, announce=args.announce)
            name = os.path.basename(src)
    except (OSError, ValueError) as exc:
        print(f"{PROG}: cannot build torrent: {exc}", file=sys.stderr)
        return 1
    out = args.out or (name + ".torrent")
    try:
        with open(out, "wb") as fh:
            fh.write(data)
        os.chmod(out, 0o600)
    except OSError as exc:
        print(f"{PROG}: cannot write {out}: {exc}", file=sys.stderr)
        return 1
    print(f"  wrote {out} ({len(data)} bytes)")
    return 0


# --------------------------------------------------------------------------
# argument parsing
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="TorrentGuard — download-only torrent client with a "
                    "malware firewall, no listening port and no upload.")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_info = sub.add_parser("info", help="inspect a .torrent before downloading")
    p_info.add_argument("source")
    p_info.add_argument("--all", action="store_true",
                        help="show as if executables were selected")
    p_info.add_argument("--magnet-timeout", type=float, default=30.0,
                        help="seconds to wait for magnet metadata (default 30)")
    p_info.add_argument("--files", default=None,
                        help="only show/select these 1-based file numbers")
    p_info.add_argument("--tracker", action="append", default=None,
                        metavar="URL", help="extra tracker to try while "
                        "resolving a magnet (repeatable)")
    p_info.set_defaults(func=cmd_info)

    p_dl = sub.add_parser("download", help="download a .torrent")
    p_dl.add_argument("source")
    p_dl.add_argument("-d", "--dir", default=None, help=f"download directory "
                      f"(default {DEFAULT_DIR})")
    p_dl.add_argument("--all", action="store_true",
                      help="download executable/script files too (off by default)")
    p_dl.add_argument("--only-ext", default=None,
                      help="only download these extensions, e.g. mp4,mkv,flac")
    p_dl.add_argument("--files", default=None,
                      help="comma-separated 1-based file numbers to download "
                           "exactly (see `info`); overrides safe mode")
    p_dl.add_argument("--no-scan", action="store_true", help="skip the scan step")
    p_dl.add_argument("--quarantine-caution", action="store_true",
                      help="also quarantine documents/archives")
    p_dl.add_argument("--clamav", default=None, help="path to clamscan")
    p_dl.add_argument("--vpn", default=None, help="bind traffic to this interface")
    p_dl.add_argument("--require-vpn", action="store_true",
                      help="refuse to run unless a VPN interface is up")
    p_dl.add_argument("--tracker", action="append", default=None,
                      metavar="URL", help="add an extra tracker (repeatable); "
                      "useful when the torrent's own tracker is dead")
    p_dl.add_argument("--peer", nargs=2, metavar=("IP", "PORT"),
                      type=str, default=None, help="add a peer manually")
    p_dl.add_argument("--yes", action="store_true", help="do not ask questions")
    p_dl.add_argument("--dry-run", action="store_true",
                      help="show the plan and exit")
    p_dl.add_argument("--magnet-timeout", type=float, default=30.0,
                      help="seconds to wait for magnet metadata (default 30)")
    p_dl.add_argument("--stop-after", type=int, default=None,
                      metavar="BYTES", help="stop once this much is verified")
    p_dl.add_argument("--isolated", action="store_true",
                      help="sandbox the download with bubblewrap (only the "
                           "target folder is writable)")
    p_dl.add_argument("--sandboxed", action="store_true", help=argparse.SUPPRESS)
    p_dl.add_argument("--detach", action="store_true",
                      help="run in the background and return immediately")
    p_dl.add_argument("--quiet", action="store_true")
    p_dl.add_argument("--no-resume", action="store_true",
                      help="ignore pieces verified in an earlier run")
    p_dl.add_argument("--give-up-after", type=float, default=0.0, metavar="SECONDS",
                      help="stop after this long without progress (default 0: "
                           "wait forever, until you stop it)")
    p_dl.add_argument("--recheck", action="store_true",
                      help="re-hash files already on disk instead of trusting "
                           "the saved progress")
    p_dl.add_argument("--announce-interval", type=int, default=900)
    p_dl.add_argument("--max-file-mb", type=int, default=0,
                      help="content-scan cap for the post-download scan "
                           "(0 = every file, the default)")
    p_dl.add_argument("--workers", type=int, default=0,
                      help="parallel ClamAV processes for the post-download "
                           "scan (0 = quarter of cores)")
    p_dl.add_argument("--no-adaptive", action="store_true",
                      help="do not reduce scan workers when the CPU is busy")
    p_dl.add_argument("--max-download", type=float, default=0, metavar="KBPS",
                      help="download speed limit in KiB/s (0 = unlimited)")
    p_dl.add_argument("--announce-port", type=int, default=6881,
                      help="port to advertise to trackers (nothing listens on "
                           "it; some trackers dislike 0)")
    p_dl.add_argument("--read-timeout", type=float, default=90.0)
    p_dl.add_argument("--peer-min-kbps", type=float, default=32.0,
                      help="evict a non-sole peer below this KiB/s after the "
                           "grace period when the swarm is full (default 32)")
    p_dl.add_argument("--no-peer-churn", action="store_true",
                      help="never evict slow/idle peers")
    p_dl.set_defaults(func=cmd_download)

    p_scan = sub.add_parser("scan", help="scan a file or directory for dangerous files")
    p_scan.add_argument("path")
    p_scan.add_argument("--quarantine-caution", action="store_true")
    p_scan.add_argument("--clamav", default=None)
    p_scan.add_argument("--incremental", action="store_true",
                        help="reuse unchanged files from the last scan")
    p_scan.add_argument("--max-file-mb", type=int, default=0,
                        help="skip content-scanning files above this MB "
                             "(0 = scan every file, the default)")
    p_scan.add_argument("--workers", type=int, default=0,
                        help="parallel ClamAV processes (0 = quarter of cores)")
    p_scan.add_argument("--no-adaptive", action="store_true",
                        help="do not reduce scan workers when the CPU is busy")
    p_scan.set_defaults(func=cmd_scan, job_ok_codes={0, 2})
    p_w = sub.add_parser("watch", help="watch a folder for new torrents")
    p_w.add_argument("directory")
    p_w.add_argument("-d", "--download-dir", default=None)
    p_w.add_argument("--interval", type=float, default=5.0)
    p_w.add_argument("--once", action="store_true")
    p_w.set_defaults(func=cmd_watch)
    p_v = sub.add_parser("verify",
                         help="re-hash downloaded files against the torrent")
    p_v.add_argument("torrent")
    p_v.add_argument("-d", "--dir", default=None)
    p_v.set_defaults(func=cmd_verify, job_ok_codes={0, 1})
    p_q = sub.add_parser("quarantine",
                         help="list, restore or delete quarantined files")
    p_q.add_argument("path")
    p_q.add_argument("--recursive", action="store_true",
                     help="also find quarantine folders in subfolders")
    p_q.add_argument("--restore", default="", metavar="NAME|#")
    p_q.add_argument("--delete", default="", metavar="NAME|#")
    p_q.add_argument("--restore-clean", action="store_true",
                     help="restore files ClamAV explicitly reported clean")
    p_q.add_argument("--restore-all", action="store_true")
    p_q.add_argument("--delete-all", action="store_true")
    p_q.add_argument("--json", action="store_true")
    p_q.set_defaults(func=cmd_quarantine)

    p_audit = sub.add_parser("audit", help="show network/attack-surface report")
    p_audit.add_argument("--require-vpn", action="store_true")
    p_audit.add_argument("--vpn", default=None)
    p_audit.set_defaults(func=cmd_audit)

    p_seed = sub.add_parser("seed", help="share (upload) a finished torrent "
                            "without opening a port")
    p_seed.add_argument("torrent", help="path to the .torrent file")
    p_seed.add_argument("--share", required=True,
                        help="folder containing the completed files")
    p_seed.add_argument("--limit", type=float, default=0,
                        help="upload limit in KiB/s (0 = unlimited)")
    p_seed.add_argument("--slots", type=int, default=8,
                        help="simultaneous peers served (default 8)")
    p_seed.add_argument("--duration", type=float, default=0,
                        help="stop after N seconds (0 = until stopped)")
    p_seed.add_argument("--announce-port", type=int, default=6881)
    p_seed.add_argument("--peer", nargs=2, metavar=("IP", "PORT"), default=None)
    p_seed.add_argument("--allow-partial", action="store_true")
    p_seed.add_argument("--listen", type=int, default=0, metavar="PORT",
                        help="accept inbound peers on PORT (0 = dial out only)")
    p_seed.add_argument("--share-bytes", type=int, default=0,
                        help="stop after uploading this many bytes")
    p_seed.add_argument("--share-ratio", type=float, default=0.0,
                        help="stop after uploading N times the torrent size")
    p_seed.add_argument("--only-on-ac", action="store_true")
    p_seed.add_argument("--night", default="", metavar="H-H")
    p_seed.add_argument("--notify", action="store_true")
    p_seed.add_argument("--run-as", default=None, metavar="USER",
                        help="run the uploader as this Unix user (default: "
                             "auto-detect tgupload)")
    p_seed.add_argument("--no-run-as", action="store_true",
                        help="never switch user; use the plain sandbox")
    p_seed.add_argument("--status-file", default="")
    p_seed.add_argument("--isolated", action="store_true",
                        help="run inside bubblewrap: only the share folder "
                             "is visible, read-only")
    p_seed.add_argument("--sandboxed", action="store_true", help=argparse.SUPPRESS)
    p_seed.add_argument("--detach", action="store_true",
                        help="run in the background and return immediately")
    p_seed.add_argument("--quiet", action="store_true")
    p_seed.set_defaults(func=cmd_seed)

    p_jobs = sub.add_parser("jobs", help="list or stop background jobs")
    p_jobs.add_argument("action", nargs="?", default="list",
                        choices=["list", "stop", "pause", "resume", "restart"])
    p_jobs.add_argument("job_id", nargs="?", default="")
    p_jobs.add_argument("--all", action="store_true",
                        help="include finished jobs")
    p_jobs.set_defaults(func=cmd_jobs)

    p_doc = sub.add_parser("doctor", help="check this machine can run safely")
    p_doc.set_defaults(func=cmd_doctor)

    p_cr = sub.add_parser("create", help="create a .torrent from a file/folder")
    p_cr.add_argument("path")
    p_cr.add_argument("--announce", default=None)
    p_cr.add_argument("-o", "--out", default=None)
    p_cr.set_defaults(func=cmd_create)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    job_id = os.environ.get("TG_JOB_ID", "")
    try:
        code = int(args.func(args) or 0)
        if job_id:
            from . import jobs as _jobs
            accepted = getattr(args, "job_ok_codes", (0,))
            fields = {"status": "done" if code in accepted else "error"}
            if code not in accepted and not (_jobs.load(job_id) or {}).get("error"):
                fields["error"] = f"exited with code {code}"
            _jobs.update(job_id, **fields)
            if code not in accepted and args.func.__name__ != "cmd_download":
                from .notify import notify
                job = _jobs.load(job_id) or {}
                label = job.get("label") or "job"
                folder = job.get("download_dir") or ""
                notify("TorrentGuard", f"{label}: stopped (exit {code})",
                       path=folder, label="Open folder")
        return code
    except (TorrentError, EngineError, OSError) as exc:
        if os.environ.get("TG_DEBUG"):
            import traceback
            traceback.print_exc()
        print(f"\n{PROG}: {exc}", file=sys.stderr)
        if job_id:
            from . import jobs as _jobs
            _jobs.update(job_id, status="error", error=str(exc)[:300])
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
