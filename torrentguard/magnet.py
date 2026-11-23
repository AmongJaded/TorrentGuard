"""Magnet links: fetch the torrent's metadata from peers (BEP 9 + BEP 10).

A magnet link carries only an info hash.  Before anything can be downloaded
(and before the risk report can be shown) the actual `info` dictionary has to
be fetched from a peer.  This module implements exactly that:

  * BEP 10 extension handshake (we advertise `ut_metadata` and nothing else)
  * BEP 9 metadata requests / data / reject messages
  * 16 KiB metadata pieces, assembled and **verified against the info hash**
    that came from the magnet -- a peer cannot substitute a different torrent
  * hard caps on metadata size, piece count and time, and the same outbound-
    only, no-upload posture as the engine

It is a separate, minimal client on purpose: it only ever sends handshakes,
`interested`, extension handshakes and `ut_metadata` requests.  It never sends
piece data, never listens, and is torn down as soon as the info dict is in.
"""

from __future__ import annotations

import asyncio
import hashlib
import random
import string
import struct
import time
from dataclasses import dataclass, field

from . import bencode, metainfo, tracker, wire
from .metainfo import MagnetInfo, MetaInfo, TorrentError

__all__ = [
    "MagnetError",
    "MetadataFetcher",
    "metadata_from_magnet",
    "EXT_RESERVED",
    "EXTENSION_BIT_BYTE",
    "EXTENSION_BIT_MASK",
    "OUR_UT_METADATA",
    "UT_METADATA",
    "MAX_METADATA",
]

# BEP 10 numbers reserved bits from the END of the 8-byte field: bit 0 is the
# DHT bit (reserved[7] & 0x01) and bit 20 is the extension bit, i.e.
# reserved[7 - 20//8] = reserved[5] with mask 1 << (20 % 8) = 0x10.
# (Getting this wrong makes every real client look like it has no BEP 10.)
EXT_RESERVED = b"\x00\x00\x00\x00\x00\x10\x00\x00"
EXTENSION_BIT_BYTE = 5
EXTENSION_BIT_MASK = 0x10
# The id we advertise for ut_metadata.  Per BEP 10 a peer sends extension
# messages using the id *we* advertised (the receiver's map), while we must
# send ours using the id *they* advertised.  Mixing the two silently drops
# every metadata reply -- which is exactly what happened against real peers.
OUR_UT_METADATA = 1
UT_METADATA = "ut_metadata"
META_PIECE = 16 * 1024
MAX_METADATA = 4 * 1024 * 1024        # an `info` dict larger than this is hostile
MAX_META_PIECES = MAX_METADATA // META_PIECE
MSG_EXTENDED = 20
EXT_REQUEST = 0
EXT_DATA = 1
EXT_REJECT = 2


class MagnetError(TorrentError):
    """Metadata could not be fetched or did not verify."""


def make_peer_id() -> bytes:
    alphabet = string.ascii_letters + string.digits
    return b"-TG0100-" + "".join(random.choice(alphabet)
                                 for _ in range(12)).encode()


@dataclass(slots=True)
class _PeerResult:
    ok: bool
    info: bytes = b""
    reason: str = ""


class MetadataFetcher:
    """Fetch and verify a torrent's `info` dict from peers."""

    def __init__(self, info_hash: bytes, peer_id: bytes, trackers: list[str], *,
                 timeout: float = 30.0, max_peers: int = 40,
                 connect_timeout: float = 8.0,
                 peer_hints: list[tuple[str, int]] | None = None,
                 log=None) -> None:
        if len(info_hash) != 20:
            raise MagnetError("info hash must be 20 bytes")
        self.info_hash = info_hash
        self.peer_id = peer_id
        self.trackers = list(trackers)
        self.timeout = timeout
        self.max_peers = max_peers
        self.connect_timeout = connect_timeout
        self.peer_hints = list(peer_hints or [])
        self.log = log or (lambda _msg: None)
        self.attempted = 0
        self.rejected = 0
        self.tracker_failures: list[str] = []
        # peers that completed our handshake: they are alive and can be used
        # as download seeds instead of waiting for the tracker again
        self.good_peers: list[tuple[str, int]] = []

    # -- discovery -------------------------------------------------------
    async def _discover(self) -> list[tuple[str, int]]:
        peers: list[tuple[str, int]] = list(self.peer_hints)
        if self.trackers:
            results = await tracker.announce_all(
                self.trackers, self.info_hash, self.peer_id,
                port=tracker.DEFAULT_ANNOUNCE_PORT,
                uploaded=0, downloaded=0, left=1, event="started",
                timeout=min(15.0, self.timeout))
            for result in results:
                if result.ok:
                    self.log(f"tracker {result.url[:50]}: {len(result.peers)} peer(s)")
                    peers.extend(result.peers)
                else:
                    self.tracker_failures.append(
                        f"{result.url[:60]}: {result.failure[:80]}")
                    self.log(f"tracker {result.url[:50]}: {result.failure[:70]}")
        seen: set[tuple[str, int]] = set()
        unique = []
        for peer in peers:
            if peer not in seen:
                seen.add(peer)
                unique.append(peer)
        return unique[:self.max_peers]

    # -- one peer --------------------------------------------------------
    async def _from_peer(self, ip: str, port: int) -> _PeerResult:
        reader = writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port), timeout=self.connect_timeout)
            writer.write(wire.build_handshake(self.info_hash, self.peer_id,
                                              reserved=EXT_RESERVED))
            await writer.drain()
            raw = await asyncio.wait_for(reader.readexactly(wire.HANDSHAKE_LEN),
                                         timeout=self.connect_timeout)
            peer_hash, _peer_id = wire.parse_handshake(raw)
            if peer_hash != self.info_hash:
                return _PeerResult(False, reason="peer is on a different torrent")
            reserved = raw[20:28]
            if not reserved[EXTENSION_BIT_BYTE] & EXTENSION_BIT_MASK:
                return _PeerResult(False, reason="peer does not speak BEP 10")
            if (ip, port) not in self.good_peers:
                self.good_peers.append((ip, port))

            # our extension handshake: we only want ut_metadata
            writer.write(wire.encode(MSG_EXTENDED, b"\x00" + bencode.encode({
                b"m": {UT_METADATA.encode(): OUR_UT_METADATA},
                b"v": b"TorrentGuard/1.0",
                b"reqq": 32,
            })))
            writer.write(wire.msg_interested())
            await writer.drain()

            their_ut_metadata: int | None = None
            total_size: int | None = None
            chunks: dict[int, bytes] = {}
            pieces_needed: int | None = None
            requested = False
            started = time.monotonic()

            while time.monotonic() - started < self.timeout:
                length_raw = await asyncio.wait_for(reader.readexactly(4),
                                                    timeout=max(1.0, self.timeout))
                (length,) = struct.unpack(">I", length_raw)
                if length == 0:
                    continue
                if length > min(wire.MAX_MESSAGE, MAX_METADATA + 64 * 1024):
                    return _PeerResult(False, reason="oversized message")
                body = await asyncio.wait_for(reader.readexactly(length),
                                              timeout=max(1.0, self.timeout))
                msg = wire.decode(length, body)
                if msg is None or msg.msg_id != MSG_EXTENDED or not msg.payload:
                    continue                    # everything else is irrelevant
                ext_id = msg.payload[0]
                payload = msg.payload[1:]

                if ext_id == 0:
                    # BEP 10 handshake: learn the peer's ut_metadata id
                    try:
                        header, _used = bencode.decode_prefix(payload)
                    except bencode.BencodeError:
                        return _PeerResult(False, reason="bad extension handshake")
                    if not isinstance(header, dict):
                        return _PeerResult(False, reason="bad extension handshake")
                    mapping = header.get(b"m")
                    if isinstance(mapping, dict):
                        raw_id = mapping.get(UT_METADATA.encode())
                        if isinstance(raw_id, int) and 0 <= raw_id <= 255:
                            their_ut_metadata = raw_id
                    if their_ut_metadata is None:
                        return _PeerResult(False, reason="peer has no ut_metadata")
                    if not requested:
                        request = bencode.encode({b"msg_type": EXT_REQUEST,
                                                  b"piece": 0})
                        writer.write(wire.encode(
                            MSG_EXTENDED, bytes([their_ut_metadata]) + request))
                        await writer.drain()
                        requested = True
                    continue

                if their_ut_metadata is None:
                    continue
                if ext_id != OUR_UT_METADATA:
                    # Some other extension of ours (we advertise only one).
                    continue

                try:
                    head, used = bencode.decode_prefix(payload)
                except bencode.BencodeError:
                    continue
                if not isinstance(head, dict):
                    continue
                msg_type = head.get(b"msg_type")
                piece = head.get(b"piece")
                if not isinstance(piece, int) or not 0 <= piece < MAX_META_PIECES:
                    return _PeerResult(False, reason="bad metadata piece index")
                if msg_type == EXT_REJECT:
                    self.rejected += 1
                    return _PeerResult(False, reason="peer rejected metadata")
                if msg_type != EXT_DATA:
                    continue
                size = head.get(b"total_size")
                if not isinstance(size, int) or not 0 < size <= MAX_METADATA:
                    return _PeerResult(False, reason="implausible metadata size")
                if total_size is None:
                    total_size = size
                    pieces_needed = (size + META_PIECE - 1) // META_PIECE
                    if pieces_needed > MAX_META_PIECES:
                        return _PeerResult(False, reason="too many metadata pieces")
                    for index in range(1, pieces_needed):
                        request = bencode.encode({b"msg_type": EXT_REQUEST,
                                                  b"piece": index})
                        writer.write(wire.encode(
                            MSG_EXTENDED, bytes([their_ut_metadata]) + request))
                    await writer.drain()
                elif size != total_size:
                    return _PeerResult(False, reason="metadata size changed")
                chunk = payload[used:]
                if len(chunk) > META_PIECE:
                    return _PeerResult(False, reason="oversized metadata chunk")
                chunks[piece] = chunk
                if pieces_needed and len(chunks) == pieces_needed:
                    data = b"".join(chunks[i] for i in range(pieces_needed))
                    if len(data) != total_size:
                        return _PeerResult(False, reason="metadata length mismatch")
                    if hashlib.sha1(data).digest() != self.info_hash:
                        return _PeerResult(False, reason="metadata hash mismatch")
                    return _PeerResult(True, info=data)
            return _PeerResult(False, reason="timed out waiting for metadata")
        except (asyncio.TimeoutError, asyncio.IncompleteReadError,
                ConnectionError, OSError, wire.WireError) as exc:
            return _PeerResult(False, reason=f"{type(exc).__name__}")
        except asyncio.CancelledError:
            raise
        finally:
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass

    # -- orchestration ---------------------------------------------------
    async def fetch(self) -> bytes:
        """Ask peers for the metadata, in up to two discovery rounds.

        Swarms return lots of stale/NAT'd addresses: a single batch of 12 can
        be entirely dead even when the tracker reports thousands of seeders.
        Each round re-announces (fresh addresses) and tries a wider batch,
        never repeating a peer already contacted.
        """
        self._tried: set[tuple[str, int]] = set()
        announced = False
        last_error = "no peer supplied valid metadata"
        for round_no in range(2):
            peers = await self._discover()
            announced = True
            fresh = [p for p in peers if p not in self._tried]
            if not fresh:
                if round_no == 0:
                    tried = (", ".join(t[:70] for t in self.trackers)
                             or "this magnet carries no tracker at all")
                    detail = ""
                    if self.tracker_failures:
                        detail = " Failures: " + "; ".join(self.tracker_failures[:3])
                    raise MagnetError(
                        f"no peers found for this magnet. Trackers tried: {tried}.{detail}\n"
                        "Add another tracker, e.g. torrentguard download '<magnet>' "
                        "--tracker udp://tracker.opentrackr.org:1337/announce\n"
                        "or use the site's .torrent file. (DHT is deliberately "
                        "disabled in this client.)")
                break
            batch = fresh[:self.max_peers]
            self._tried.update(batch)
            self.attempted = len(self._tried)
            self.log(f"round {round_no + 1}: asking {len(batch)} peer(s) "
                     f"for the torrent metadata ({len(self._tried)} tried so far)")
            tasks = [asyncio.create_task(self._from_peer(ip, port))
                     for ip, port in batch]
            per_round = max(8.0, min(self.timeout / 2, 20.0))
            deadline = time.monotonic() + per_round
            pending: set[asyncio.Task] = set(tasks)
            try:
                while pending and time.monotonic() < deadline:
                    wait_for = max(0.5, deadline - time.monotonic())
                    done, pending = await asyncio.wait(
                        pending, return_when=asyncio.FIRST_COMPLETED,
                        timeout=wait_for)
                    for task in done:
                        try:
                            result = task.result()
                        except Exception as exc:          # noqa: BLE001
                            result = _PeerResult(False, reason=type(exc).__name__)
                        if result.ok and result.info:
                            self.log("metadata received and verified against "
                                     "the magnet info hash")
                            return result.info
                        if result.reason:
                            last_error = result.reason
                            if result.reason not in ("TimeoutError",):
                                self.log(f"peer refused: {result.reason}")
                if pending:
                    last_error = "peer(s) timed out"
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        raise MagnetError(
            f"no peer supplied valid metadata ({self.attempted} tried, "
            f"{self.rejected} refused; last: {last_error})")


def build_torrent_dict(info_bytes: bytes, info_hash: bytes,
                       magnet: MagnetInfo) -> bytes:
    """Wrap a verified `info` dict into a normal torrent file for the parser."""
    try:
        info = bencode.decode(info_bytes)
    except bencode.BencodeError as exc:
        raise MagnetError(f"peer sent invalid metadata: {exc}") from None
    if not isinstance(info, dict):
        raise MagnetError("peer sent metadata that is not a dictionary")
    # belt and braces: the hash was checked, but re-encode canonically
    if hashlib.sha1(bencode.encode(info)).digest() != info_hash:
        raise MagnetError("metadata does not match the magnet info hash")
    meta: dict[bytes, object] = {b"info": info}
    if magnet.trackers:
        meta[b"announce"] = magnet.trackers[0].encode()
        meta[b"announce-list"] = [[t.encode()] for t in magnet.trackers]
    return bencode.encode(meta)


async def metadata_from_magnet(magnet: MagnetInfo, *, timeout: float = 30.0,
                               peer_hints: list[tuple[str, int]] | None = None,
                               extra_trackers: list[str] | None = None,
                               peer_sink: list[tuple[str, int]] | None = None,
                               log=None) -> MetaInfo:
    """Resolve a magnet into a full MetaInfo (verified against its info hash).

    `extra_trackers` are merged into the magnet's own list *before* discovery,
    which is what makes a magnet with a dead or single tracker usable.
    """
    merged = list(dict.fromkeys(list(magnet.trackers)
                               + [t for t in (extra_trackers or []) if t]))
    magnet = MagnetInfo(info_hash=magnet.info_hash, name=magnet.name,
                        trackers=merged)
    fetcher = MetadataFetcher(magnet.info_hash, make_peer_id(), magnet.trackers,
                              timeout=timeout, peer_hints=peer_hints, log=log)
    info_bytes = await fetcher.fetch()
    if peer_sink is not None:
        for peer in fetcher.good_peers:
            if peer not in peer_sink:
                peer_sink.append(peer)
    torrent_bytes = build_torrent_dict(info_bytes, magnet.info_hash, magnet)
    try:
        meta = metainfo.parse_torrent(torrent_bytes,
                                      source_uri=f"magnet:{magnet.info_hash_hex}")
    except TorrentError as exc:
        raise MagnetError(f"metadata is not a usable torrent: {exc}") from None
    if meta.info_hash != magnet.info_hash:
        raise MagnetError("resolved torrent does not match the magnet")
    if not meta.trackers:
        meta.trackers = list(magnet.trackers)
    return meta
