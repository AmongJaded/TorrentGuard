"""The download engine: outbound-only, upload-free, verify-before-write.

Design invariants (enforced here, not just documented):

  1. **No listening socket.**  The process only ever calls
     `asyncio.open_connection()`.  There is no `start_server` anywhere in the
     codebase, so there is no port to scan, no protocol parser exposed to
     strangers, and nothing to exploit remotely.
  2. **No upload.**  The engine never sends a `piece` message, never sends
     `unchoke`, and publishes an *empty* bitfield (it owns zero pieces).
     `stats["uploaded"]` is a hard counter that only ever reads 0.  Peers
     that ask us for data are counted (`requests_ignored`) and ignored.
  3. **Verify before write.**  A piece reaches the disk only after its SHA-1
     matches the piece hash in the torrent.  A peer that sends corrupt data
     is disconnected after two strikes; the data is discarded.
  4. **Strict on the wire.**  Every message is length-checked, and every
     index/offset/length is validated against this torrent before use.
  5. **Fail closed.**  If a required VPN interface disappears or a disk write
     fails, the session stops instead of continuing in an unsafe state.
"""

from __future__ import annotations

import asyncio
import hashlib
import random
import string
import struct
import time
from collections import deque
from dataclasses import dataclass, field

from . import storage, tracker, wire
from .ratelimit import TokenBucket
from .metainfo import MetaInfo
from .storage import Storage

__all__ = ["Engine", "EngineConfig", "EngineError", "PeerInfo", "make_peer_id"]


class EngineError(RuntimeError):
    pass


def make_peer_id() -> bytes:
    """Random peer id, rotated every session (no stable fingerprint)."""
    alphabet = string.ascii_letters + string.digits
    return b"-TG0100-" + "".join(random.choice(alphabet) for _ in range(12)).encode()


@dataclass(slots=True)
class EngineConfig:
    download_dir: str
    peer_id: bytes = field(default_factory=make_peer_id)
    max_peers: int = 80
    max_peers_per_ip: int = 2
    pipeline: int = 12
    block_size: int = 16 * 1024
    connect_timeout: float = 12.0
    read_timeout: float = 90.0
    request_timeout: float = 45.0
    announce_interval: int = 900
    announce_port: int = 6881     # informational only: nothing listens
    numwant: int = tracker.DEFAULT_NUMWANT
    bind_address: str | None = None      # VPN interface IP; None = default route
    require_vpn: bool = False
    upload_enabled: bool = False         # invariant: must stay False
    announce_complete: bool = True
    resume: bool = True           # reuse pieces verified in an earlier run
    recheck: bool = False         # re-hash everything on disk instead of trusting state
    # 0 = never give up: keep retrying trackers/peers until the user stops it
    no_peers_timeout: float = 0.0
    no_progress_timeout: float = 0.0
    report_interval: float = 0.5
    endgame_after: int = 4               # steal stale jobs when this few remain
    max_total_retries: int = 4
    choke_reap_seconds: float = 120.0   # drop a peer that only ever chokes us
    peer_churn: bool = True             # evict unproductive peers, find better ones
    peer_grace_seconds: float = 20.0    # give a new connection time to prove itself
    peer_idle_seconds: float = 35.0     # no block for this long -> evict
    peer_min_kbps: float = 32.0         # below this after the grace period -> evict
    peer_bad_cooldown: float = 300.0    # seconds before reconnecting an evicted peer
    min_pipeline: int = 4               # request depth floor
    max_pipeline: int = 48              # request depth ceiling for fast peers
    max_download_bps: int = 0           # 0 = unlimited

    def __post_init__(self) -> None:
        if self.upload_enabled:
            raise EngineError(
                "upload is deliberately unsupported: TorrentGuard is download-only")
        if len(self.peer_id) != 20:
            raise EngineError("peer id must be 20 bytes")
        if self.block_size < 1024 or self.block_size > 128 * 1024:
            raise EngineError("block size out of range")
        self.block_size = max(1024, self.block_size & ~1023)


@dataclass(slots=True)
class PeerInfo:
    ip: str
    port: int
    source: str = "tracker"
    attempts: int = 0
    next_try: float = 0.0


class PieceJob:
    __slots__ = ("index", "size", "buffer", "received", "blocks", "in_flight",
                 "peer", "last_activity", "started")

    def __init__(self, index: int, size: int, block_size: int) -> None:
        self.index = index
        self.size = size
        self.buffer = bytearray(size)
        self.received: set[int] = set()
        self.blocks = (size + block_size - 1) // block_size
        self.in_flight: dict[int, str] = {}
        self.peer: str | None = None
        self.started = time.monotonic()
        self.last_activity = self.started

    def missing_block(self, block_size: int) -> int | None:
        for block in range(self.blocks):
            if block not in self.received and block not in self.in_flight:
                return block
        return None

    def block_len(self, block: int, block_size: int) -> int:
        return min(block_size, self.size - block * block_size)


class Engine:
    def __init__(self, meta: MetaInfo, cfg: EngineConfig, *,
                 store: Storage | None = None,
                 vpn_check=None) -> None:
        self.meta = meta
        self.cfg = cfg
        self.store = store or Storage(meta, cfg.download_dir)
        self.vpn_check = vpn_check
        self.peer_id = cfg.peer_id
        self.limiter = TokenBucket(cfg.max_download_bps)
        self.have: set[int] = set()
        self.jobs: dict[int, PieceJob] = {}
        self.availability: list[int] = [0] * meta.piece_count
        self.peers: dict[str, "PeerConn"] = {}
        self.candidates: dict[tuple[str, int], PeerInfo] = {}
        self.wanted: list[int] = self.store.wanted_pieces()
        self.wanted_set: set[int] = set(self.wanted)
        self.done = asyncio.Event()
        self.stopped = asyncio.Event()
        self.error: str = ""
        self.stats = {
            "uploaded": 0,            # hard invariant: never incremented
            "downloaded": 0,
            "wasted": 0,
            "requests_received": 0,   # peers asking US for data: always ignored
            "requests_ignored": 0,
            "bad_pieces": 0,
            "connections": 0,
            "peers_connected": 0,
            "peers_known": 0,
            "choked": 0,
            "stalled_steals": 0,
            "resumed_pieces": 0,
            "peers_kicked": 0,
            "peers_admitted": 0,
            "early_announces": 0,
        }
        self._rate_samples: deque[tuple[float, int]] = deque(maxlen=40)
        self._started_at = time.monotonic()
        self._finished_at: float | None = None
        self._tracker_intervals: list[int] = []
        self.tracker_log: list[dict] = []
        self.on_progress = None
        self._progress_task: asyncio.Task | None = None
        self._last_progress = 0.0
        self._seen_peer_ids: set[bytes] = set()
        # peer performance memory: key -> {rate, blocks, last}
        self._peer_memory: dict[str, dict] = {}
        # evicted peers are not re-admitted until the cooldown expires
        self._bad_until: dict[str, float] = {}
        self._need_peers = asyncio.Event()
        self._last_forced_announce = 0.0
        self.churn_log: list[dict] = []

    # -- configuration / introspection -----------------------------------
    def add_peer_hint(self, ip: str, port: int) -> None:
        if not 0 < port < 65536 or not ip:
            return
        key = f"{ip}:{port}"
        if key in self._bad_until:
            if time.monotonic() < self._bad_until[key]:
                return
            self._bad_until.pop(key, None)
        if (ip, port) not in self.candidates:
            self.candidates[(ip, port)] = PeerInfo(ip=ip, port=port, source="hint")

    def add_peer_hints(self, peers) -> None:
        for ip, port in peers:
            self.add_peer_hint(ip, port)

    @property
    def verified_bytes(self) -> int:
        """Bytes of *selected files* covered by verified pieces.

        A piece shared with an unselected file is fully verified in memory,
        but only its selected spans reach disk.  Counting the whole piece
        would overstate progress (and can make a safe-mode download announce
        "left=0" while pieces are still missing).
        """
        return self.store.selected_bytes(self.have)

    @property
    def wanted_bytes(self) -> int:
        return self.store.wanted_bytes()

    def left(self) -> int:
        return max(0, self.wanted_bytes - self.verified_bytes)

    @property
    def complete(self) -> bool:
        return len(self.have) >= len(self.wanted)

    def snapshot(self) -> dict:
        now = time.monotonic()
        elapsed = max(0.001, (self._finished_at or now) - self._started_at)
        total = max(1, self.wanted_bytes)
        done = self.verified_bytes
        pct = min(100.0, 100.0 * done / total) if total else 100.0
        rate = self._current_rate()
        eta = (total - done) / rate if rate > 1 else None
        peers_up = len(self.peers)
        return {
            "name": self.meta.name,
            "info_hash": self.meta.info_hash_hex,
            "percent": pct,
            "downloaded": self.stats["downloaded"],
            "verified": done,
            "total": total,
            "left": max(0, total - done),
            "rate": rate,
            "peers": peers_up,
            "choked": sum(1 for p in self.peers.values() if p.choked),
            "peers_kicked": self.stats["peers_kicked"],
            "churn_log": list(self.churn_log[-20:]),
            "early_announces": self.stats["early_announces"],
            "peers_detail": [
                {"addr": peer.key, "downloaded": peer.downloaded,
                 "choked": peer.choked, "pending": len(peer.pending),
                 "rate": round(peer.rate), "idle": round(now - peer.last_block_at, 1)}
                for peer in list(self.peers.values())[:12]
            ],
            "peers_known": len(self.candidates),
            "pieces_done": len(self.have),
            "pieces_total": len(self.wanted),
            "uploaded": self.stats["uploaded"],
            "requests_ignored": self.stats["requests_ignored"],
            "wasted": self.stats["wasted"],
            "bad_pieces": self.stats["bad_pieces"],
            "elapsed": elapsed,
            "eta": eta,
            "complete": self.complete,
            "error": self.error,
            "stopped": self.stopped.is_set(),
            "download_dir": self.cfg.download_dir,
            "trackers": len(self.meta.trackers),
            "resumed_pieces": self.stats["resumed_pieces"],
        }

    def _current_rate(self) -> float:
        if len(self._rate_samples) < 2:
            return 0.0
        t0, b0 = self._rate_samples[0]
        t1, b1 = self._rate_samples[-1]
        if t1 - t0 < 0.2:
            return 0.0
        return max(0.0, (b1 - b0) / (t1 - t0))

    # -- piece selection -------------------------------------------------
    def pick_piece(self, peer_have: set[int]) -> int | None:
        # An incomplete job whose peer vanished must become available again,
        # otherwise one peer disconnecting mid-piece strands that piece
        # forever (observed on a real 11k-piece torrent: 11158/11159 and a
        # permanent stall).  Prefer such jobs because they already hold data.
        for index, job in self.jobs.items():
            if job.peer is None and index not in self.have and index in peer_have:
                return index
        best: int | None = None
        best_avail = 1 << 30
        for index in peer_have:
            if index in self.have or index not in self.wanted_set:
                continue
            job = self.jobs.get(index)
            if job is not None:
                if job.peer is not None:
                    continue                  # another peer is on it
                return index
            avail = self.availability[index]
            if avail < best_avail:
                best_avail = avail
                best = index
                if avail <= 1:
                    break
        return best

    def _in_endgame(self) -> bool:
        """Near the end, let every peer race for the remaining blocks.

        Piece-ownership (one peer per piece) is good for throughput in the
        bulk of a download, but it serialises the tail: the last piece is
        fetched by a single connection while every other peer sits idle,
        which is exactly when a choking or slow peer hurts most.
        """
        remaining = len(self.wanted_set) - len(self.have)
        if remaining <= 0:
            return False
        if remaining <= self.cfg.endgame_after:
            return True
        blocks = 0
        for index in self.wanted_set - self.have:
            blocks += (self.meta.piece_size(index) + self.cfg.block_size - 1) \
                // self.cfg.block_size
            if blocks > 64:
                return False
        return blocks <= 64

    def _join_progress_job(self, peer: "PeerConn") -> PieceJob | None:
        """Pick an in-progress piece this peer has, preferring the closest to
        completion, so several peers can finish it together."""
        best: PieceJob | None = None
        best_left = 1 << 30
        for index in peer.have:
            if index in self.have or index not in self.wanted_set:
                continue
            job = self.jobs.get(index)
            if job is None:
                continue
            left = job.blocks - len(job.received)
            if left <= 0:
                continue
            if left < best_left:
                best, best_left = job, left
        return best

    def _endgame_block(self, job: PieceJob, peer: "PeerConn") -> int | None:
        duplicate: int | None = None
        for block in range(job.blocks):
            if block in job.received:
                continue
            if (job.index, block * self.cfg.block_size) in peer.pending:
                continue
            if block not in job.in_flight:
                return block              # nobody asked yet: take it first
            if duplicate is None:
                duplicate = block
        return duplicate                   # everyone already asked: race for it

    def _steal_stale_job(self) -> PieceJob | None:
        now = time.monotonic()
        candidates = [j for j in self.jobs.values()
                      if j.index not in self.have
                      and (j.peer is None or now - j.last_activity > 20.0)]
        if not candidates:
            return None
        job = min(candidates, key=lambda j: j.last_activity)
        job.in_flight.clear()
        job.peer = None
        self.stats["stalled_steals"] += 1
        return job

    def next_block_for(self, peer: "PeerConn") -> tuple[int, int, int] | None:
        """Reserve the next block for a peer, or None when nothing is wanted."""
        endgame = self._in_endgame()
        job: PieceJob | None = None
        if peer.job_piece is not None:
            candidate = self.jobs.get(peer.job_piece)
            if (candidate is not None and candidate.peer == peer.key) or (
                    candidate is not None and endgame
                    and candidate.index not in self.have):
                job = candidate
            else:
                peer.job_piece = None
        if job is None and endgame:
            job = self._join_progress_job(peer)
            if job is not None:
                peer.job_piece = job.index
        if job is None:
            index = self.pick_piece(peer.have)
            if index is not None:
                job = self.jobs.get(index)
                if job is None:
                    job = PieceJob(index, self.meta.piece_size(index),
                                   self.cfg.block_size)
                    self.jobs[index] = job
                job.peer = peer.key
                job.last_activity = time.monotonic()
                peer.job_piece = index
            else:
                remaining = len(self.wanted_set) - len(self.have)
                if remaining <= self.cfg.endgame_after:
                    job = self._steal_stale_job()
                    if job is not None:
                        job.peer = peer.key
                        peer.job_piece = job.index
        if job is None:
            return None
        block = self._endgame_block(job, peer) if endgame else \
            job.missing_block(self.cfg.block_size)
        if block is None:
            peer.job_piece = None
            return None
        job.in_flight.setdefault(block, peer.key)
        job.last_activity = time.monotonic()
        begin = block * self.cfg.block_size
        return job.index, begin, job.block_len(block, self.cfg.block_size)

    def on_block(self, peer: "PeerConn", index: int, begin: int, data: bytes) -> bool:
        """Store a received block. Returns True when a piece completed."""
        job = self.jobs.get(index)
        if job is None or len(data) == 0 or begin % self.cfg.block_size:
            self.stats["wasted"] += len(data)
            return False
        block = begin // self.cfg.block_size
        if block >= job.blocks:
            self.stats["wasted"] += len(data)
            return False
        if block in job.received or index in self.have:
            self.stats["wasted"] += len(data)   # duplicate block
            return False
        if len(data) != job.block_len(block, self.cfg.block_size):
            self.stats["wasted"] += len(data)
            peer.strike("block length does not match the request")
            return False
        job.buffer[begin:begin + len(data)] = data
        job.received.add(block)
        job.in_flight.pop(block, None)
        job.last_activity = time.monotonic()
        self.stats["downloaded"] += len(data)
        peer.last_block_at = time.monotonic()
        peer.blocks = getattr(peer, "blocks", 0) + 1
        if len(job.received) >= job.blocks:
            return self._finish_piece(peer, job)
        return False

    def _finish_piece(self, peer: "PeerConn", job: PieceJob) -> bool:
        index = job.index
        digest = hashlib.sha1(job.buffer).digest()
        if digest != self.meta.piece_hash(index):
            self.stats["bad_pieces"] += 1
            self.stats["wasted"] += job.size
            self.jobs.pop(index, None)
            if peer.job_piece == index:
                peer.job_piece = None
            peer.strike("piece failed its hash check")
            return False
        try:
            self.store.write_piece(index, bytes(job.buffer))
        except storage.StorageError as exc:
            self.error = f"disk write failed: {exc}"
            self.stopped.set()
            return False
        self.have.add(index)
        self.jobs.pop(index, None)
        if peer.job_piece == index:
            peer.job_piece = None
        self._check_complete()
        return True

    def _check_complete(self) -> None:
        if self.complete and not self.done.is_set():
            self._finished_at = time.monotonic()
            self.done.set()

    def pipeline_for(self, peer: "PeerConn") -> int:
        """Give fast peers a deeper request pipeline; keep slow ones modest."""
        depth = self.cfg.pipeline
        if self._in_endgame():
            depth *= 3
        kbps = peer.rate / 1024.0
        if kbps >= 1024:
            depth = max(depth, 40)
        elif kbps >= 256:
            depth = max(depth, 24)
        elif kbps >= 64:
            depth = max(depth, 16)
        elif 0 < kbps < self.cfg.peer_min_kbps:
            depth = min(depth, self.cfg.min_pipeline + 2)
        return max(self.cfg.min_pipeline, min(self.cfg.max_pipeline, depth))

    def note_peer_closed(self, peer: "PeerConn") -> None:
        if peer.downloaded <= 0:
            return
        self._peer_memory[peer.key] = {
            "rate": peer.rate, "blocks": peer.blocks,
            "last": time.monotonic(),
        }

    def _sample_peer_rates(self, now: float) -> None:
        for peer in self.peers.values():
            peer.rate_samples.append((now, peer.downloaded))
            t0, b0 = peer.rate_samples[0]
            t1, b1 = peer.rate_samples[-1]
            if t1 - t0 >= 2.0:
                peer.rate = max(0.0, (b1 - b0) / (t1 - t0))

    def _is_sole_source(self, peer: "PeerConn") -> bool:
        missing = self.wanted_set - self.have
        if not missing:
            return False
        peers_have: set[int] = set()
        for other in self.peers.values():
            if other is peer or other.closed:
                continue
            peers_have |= other.have
        return bool((peer.have & missing) - peers_have)

    def _should_kick(self, peer: "PeerConn", now: float) -> tuple[bool, str]:
        if not self.cfg.peer_churn or peer.closed:
            return False, ""
        age = now - peer.connected_at
        if age < self.cfg.peer_grace_seconds:
            return False, ""
        missing = self.wanted_set - self.have
        useful = peer.have & missing
        if not useful:
            return True, "has no pieces we still need"
        idle = now - peer.last_block_at
        sole = self._is_sole_source(peer)
        if peer.choked and peer.downloaded == 0 and age > self.cfg.choke_reap_seconds:
            return True, "choked and never sent data"
        if idle > self.cfg.peer_idle_seconds:
            limit = self.cfg.peer_idle_seconds * 4 if sole else self.cfg.peer_idle_seconds
            if idle > limit:
                return True, f"idle for {idle:.0f}s"
        if (not sole and age > self.cfg.peer_grace_seconds
                and peer.rate > 0 and peer.rate < self.cfg.peer_min_kbps * 1024
                and (len(self.peers) >= self.cfg.max_peers or self.candidates)):
            # A peer that trickles a block every few seconds is not idle, but
            # it still occupies a scarce slot in a full swarm.  Evict it so a
            # faster candidate can connect.
            return True, f"too slow ({peer.rate / 1024:.0f} KiB/s)"
        return False, ""

    def _kick_peer(self, peer: "PeerConn", reason: str) -> None:
        if peer.closed or peer.kicked:
            return
        peer.kicked = True
        now = time.monotonic()
        sole = self._is_sole_source(peer)
        self._bad_until[peer.key] = now + (
            60.0 if sole else self.cfg.peer_bad_cooldown)
        self.stats["peers_kicked"] += 1
        self.churn_log.append({
            "peer": peer.key, "reason": reason, "rate": round(peer.rate),
            "downloaded": peer.downloaded, "at": now,
        })
        del self.churn_log[:-50]
        if peer.task is not None:
            peer.task.cancel()
        else:
            self.forget_peer(peer)
        self._need_peers.set()

    def _reap_peers(self, now: float) -> None:
        if not self.cfg.peer_churn:
            return
        self._sample_peer_rates(now)
        for peer in list(self.peers.values()):
            kick, reason = self._should_kick(peer, now)
            if kick:
                self._kick_peer(peer, reason)
        if len(self.peers) < self.cfg.max_peers and not self.candidates:
            self._need_peers.set()

    def release_peer_jobs(self, peer_key: str) -> None:
        for job in self.jobs.values():
            for block, owner in list(job.in_flight.items()):
                if owner == peer_key:
                    job.in_flight.pop(block, None)
            if job.peer == peer_key:
                job.peer = None

    def add_availability(self, peer_key: str, pieces: set[int], delta: int) -> None:
        for index in pieces:
            if 0 <= index < len(self.availability):
                self.availability[index] = max(
                    0, min(1000, self.availability[index] + delta))

    # -- lifecycle -------------------------------------------------------
    def request_stop(self) -> None:
        self.stopped.set()

    async def run(self) -> dict:
        """Run until complete, stopped, or failed. Returns the final snapshot."""
        if self.cfg.require_vpn and self.vpn_check is not None:
            ok, reason = self.vpn_check()
            if not ok:
                self.error = f"VPN guard: {reason}"
                self.stopped.set()
                return self.snapshot()
        if not self.meta.trackers and not self.candidates:
            self.error = ("this torrent has no usable trackers, and DHT is off; "
                          "add a tracker or use a .torrent file")
            self.stopped.set()
            return self.snapshot()
        try:
            self.store.prepare()
        except Exception:
            self.store.close()
            raise
        self._load_resume()
        self._rate_samples.append((time.monotonic(), 0))
        tasks = [
            asyncio.create_task(self._tracker_loop(), name="tg-trackers"),
            asyncio.create_task(self._connector_loop(), name="tg-connector"),
            asyncio.create_task(self._progress_loop(), name="tg-progress"),
        ]
        try:
            await self._wait_finished()
            if self.complete and self.cfg.announce_complete and self.meta.trackers:
                try:
                    await asyncio.wait_for(tracker.announce_all(
                        self.meta.trackers, self.meta.info_hash, self.peer_id,
                        port=self.cfg.announce_port, uploaded=0,
                        downloaded=self.stats["downloaded"], left=0,
                        event="completed", timeout=8), timeout=12)
                except Exception:
                    pass
        finally:
            self._save_resume()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(
                *(conn.close("session finished")
                  for conn in list(self.peers.values())),
                return_exceptions=True)
            self.store.close()
        return self.snapshot()

    def _load_resume(self) -> None:
        if not self.cfg.resume and not self.cfg.recheck:
            return
        try:
            if self.cfg.recheck:
                verified = self.store.recheck(progress=None)
            else:
                verified = storage.load_state(self.cfg.download_dir, self.meta,
                                              self.store.selection)
        except Exception:
            verified = set()
        loaded = {i for i in verified if i in self.wanted_set}
        if not loaded:
            return
        self.have |= loaded
        self.stats["resumed_pieces"] = len(loaded)
        self._check_complete()

    def _reap_idle_choked(self, now: float) -> None:
        """Churn peers that only choke us.

        In an oversubscribed swarm a client that never uploads can be choked
        by nearly everyone; keeping those sockets forever means never meeting
        the peers that would serve us.  Drop a peer that has been connected
        for a while, is choking us and has sent nothing, but only when there
        are waiting candidates to replace it.
        """
        if len(self.candidates) < 3:
            return
        for peer in list(self.peers.values()):
            if (peer.choked and peer.downloaded == 0 and not peer.pending
                    and now - peer.connected_at > self.cfg.choke_reap_seconds):
                self.stats["choked_reaped"] = self.stats.get("choked_reaped", 0) + 1
                if peer.task is not None:
                    peer.task.cancel()

    def _save_resume(self) -> None:
        try:
            storage.save_state(self.cfg.download_dir, self.meta, self.have,
                               self.store.selection)
        except Exception:
            pass

    async def _wait_finished(self) -> None:
        start = time.monotonic()
        last_progress = start
        last_pieces = 0
        while True:
            if self.done.is_set() or self.stopped.is_set():
                return
            now = time.monotonic()
            # Only a newly verified piece counts as progress.  Counting raw
            # bytes lets a trickling or duplicate-sending peer defeat the
            # stall guard forever.
            if len(self.have) > last_pieces:
                last_pieces = len(self.have)
                last_progress = now
            if (not self.peers and not self.candidates
                    and self.cfg.no_peers_timeout > 0):
                if now - start > self.cfg.no_peers_timeout:
                    self.error = ("no peers found for this torrent "
                                  "(trackers returned nothing or are unreachable)")
                    self.stopped.set()
                    return
            if (self.cfg.no_progress_timeout > 0
                    and now - last_progress > self.cfg.no_progress_timeout):
                choked = sum(1 for p in self.peers.values() if p.choked)
                self.error = (f"stalled: no usable data for "
                              f"{int(now - last_progress)}s "
                              f"(peers connected: {len(self.peers)}, "
                              f"choking us: {choked}, "
                              f"verified {len(self.have)}/{len(self.wanted)} pieces)")
                self.stopped.set()
                return
            await asyncio.sleep(0.25)

    async def _progress_loop(self) -> None:
        while not (self.done.is_set() or self.stopped.is_set()):
            now = time.monotonic()
            self._rate_samples.append((now, self.stats["downloaded"]))
            self.stats["peers_connected"] = len(self.peers)
            self.stats["peers_known"] = len(self.candidates)
            if self.on_progress is not None and now - self._last_progress >= self.cfg.report_interval:
                self._last_progress = now
                try:
                    self.on_progress(self.snapshot())
                except Exception:
                    pass
            if int(now) % 15 == 0:
                self._save_resume()
            self._reap_idle_choked(now)
            self._reap_peers(now)
            await asyncio.sleep(self.cfg.report_interval)

    # -- trackers --------------------------------------------------------
    async def _tracker_loop(self) -> None:
        event = "started"
        fail_streak = 0
        while not (self.done.is_set() or self.stopped.is_set()):
            if self.cfg.require_vpn and self.vpn_check is not None:
                ok, reason = self.vpn_check()
                if not ok:
                    self.error = f"VPN guard: {reason}"
                    self.stopped.set()
                    return
            results = await tracker.announce_all(
                self.meta.trackers, self.meta.info_hash, self.peer_id,
                port=self.cfg.announce_port, uploaded=0,
                downloaded=self.stats["downloaded"],
                left=self.left(), event=event, numwant=self.cfg.numwant)
            event = ""
            wait = max(60.0, float(self.cfg.announce_interval))
            best: list[float] = []
            any_ok = False
            for res in results:
                entry = {
                    "url": res.url, "ok": res.ok, "failure": res.failure,
                    "peers": len(res.peers), "seeders": res.seeders,
                    "leechers": res.leechers, "interval": res.interval,
                    "warning": res.warning,
                }
                self.tracker_log.append(entry)
                del self.tracker_log[:-20]
                if res.ok:
                    any_ok = True
                    self.add_peer_hints(res.peers)
                    best.append(min(max(res.interval, 60), 900))
                else:
                    best.append(300.0)
            if any_ok:
                fail_streak = 0
                if best:
                    wait = min(wait, min(best))
                if self.stats["downloaded"] == 0:
                    # starved swarm: fresh peers may have an open upload slot
                    wait = min(wait, 60.0)
            else:
                # A failed announce is usually packet loss or a tracker quirk,
                # not a dead swarm: retry in seconds, not in five minutes.
                fail_streak += 1
                wait = min(300.0, 10.0 * (2 ** min(fail_streak, 5)))
            if self.complete or self.done.is_set():
                if self.cfg.announce_complete:
                    await tracker.announce_all(
                        self.meta.trackers, self.meta.info_hash, self.peer_id,
                        port=0, uploaded=0, downloaded=self.stats["downloaded"],
                        left=0, event="completed", timeout=8)
                return
            stop_task = asyncio.create_task(self.stopped.wait())
            need_task = asyncio.create_task(self._need_peers.wait())
            try:
                await asyncio.wait((stop_task, need_task), timeout=wait,
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                stop_task.cancel()
                need_task.cancel()
            if self.stopped.is_set():
                return
            if need_task.cancelled() is False and need_task.done():
                self._need_peers.clear()
                now = time.monotonic()
                gap = now - self._last_forced_announce
                if gap < 15.0:
                    try:
                        await asyncio.wait_for(self.stopped.wait(),
                                               timeout=15.0 - gap)
                    except asyncio.TimeoutError:
                        pass
                    if self.stopped.is_set():
                        return
                self._last_forced_announce = time.monotonic()
                self.stats["early_announces"] += 1
            if not self.meta.trackers:
                return

    # -- connections -----------------------------------------------------
    def _candidate_ok(self, info: PeerInfo, now: float) -> bool:
        key = f"{info.ip}:{info.port}"
        if key in self._bad_until:
            if now < self._bad_until[key]:
                return False
            self._bad_until.pop(key, None)
        if info.next_try > now:
            return False
        if info.attempts > self.cfg.max_total_retries:
            return False
        same_ip = sum(1 for p in self.peers.values() if p.ip == info.ip)
        return same_ip < self.cfg.max_peers_per_ip

    async def _connector_loop(self) -> None:
        last_spawn = 0.0
        while not (self.done.is_set() or self.stopped.is_set()):
            now = time.monotonic()
            if len(self.peers) < self.cfg.max_peers and now - last_spawn >= 0.05:
                eligible = [(key, info) for key, info in self.candidates.items()
                            if self._candidate_ok(info, now)]
                # known-good peers first, then peers with fewer failed attempts
                eligible.sort(key=lambda kv: (
                    -self._peer_memory.get(kv[0], {}).get("rate", 0.0),
                    kv[1].attempts))
                for key, info in eligible:
                    if len(self.peers) >= self.cfg.max_peers:
                        break
                    if self.candidates.pop(key, None) is None:
                        continue
                    info.attempts += 1
                    info.next_try = now + min(120, 4 * info.attempts)
                    peer = PeerConn(self, info.ip, info.port, info)
                    self.peers[peer.key] = peer
                    self.stats["connections"] += 1
                    peer.task = asyncio.create_task(peer.run(), name=f"tg-peer-{peer.key}")
                    peer.task.add_done_callback(self._peer_done)
                    last_spawn = now
            await asyncio.sleep(0.05)

    def _peer_done(self, task: asyncio.Task) -> None:
        try:
            task.result()
        except (asyncio.CancelledError, Exception):
            pass

    def forget_peer(self, peer: "PeerConn") -> None:
        self.peers.pop(peer.key, None)
        for index in peer.have:
            if 0 <= index < len(self.availability):
                self.availability[index] = max(0, self.availability[index] - 1)
        self.release_peer_jobs(peer.key)


class PeerConn:
    """One outbound peer connection. It can request, but never serves."""

    def __init__(self, engine: Engine, ip: str, port: int,
                 info: PeerInfo | None = None) -> None:
        self.engine = engine
        self.info = info
        self.cfg = engine.cfg
        self.ip = ip
        self.port = port
        self.key = f"{ip}:{port}"
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.peer_id: bytes = b""
        self.have: set[int] = set()
        self.choked = True
        self.pending: dict[tuple[int, int], int] = {}
        self.job_piece: int | None = None
        self.closed = False
        self.bad = 0
        self.task: asyncio.Task | None = None
        self.downloaded = 0
        self.rate = 0.0
        self.blocks = 0
        self.connected_at = time.monotonic()
        self.last_block_at = self.connected_at
        self.rate_samples: deque[tuple[float, int]] = deque(
            [(self.connected_at, 0)], maxlen=16)
        self.kicked = False
        self.ignored_requests = 0
        self.unsolicited = 0
        self.last_rx = time.monotonic()
        self.last_tx = time.monotonic()
        self._bitfield_seen = False
        self._stop_reason = ""

    # -- setup -----------------------------------------------------------
    async def run(self) -> None:
        try:
            await self._connect()
            await self._handshake()
            await self._send(wire.msg_bitfield(wire.empty_bitfield(
                self.engine.meta.piece_count)))
            await self._send(wire.msg_interested())
            await self._read_loop()
        except asyncio.CancelledError:
            raise
        except (ConnectionError, asyncio.IncompleteReadError, OSError,
                asyncio.TimeoutError) as exc:
            self._stop_reason = f"{type(exc).__name__}"
        except wire.WireError as exc:
            self._stop_reason = f"protocol violation: {exc}"
        except EngineError as exc:
            self._stop_reason = str(exc)
        except Exception as exc:  # never let one peer kill the session
            self._stop_reason = f"unexpected: {type(exc).__name__}"
        finally:
            await self.close(self._stop_reason or "closed")

    async def _connect(self) -> None:
        kwargs: dict = {}
        if self.cfg.bind_address:
            kwargs["local_addr"] = (self.cfg.bind_address, 0)
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_connection(self.ip, self.port, **kwargs),
            timeout=self.cfg.connect_timeout)

    async def _handshake(self) -> None:
        assert self.reader is not None and self.writer is not None
        self.writer.write(wire.build_handshake(self.engine.meta.info_hash,
                                               self.engine.peer_id))
        await self.writer.drain()
        raw = await asyncio.wait_for(self.reader.readexactly(wire.HANDSHAKE_LEN),
                                     timeout=self.cfg.connect_timeout)
        info_hash, peer_id = wire.parse_handshake(raw)
        if info_hash != self.engine.meta.info_hash:
            raise wire.WireError("peer is seeding a different torrent")
        if peer_id == self.engine.peer_id:
            raise wire.WireError("connected to ourselves")
        if peer_id in self.engine._seen_peer_ids:
            raise wire.WireError("duplicate peer id")
        self.engine._seen_peer_ids.add(peer_id)
        self.peer_id = peer_id

    async def _send(self, data: bytes) -> None:
        if self.closed or self.writer is None:
            return
        self.writer.write(data)
        self.last_tx = time.monotonic()
        if self.writer.transport.get_write_buffer_size() > 4 * 1024 * 1024:
            await asyncio.wait_for(self.writer.drain(), timeout=30)

    # -- main loop -------------------------------------------------------
    async def _read_loop(self) -> None:
        assert self.reader is not None
        engine = self.engine
        while not engine.stopped.is_set() and not engine.done.is_set():
            length_raw = await asyncio.wait_for(self.reader.readexactly(4),
                                               timeout=self.cfg.read_timeout)
            (length,) = struct.unpack(">I", length_raw)
            if length == 0:
                await self._maybe_keepalive()
                continue
            max_len = min(wire.MAX_MESSAGE,
                          max(64 * 1024, self.cfg.block_size + 1024))
            if length > max_len:
                raise wire.WireError(f"peer announced a {length}-byte message")
            body = await asyncio.wait_for(self.reader.readexactly(length),
                                          timeout=self.cfg.read_timeout)
            self.last_rx = time.monotonic()
            msg = wire.decode(length, body, max_len=max_len)
            if msg is None:
                continue
            await self._handle(msg)
            if self.choked is False and len(self.pending) < self.cfg.pipeline:
                await self._fill()
            await self._maybe_keepalive()

    async def _handle(self, msg: wire.Msg) -> None:
        mid = msg.msg_id
        engine = self.engine
        if mid == wire.MSG_CHOKE:
            self.choked = True
            engine.stats["choked"] += 1
            self.pending.clear()
            if self.job_piece is not None:
                job = engine.jobs.get(self.job_piece)
                if job is not None and job.peer == self.key:
                    job.peer = None
                    job.in_flight.clear()
                self.job_piece = None
            return
        if mid == wire.MSG_UNCHOKE:
            self.choked = False
            return
        if mid in (wire.MSG_INTERESTED, wire.MSG_NOT_INTERESTED):
            return
        if mid == wire.MSG_HAVE:
            index = wire.parse_have(msg.payload)
            if index >= engine.meta.piece_count:
                raise wire.WireError("have index out of range")
            if index not in self.have:
                self.have.add(index)
                engine.add_availability(self.key, {index}, 1)
            return
        if mid == wire.MSG_BITFIELD:
            if self._bitfield_seen or self.have:
                raise wire.WireError("duplicate bitfield")
            self._bitfield_seen = True
            pieces = wire.bitfield_to_set(msg.payload, engine.meta.piece_count)
            self.have = pieces
            engine.add_availability(self.key, pieces, 1)
            return
        if mid == wire.MSG_REQUEST:
            # We never unchoke anybody, so a request here is unsolicited.
            engine.stats["requests_received"] += 1
            engine.stats["requests_ignored"] += 1
            self.ignored_requests += 1
            return
        if mid == wire.MSG_CANCEL:
            return
        if mid == wire.MSG_PORT:
            return                      # DHT disabled; ignore
        if mid == wire.MSG_EXTENDED:
            return                      # we advertise no extensions
        if mid == wire.MSG_PIECE:
            await self._on_piece(msg.payload)
            return
        return                          # unknown ids are ignored by spec

    async def _on_piece(self, payload: bytes) -> None:
        index, begin, data = wire.parse_piece(payload)
        expected = self.pending.pop((index, begin), None)
        if expected is None:
            self.unsolicited += 1
            self.engine.stats["wasted"] += len(data)
            raise wire.WireError("peer sent a block we did not request")
        if len(data) != expected:
            self.engine.stats["wasted"] += len(data)
            raise wire.WireError("peer sent a block of the wrong length")
        if index >= self.engine.meta.piece_count or begin + len(data) > \
                self.engine.meta.piece_size(index):
            raise wire.WireError("block out of range")
        if self.engine.limiter.enabled:
            await self.engine.limiter.consume(len(data))
        self.downloaded += len(data)
        self.engine.on_block(self, index, begin, data)

    async def _fill(self) -> None:
        if self.choked or self.closed:
            return
        engine = self.engine
        pipeline = engine.pipeline_for(self)
        wrote = False
        while len(self.pending) < pipeline and not self.choked:
            request = engine.next_block_for(self)
            if request is None:
                break
            index, begin, length = request
            self.pending[(index, begin)] = length
            self.writer.write(wire.msg_request(index, begin, length))
            wrote = True
            if len(self.pending) >= pipeline:
                break
        if wrote:
            await asyncio.wait_for(self.writer.drain(), timeout=30)

    async def _maybe_keepalive(self) -> None:
        if time.monotonic() - self.last_tx > 100:
            await self._send(wire.msg_keepalive())

    # -- teardown --------------------------------------------------------
    def strike(self, reason: str) -> None:
        self.bad += 1
        if self.bad >= 2:
            self._stop_reason = reason
            if self.task is not None:
                self.task.cancel()

    async def close(self, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        self.pending.clear()
        self.engine.note_peer_closed(self)
        self.engine.forget_peer(self)
        # A peer id identifies a live connection, not a peer for all time.
        # Keeping it forever would reject every normal reconnect after an
        # eviction, a timeout, or a NAT rebind.
        if self.peer_id:
            self.engine._seen_peer_ids.discard(self.peer_id)
        if (not self.kicked and self.info is not None
                and not self.engine.complete
                and self.info.attempts <= self.cfg.max_total_retries):
            self.engine.candidates.setdefault(
                (self.ip, self.port),
                PeerInfo(ip=self.ip, port=self.port, source="retry",
                         attempts=self.info.attempts,
                         next_try=time.monotonic() + min(120, 4 * self.info.attempts)))
        if self.writer is not None:
            try:
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), timeout=1)
            except Exception:
                pass
        if reason:
            self._stop_reason = reason


async def download(meta: MetaInfo, cfg: EngineConfig, *,
                   store: Storage | None = None, peer_hints=None,
                   on_progress=None, vpn_check=None) -> dict:
    """Convenience wrapper: run one torrent to completion."""
    engine = Engine(meta, cfg, store=store, vpn_check=vpn_check)
    engine.on_progress = on_progress
    if peer_hints:
        engine.add_peer_hints(peer_hints)
    return await engine.run()
