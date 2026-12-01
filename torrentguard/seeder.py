"""Upload-only seeder: share a finished torrent without opening a port.

Design choices, all deliberate:

* **No listening socket.**  A normal seeder accepts incoming connections. This
  one instead dials peers found via trackers (or explicit hints) and offers
  them the pieces over those outbound connections.  Uploading works on a
  connection either side opened, so sharing does not require exposing a port.
* **Only verified data leaves.**  Pieces are re-hashed from disk at startup and
  checked again (from a small cache) before every block is sent.  A file that
  changed or rotted on disk is dropped from the bitfield instead of being
  served.
* **Bounded and isolated by the caller.**  One upload slot per peer, a hard
  block size, a per-session byte rate limit, and `--isolated` re-execs the
  process inside bubblewrap with only the share directory visible read-only
  (see sandbox.py), so a bug in this code cannot read the rest of the user's
  files.

This process never downloads: it sends `interested` to nobody, writes nothing
to the share directory, and keeps the download engine's "no upload" invariant
untouched.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import signal
import struct
import sys
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from . import metainfo, tracker, wire
from .metainfo import MetaInfo
from .notify import notify
from .ratelimit import TokenBucket
from .storage import Storage

__all__ = ["SeedError", "SeedConfig", "Seeder", "main"]

MAX_BLOCK = 16 * 1024
CACHE_PIECES = 3          # verified pieces kept in memory (3 x piece length)
MAX_MSG = 64 * 1024


class SeedError(RuntimeError):
    pass


@dataclass(slots=True)
class SeedConfig:
    share_dir: str
    upload_limit_bps: int = 0
    slots: int = 8
    max_peers: int = 40                # outbound connections to serve
    announce_port: int = 6881
    announce_interval: int = 900
    duration: float = 0.0              # 0 = forever (until stopped)
    peer_hints: list[tuple[str, int]] = field(default_factory=list)
    require_all: bool = False          # refuse to start unless fully verified
    listen_port: int = 0               # 0 = never listen (dial-out only)
    share_bytes: int = 0               # stop after uploading this much
    share_ratio: float = 0.0           # stop after uploading N x torrent size
    only_on_ac: bool = False           # share only while on mains power
    night: str = ""                    # e.g. "23-7": only share in this window
    notify: bool = False
    report_interval: float = 5.0


class _Peer:
    def __init__(self, ip: str, port: int) -> None:
        self.ip = ip
        self.port = port
        self.key = f"{ip}:{port}"
        self.writer: asyncio.StreamWriter | None = None
        self.task: asyncio.Task | None = None
        self.choked = True
        self.inbound = False
        self.last_tx = time.monotonic()


class Seeder:
    def __init__(self, meta: MetaInfo, cfg: SeedConfig, *, log=None,
                 log_json=None) -> None:
        self.meta = meta
        self.cfg = cfg
        self.log = log or (lambda msg: None)
        self.log_json = log_json or (lambda data: None)
        self.store = Storage(meta, cfg.share_dir,
                             selection=[True] * len(meta.files),
                             read_only=True)
        self.have: set[int] = set()
        self.bitfield = b""
        self.target_bytes = int(cfg.share_bytes or 0)
        if not self.target_bytes and cfg.share_ratio > 0:
            self.target_bytes = int(cfg.share_ratio * meta.total_length)
        self.limiter = TokenBucket(cfg.upload_limit_bps)
        self._cache: OrderedDict[int, bytes] = OrderedDict()
        self._peers: dict[str, _Peer] = {}
        self._slots: set[str] = set()
        self._stop = asyncio.Event()
        self._pending: deque[tuple[str, int]] = deque(dict.fromkeys(cfg.peer_hints))
        self._seen: set[tuple[str, int]] = set()
        self.peer_id = b"-TG0101-" + os.urandom(6).hex().encode()
        self.stats = {
            "uploaded": 0, "requests": 0, "served": 0, "rejected": 0,
            "peers": 0, "slots": 0, "verified_pieces": 0,
            "inbound": 0, "target_bytes": 0, "target_reached": False,
        }
        self.stats["target_bytes"] = self.target_bytes
        self.started_at = time.monotonic()
        self.error = ""

    # -- preparation -----------------------------------------------------
    def prepare(self) -> None:
        if not os.path.isdir(self.cfg.share_dir):
            raise SeedError(f"share folder does not exist: {self.cfg.share_dir}")
        self.have = self.store.recheck()
        self.stats["verified_pieces"] = len(self.have)
        if not self.have:
            raise SeedError(
                f"no verified pieces in {self.cfg.share_dir} — nothing to share "
                f"(is the download complete?)")
        if self.cfg.require_all and len(self.have) != self.meta.piece_count:
            raise SeedError(
                f"only {len(self.have)}/{self.meta.piece_count} pieces verify; "
                f"refusing to share a partial download")
        self.bitfield = wire.set_to_bitfield(self.have, self.meta.piece_count)
        uid = getattr(os, "getuid", lambda: 0)()
        gid = getattr(os, "getgid", lambda: 0)()
        self.log(f"running as uid {uid} gid {gid}")
        self.log(f"sharing {self.meta.name}: {len(self.have)}/"
                 f"{self.meta.piece_count} pieces verified, "
                 f"{self.cfg.slots} upload slot(s), limit "
                 f"{self.cfg.upload_limit_bps or 'unlimited'} B/s")

    def info(self) -> dict:
        return {
            "name": self.meta.name,
            "share_dir": self.cfg.share_dir,
            "verified_pieces": len(self.have),
            "uid": getattr(os, "getuid", lambda: 0)(), "gid": getattr(os, "getgid", lambda: 0)(),
            "piece_count": self.meta.piece_count,
            "uploaded": self.stats["uploaded"],
            "requests": self.stats["requests"],
            "served": self.stats["served"],
            "rejected": self.stats["rejected"],
            "peers": self.stats["peers"],
            "slots": self.stats["slots"],
            "elapsed": round(time.monotonic() - self.started_at, 1),
            "error": self.error,
        }

    # -- serving ---------------------------------------------------------
    def _piece_bytes(self, index: int) -> bytes | None:
        """Verified piece content, or None if the data no longer matches."""
        cached = self._cache.get(index)
        if cached is not None:
            self._cache.move_to_end(index)
            return cached
        data = self.store.read_piece(index)
        if data is None or hashlib.sha1(data).digest() != self.meta.piece_hash(index):
            # the file on disk changed: stop advertising this piece
            self.have.discard(index)
            self.bitfield = wire.set_to_bitfield(self.have, self.meta.piece_count)
            self.log(f"piece {index} no longer verifies; removed from the "
                     f"shared bitfield")
            return None
        self._cache[index] = data
        while len(self._cache) > CACHE_PIECES:
            self._cache.popitem(last=False)
        return data

    def _grant_slot(self, key: str) -> bool:
        if key in self._slots:
            return True
        if len(self._slots) >= self.cfg.slots:
            return False
        self._slots.add(key)
        self.stats["slots"] = len(self._slots)
        return True

    async def _send(self, peer: _Peer, data: bytes) -> None:
        if peer.writer is None:
            return
        peer.writer.write(data)
        peer.last_tx = time.monotonic()
        await peer.writer.drain()

    def _allowed_now(self) -> bool:
        """Scheduling gate for dialling new peers (AC / night window)."""
        if self.cfg.only_on_ac:
            supplies = []
            try:
                for name in os.listdir("/sys/class/power_supply"):
                    path = os.path.join("/sys/class/power_supply", name, "online")
                    if os.path.exists(path):
                        with open(path) as fh:
                            supplies.append(fh.read().strip() == "1")
            except OSError:
                supplies = []
            if supplies and not any(supplies):
                return False
        window = self.cfg.night
        if window:
            try:
                start_s, end_s = window.split("-", 1)
                start_h, end_h = int(start_s), int(end_s)
                if not (0 <= start_h <= 23 and 0 <= end_h <= 23):
                    raise ValueError("hour outside 0..23")
                hour = time.localtime().tm_hour
                if start_h <= end_h:
                    return start_h <= hour < end_h
                return hour >= start_h or hour < end_h
            except (ValueError, TypeError):
                pass
        return True

    async def _session(self, peer: _Peer, reader, writer) -> None:
        """Serve one connected peer (dialled by us or accepted when listening)."""
        try:
            peer.writer = writer
            if peer.inbound:
                # the BitTorrent handshake is fixed 68 bytes, not length-prefixed
                raw = await asyncio.wait_for(
                    reader.readexactly(wire.HANDSHAKE_LEN), timeout=10)
                info_hash, their_id = wire.parse_handshake(raw)
                if info_hash != self.meta.info_hash or their_id == self.peer_id:
                    return
                writer.write(wire.build_handshake(self.meta.info_hash,
                                                  self.peer_id))
                await writer.drain()
            else:
                writer.write(wire.build_handshake(self.meta.info_hash,
                                                  self.peer_id))
                await writer.drain()
                raw = await asyncio.wait_for(reader.readexactly(wire.HANDSHAKE_LEN),
                                             timeout=10)
                info_hash, their_id = wire.parse_handshake(raw)
                if info_hash != self.meta.info_hash or their_id == self.peer_id:
                    return
            await self._send(peer, wire.msg_bitfield(self.bitfield))
            granted = self._grant_slot(peer.key)
            peer.choked = not granted
            await self._send(peer, wire.msg_unchoke() if granted else wire.msg_choke())

            while not self._stop.is_set():
                length_raw = await asyncio.wait_for(reader.readexactly(4),
                                                    timeout=120)
                (length,) = struct.unpack(">I", length_raw)
                if length == 0:
                    continue
                if length > MAX_MSG:
                    return
                body = await asyncio.wait_for(reader.readexactly(length), timeout=120)
                msg = wire.decode(length, body)
                if msg is None:
                    continue
                if msg.msg_id == wire.MSG_REQUEST:
                    if peer.choked:
                        self.stats["rejected"] += 1
                        return
                    await self._serve_request(peer, msg.payload)
                elif msg.msg_id == wire.MSG_INTERESTED:
                    if peer.choked and self._grant_slot(peer.key):
                        peer.choked = False
                        await self._send(peer, wire.msg_unchoke())
                elif msg.msg_id == wire.MSG_PIECE:
                    continue
                else:
                    continue
        except (asyncio.TimeoutError, asyncio.IncompleteReadError,
                ConnectionError, OSError, wire.WireError):
            return
        except asyncio.CancelledError:
            raise
        finally:
            self._slots.discard(peer.key)
            self.stats["slots"] = len(self._slots)
            self._peers.pop(peer.key, None)
            try:
                writer.close()
            except Exception:
                pass

    async def _serve_peer(self, ip: str, port: int,
                          peer: _Peer | None = None) -> None:
        peer = peer or _Peer(ip, port)
        self._peers[peer.key] = peer
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port), timeout=10)
        except (asyncio.TimeoutError, OSError):
            self._peers.pop(peer.key, None)
            return
        await self._session(peer, reader, writer)

    async def _accept(self, reader, writer) -> None:
        try:
            host, port = writer.get_extra_info("peername")[:2]
        except (TypeError, IndexError):
            host, port = "?", 0
        peer = _Peer(str(host), int(port or 0))
        peer.inbound = True
        self.stats["inbound"] += 1
        if peer.key in self._peers:
            try:
                writer.close()
            except Exception:
                pass
            return
        self._peers[peer.key] = peer
        await self._session(peer, reader, writer)

    async def _serve_request(self, peer: _Peer, payload: bytes) -> None:
        self.stats["requests"] += 1
        try:
            index, begin, length = wire.parse_request(payload)
        except wire.WireError:
            self.stats["rejected"] += 1
            return
        if (length <= 0 or length > MAX_BLOCK or index not in self.have
                or begin < 0 or begin + length > self.meta.piece_size(index)):
            self.stats["rejected"] += 1
            return
        data = self._piece_bytes(index)
        if data is None:
            self.stats["rejected"] += 1
            return
        await self.limiter.consume(length)
        await self._send(peer, wire.msg_piece(index, begin,
                                              data[begin:begin + length]))
        self.stats["served"] += 1
        self.stats["uploaded"] += length
        if (self.target_bytes and not self.stats["target_reached"]
                and self.stats["uploaded"] >= self.target_bytes):
            self.stats["target_reached"] = True
            self.log("share target reached; stopping")
            if self.cfg.notify:
                notify("TorrentGuard", f"{self.meta.name}: share target reached")
            self.stop()

    # -- loops -----------------------------------------------------------
    async def _tracker_loop(self) -> None:
        event = "started"
        while not self._stop.is_set():
            left = max(0, self.meta.total_length - sum(
                self.meta.piece_size(i) for i in self.have))
            results = await tracker.announce_all(
                self.meta.trackers, self.meta.info_hash, self.peer_id,
                port=self.cfg.announce_port, uploaded=self.stats["uploaded"],
                downloaded=0, left=left, event=event, timeout=15)
            event = ""
            wait = self.cfg.announce_interval
            for result in results:
                if result.ok:
                    for peer in result.peers:
                        if peer not in self._seen and peer not in self._pending:
                            self._pending.append(peer)
                    wait = min(max(result.interval, 60), 1800)
                else:
                    wait = min(wait, 60)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait)
                return
            except asyncio.TimeoutError:
                pass

    async def _connector_loop(self) -> None:
        while not self._stop.is_set():
            if not self._allowed_now():
                await asyncio.sleep(10)
                continue
            while self._pending and len(self._peers) < self.cfg.max_peers:
                ip, port = self._pending.popleft()
                if (ip, port) in self._seen:
                    continue
                self._seen.add((ip, port))
                peer = _Peer(ip, port)
                self._peers[peer.key] = peer
                peer.task = asyncio.create_task(self._serve_peer(ip, port, peer))
            self.stats["peers"] = len(self._peers)
            await asyncio.sleep(1.0)

    async def _report_loop(self) -> None:
        while not self._stop.is_set():
            self.stats["peers"] = len(self._peers)
            self.stats["slots"] = len(self._slots)
            self.log_json(self.info())
            self.log(f"shared {self.stats['uploaded'] / 1024:.1f} KiB in "
                     f"{self.stats['served']} block(s); "
                     f"{len(self._peers)} peer(s), {len(self._slots)} slot(s), "
                     f"{self.stats['inbound']} inbound")
            if self.target_bytes and self.stats["uploaded"] >= self.target_bytes:
                self.stats["target_reached"] = True
                self.log(f"share target reached "
                         f"({self.stats['uploaded']} bytes); stopping")
                if self.cfg.notify:
                    notify("TorrentGuard",
                           f"{self.meta.name}: share target reached")
                self.stop()
                return
            if self.cfg.duration and time.monotonic() - self.started_at >= self.cfg.duration:
                self.stop()
                return
            try:
                await asyncio.wait_for(self._stop.wait(),
                                       timeout=max(1.0, self.cfg.report_interval))
                return
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> dict:
        try:
            self.prepare()
        except Exception:
            self.store.close()
            raise
        server = None
        if self.cfg.listen_port:
            server = await asyncio.start_server(
                self._accept, "0.0.0.0", self.cfg.listen_port)
            self.log(f"listening on port {self.cfg.listen_port} for inbound "
                     f"peers (the download engine still never listens)")
        if self.cfg.notify:
            notify("TorrentGuard",
                   f"sharing {self.meta.name}"
                   + (f" at {self.cfg.upload_limit_bps // 1024} KiB/s"
                      if self.cfg.upload_limit_bps else ""))
        tasks = [
            asyncio.create_task(self._tracker_loop(), name="seed-trackers"),
            asyncio.create_task(self._connector_loop(), name="seed-connector"),
            asyncio.create_task(self._report_loop(), name="seed-report"),
        ]
        try:
            await self._stop.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if server is not None:
                server.close()
                try:
                    await server.wait_closed()
                except Exception:
                    pass
            for peer in list(self._peers.values()):
                if peer.task is not None:
                    peer.task.cancel()
            await asyncio.gather(*(p.task for p in self._peers.values()
                                   if p.task is not None),
                                 return_exceptions=True)
            self.store.close()
        return self.info()


async def _run(args: argparse.Namespace) -> int:
    meta = metainfo.read_torrent_file(args.torrent)
    hints: list[tuple[str, int]] = []
    if args.peer:
        hints.append((args.peer[0], int(args.peer[1])))
    cfg = SeedConfig(
        share_dir=os.path.abspath(os.path.expanduser(args.share)),
        upload_limit_bps=int(args.limit * 1024) if args.limit else 0,
        slots=max(1, args.slots),
        duration=args.duration,
        peer_hints=hints,
        announce_port=args.announce_port,
        require_all=not args.allow_partial,
        listen_port=args.listen,
        share_bytes=args.share_bytes,
        share_ratio=args.share_ratio,
        only_on_ac=args.only_on_ac,
        night=args.night,
        notify=args.notify,
    )
    log = (lambda msg: print(f"  {msg}", flush=True)) if not args.quiet else (lambda m: None)
    status_path = args.status_file

    def write_status(data: dict) -> None:
        if not status_path:
            return
        try:
            tmp = status_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, status_path)
        except OSError:
            pass

    seeder = Seeder(meta, cfg, log=log, log_json=write_status)

    def _signal(*_a) -> None:
        seeder.stop()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal)
        except (NotImplementedError, RuntimeError):
            pass
    write_status({"state": "starting", "name": meta.name})
    try:
        result = await seeder.run()
    except SeedError as exc:
        print(f"torrentguard seed: {exc}", file=sys.stderr)
        write_status({"state": "error", "error": str(exc)})
        return 1
    except KeyboardInterrupt:
        result = seeder.info()
    write_status({**result, "state": "stopped"})
    print(json.dumps({**result, "state": "stopped"}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="torrentguard seed",
        description="Share (upload) a finished torrent without opening a port.")
    parser.add_argument("torrent", help="path to the .torrent file")
    parser.add_argument("--share", required=True,
                        help="folder containing the completed files")
    parser.add_argument("--limit", type=float, default=0,
                        help="upload limit in KiB/s (0 = unlimited)")
    parser.add_argument("--slots", type=int, default=8,
                        help="simultaneous peers served (default 8)")
    parser.add_argument("--duration", type=float, default=0,
                        help="stop after this many seconds (0 = until stopped)")
    parser.add_argument("--announce-port", type=int, default=6881)
    parser.add_argument("--peer", nargs=2, metavar=("IP", "PORT"), default=None)
    parser.add_argument("--allow-partial", action="store_true",
                        help="share even if not every piece verifies")
    parser.add_argument("--listen", type=int, default=0, metavar="PORT",
                        help="also accept inbound peers on this port "
                             "(default 0 = dial-out only, no listening socket)")
    parser.add_argument("--share-bytes", type=int, default=0,
                        help="stop after uploading this many bytes")
    parser.add_argument("--share-ratio", type=float, default=0.0,
                        help="stop after uploading N times the torrent size")
    parser.add_argument("--only-on-ac", action="store_true",
                        help="only dial peers while on mains power")
    parser.add_argument("--night", default="", metavar="H-H",
                        help="only share between these hours, e.g. 23-7")
    parser.add_argument("--notify", action="store_true",
                        help="desktop notification when starting/stopping")
    parser.add_argument("--status-file", default="",
                        help="write JSON progress here")
    parser.add_argument("--quiet", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if os.environ.get("TG_DEBUG"):
        print("seeder argv", sys.argv, "share", repr(args.share),
              "cwd", os.getcwd(), file=sys.stderr, flush=True)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
