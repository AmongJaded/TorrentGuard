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
import os
import shutil
import sys
import time
from typing import Iterable

from . import guard, magnet, metainfo, mktorrent, netshield, signatures
from .engine import Engine, EngineConfig, EngineError, make_peer_id
from .metainfo import MetaInfo, TorrentError
from .signatures import Risk
from .storage import Storage

DEFAULT_DIR = os.path.join(os.path.expanduser("~"), "Downloads", "TorrentGuard")
PROG = "torrentguard"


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
                 all_files: bool) -> list[bool]:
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
                             all_files=args.all)
    print_preflight(meta, selection)
    if meta.trackers:
        print("\n  trackers:")
        for url in meta.trackers:
            print(f"    {url}")
    return 0


def cmd_download(args: argparse.Namespace) -> int:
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
                             only_ext=args.only_ext, all_files=args.all)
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

    download_dir = os.path.abspath(os.path.expanduser(args.dir or DEFAULT_DIR))
    os.makedirs(download_dir, exist_ok=True)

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
        resume=not args.no_resume,
        recheck=args.recheck,
        read_timeout=args.read_timeout,
    )
    store = Storage(meta, download_dir, selection=selection)
    engine = Engine(meta, cfg, store=store, vpn_check=vpn_guard)
    for host, port in hints + magnet_peers:
        engine.add_peer_hint(host, port)
    printer = ProgressPrinter(quiet=args.quiet)
    engine.on_progress = printer

    print(f"\n  saving to {download_dir}")
    print("  mode: download-only (no upload, no listening port)\n")
    stop_after = args.stop_after
    try:
        snap = asyncio.run(_run_with_limit(engine, printer, stop_after))
    except KeyboardInterrupt:
        engine.request_stop()
        print("\n  interrupted")
        return 130
    printer.finish()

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
    print("\n  scanning downloaded files …")
    policy = guard.Policy(quarantine_caution=args.quarantine_caution,
                          clamav=args.clamav or None)
    report = guard.scan_download(download_dir, meta, policy=policy)
    print()
    print(report.summary())
    return 2 if report.dangerous else 0


async def _run_with_limit(engine: Engine, printer: ProgressPrinter,
                          stop_after: int | None) -> dict:
    task = asyncio.create_task(engine.run())
    if stop_after:
        while not task.done():
            snap = engine.snapshot()
            if snap["verified"] >= stop_after:
                engine.request_stop()
                break
            await asyncio.sleep(0.3)
    return await task


def cmd_scan(args: argparse.Namespace) -> int:
    target = os.path.abspath(os.path.expanduser(args.path))
    if not os.path.isdir(target):
        print(f"{PROG}: not a directory: {target}", file=sys.stderr)
        return 1
    policy = guard.Policy(quarantine_caution=args.quarantine_caution,
                          clamav=args.clamav or None)
    report = guard.scan_download(target, None, policy=policy)
    print(report.summary())
    return 2 if report.dangerous else 0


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


def cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[tuple[str, bool, str]] = []
    checks.append(("python", True, sys.version.split()[0]))
    checks.append(("tkinter (GUI)", _has_tk(), ""))
    clam = guard.find_clamscan()
    checks.append(("ClamAV engine", bool(clam), clam or "not found — heuristic "
                   "scan only (see tools/install_clamav.sh)"))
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
    checks.append(("no listener", not netshield.our_listening_sockets(), ""))
    checks.append(("upload capability", True, "disabled by design"))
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
    if os.path.isdir(src):
        data = mktorrent.build_from_directory(src, announce=args.announce)
        name = os.path.basename(src.rstrip(os.sep))
    else:
        with open(src, "rb") as fh:
            payload = fh.read()
        name = os.path.basename(src)
        data = mktorrent.build_torrent(name, [([name], payload)],
                                       announce=args.announce)
    out = args.out or (name + ".torrent")
    with open(out, "wb") as fh:
        fh.write(data)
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
    sub = parser.add_subparsers(dest="command", required=True)

    p_info = sub.add_parser("info", help="inspect a .torrent before downloading")
    p_info.add_argument("source")
    p_info.add_argument("--all", action="store_true",
                        help="show as if executables were selected")
    p_info.add_argument("--magnet-timeout", type=float, default=30.0,
                        help="seconds to wait for magnet metadata (default 30)")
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
    p_dl.add_argument("--quiet", action="store_true")
    p_dl.add_argument("--no-resume", action="store_true",
                      help="ignore pieces verified in an earlier run")
    p_dl.add_argument("--recheck", action="store_true",
                      help="re-hash files already on disk instead of trusting "
                           "the saved progress")
    p_dl.add_argument("--announce-interval", type=int, default=900)
    p_dl.add_argument("--announce-port", type=int, default=6881,
                      help="port to advertise to trackers (nothing listens on "
                           "it; some trackers dislike 0)")
    p_dl.add_argument("--read-timeout", type=float, default=90.0)
    p_dl.add_argument("--resume-state", default=None, help=argparse.SUPPRESS)
    p_dl.set_defaults(func=cmd_download)

    p_scan = sub.add_parser("scan", help="scan a directory for dangerous files")
    p_scan.add_argument("path")
    p_scan.add_argument("--quarantine-caution", action="store_true")
    p_scan.add_argument("--clamav", default=None)
    p_scan.set_defaults(func=cmd_scan)

    p_audit = sub.add_parser("audit", help="show network/attack-surface report")
    p_audit.add_argument("--require-vpn", action="store_true")
    p_audit.add_argument("--vpn", default=None)
    p_audit.set_defaults(func=cmd_audit)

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
    try:
        return int(args.func(args) or 0)
    except (TorrentError, EngineError) as exc:
        print(f"\n{PROG}: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
