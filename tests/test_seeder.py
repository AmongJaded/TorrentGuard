import asyncio
import os
import socket
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import metainfo, mktorrent, wire
from torrentguard.seeder import SeedConfig, SeedError, Seeder
from torrentguard.storage import Storage


def make_torrent(pieces: int = 4, piece_length: int = 16384):
    payload = os.urandom(piece_length * pieces)
    raw = mktorrent.build_torrent(
        "demo", [(["f.bin"], payload)], piece_length=piece_length,
        announce="http://127.0.0.1:1/announce")
    return metainfo.parse_torrent(raw), payload


def write_share(meta, payload: bytes, share: str) -> None:
    store = Storage(meta, share)
    store.prepare()
    for index in range(meta.piece_count):
        start = index * meta.piece_length
        store.write_piece(index, payload[start:start + meta.piece_size(index)])
    store.close()


class Requester:
    """A minimal peer that asks the seeder for every piece."""

    def __init__(self, meta) -> None:
        self.meta = meta
        self.data = bytearray(meta.total_length)
        self.got = 0
        self.port = 0
        self.error = ""
        self.bitfield: bytes | None = None
        self.done = asyncio.Event()
        self.server: asyncio.AbstractServer | None = None
        self.unchoked = False

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            try:
                await self.server.wait_closed()
            except Exception:
                pass

    async def _handle(self, reader, writer) -> None:
        try:
            raw = await asyncio.wait_for(reader.readexactly(68), timeout=10)
            info_hash, _peer_id = wire.parse_handshake(raw)
            if info_hash != self.meta.info_hash:
                self.error = "wrong info hash"
                return
            peer_id = (b"-RQ0001-" + os.urandom(6).hex().encode())[:20]
            writer.write(wire.build_handshake(self.meta.info_hash, peer_id))
            writer.write(wire.msg_bitfield(
                b"\x00" * wire.bitfield_count(self.meta.piece_count)))
            writer.write(wire.msg_interested())
            await writer.drain()
            requested = False
            while not self.done.is_set():
                length_raw = await asyncio.wait_for(reader.readexactly(4), timeout=20)
                (length,) = struct.unpack(">I", length_raw)
                if length == 0:
                    continue
                body = await asyncio.wait_for(reader.readexactly(length), timeout=20)
                msg = wire.decode(length, body)
                if msg is None:
                    continue
                if msg.msg_id == wire.MSG_BITFIELD:
                    self.bitfield = msg.payload
                elif msg.msg_id == wire.MSG_UNCHOKE and not requested:
                    self.unchoked = True
                    requested = True
                    for index in range(self.meta.piece_count):
                        writer.write(wire.msg_request(
                            index, 0, self.meta.piece_size(index)))
                    await writer.drain()
                elif msg.msg_id == wire.MSG_PIECE:
                    index, begin, data = wire.parse_piece(msg.payload)
                    offset = index * self.meta.piece_length + begin
                    self.data[offset:offset + len(data)] = data
                    self.got += 1
                    if self.got == self.meta.piece_count:
                        self.done.set()
        except asyncio.CancelledError:
            raise
        except Exception as exc:                    # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                writer.close()
            except Exception:
                pass


class RequesterClient:
    """Connects *to* a seeder — used to test --listen mode."""

    def __init__(self, meta, port: int) -> None:
        self.meta = meta
        self.port = port
        self.data = bytearray(meta.total_length)
        self.got = 0

    async def fetch(self, timeout: float = 20) -> None:
        reader = writer = None
        for _attempt in range(60):
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1",
                                                               self.port)
                break
            except OSError:
                await asyncio.sleep(0.2)
        if reader is None:
            raise RuntimeError("seeder never started listening")
        try:
            writer.write(wire.build_handshake(
                self.meta.info_hash, (b"-RC0001-" + os.urandom(6).hex().encode())[:20]))
            await writer.drain()
            await asyncio.wait_for(reader.readexactly(68), timeout=10)
            writer.write(wire.msg_bitfield(
                b"\x00" * wire.bitfield_count(self.meta.piece_count)))
            writer.write(wire.msg_interested())
            await writer.drain()
            requested = False
            deadline = time.monotonic() + timeout
            while self.got < self.meta.piece_count and time.monotonic() < deadline:
                length_raw = await asyncio.wait_for(reader.readexactly(4), timeout=15)
                (length,) = struct.unpack(">I", length_raw)
                if length == 0:
                    continue
                body = await asyncio.wait_for(reader.readexactly(length), timeout=15)
                msg = wire.decode(length, body)
                if msg is None:
                    continue
                if msg.msg_id == wire.MSG_UNCHOKE and not requested:
                    requested = True
                    for index in range(self.meta.piece_count):
                        writer.write(wire.msg_request(index, 0,
                                                      self.meta.piece_size(index)))
                    await writer.drain()
                elif msg.msg_id == wire.MSG_PIECE:
                    index, begin, data = wire.parse_piece(msg.payload)
                    offset = index * self.meta.piece_length + begin
                    self.data[offset:offset + len(data)] = data
                    self.got += 1
        finally:
            try:
                writer.close()
            except Exception:
                pass


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class TestSeeder(unittest.IsolatedAsyncioTestCase):
    async def test_serves_all_verified_pieces(self):
        meta, payload = make_torrent(4)
        share = tempfile.mkdtemp(prefix="tg-share-")
        write_share(meta, payload, share)
        requester = Requester(meta)
        await requester.start()
        seeder = Seeder(meta, SeedConfig(
            share_dir=share, peer_hints=[("127.0.0.1", requester.port)],
            duration=20), log=lambda _m: None)
        task = asyncio.create_task(seeder.run())
        try:
            await asyncio.wait_for(requester.done.wait(), timeout=20)
        finally:
            seeder.stop()
            await asyncio.wait_for(task, timeout=10)
            await requester.stop()
        self.assertEqual(requester.error, "")
        self.assertTrue(requester.unchoked)
        self.assertEqual(bytes(requester.data), payload)
        self.assertEqual(seeder.stats["uploaded"], len(payload))
        self.assertEqual(seeder.stats["served"], meta.piece_count)
        self.assertEqual(len(wire.bitfield_to_set(requester.bitfield,
                                                  meta.piece_count)),
                         meta.piece_count)

    async def test_upload_rate_limit_slows_the_transfer(self):
        meta, payload = make_torrent(8)          # 128 KiB
        share = tempfile.mkdtemp(prefix="tg-share-rl-")
        write_share(meta, payload, share)
        requester = Requester(meta)
        await requester.start()
        seeder = Seeder(meta, SeedConfig(
            share_dir=share, peer_hints=[("127.0.0.1", requester.port)],
            upload_limit_bps=64 * 1024, duration=20), log=lambda _m: None)
        started = time.monotonic()
        task = asyncio.create_task(seeder.run())
        try:
            await asyncio.wait_for(requester.done.wait(), timeout=25)
        finally:
            elapsed = time.monotonic() - started
            seeder.stop()
            await asyncio.wait_for(task, timeout=10)
            await requester.stop()
        self.assertEqual(bytes(requester.data), payload)
        self.assertGreater(elapsed, 0.8,
                           "64 KiB/s should take about a second for 128 KiB")

    async def test_failed_outbound_peer_is_removed(self):
        meta, payload = make_torrent(2)
        share = tempfile.mkdtemp(prefix="tg-share-dead-")
        write_share(meta, payload, share)
        port = free_port()
        seeder = Seeder(meta, SeedConfig(
            share_dir=share, peer_hints=[("127.0.0.1", port)],
            duration=30), log=lambda _m: None)
        task = asyncio.create_task(seeder.run())
        seen_key = ("127.0.0.1", port)
        peer_key = f"127.0.0.1:{port}"
        try:
            for _ in range(50):
                await asyncio.sleep(0.05)
                if (seen_key in seeder._seen
                        and peer_key not in seeder._peers):
                    break
            await asyncio.sleep(0.2)
            self.assertIn(seen_key, seeder._seen)
            self.assertNotIn(peer_key, seeder._peers)
        finally:
            seeder.stop()
            await asyncio.wait_for(task, timeout=10)

    async def test_listen_mode_serves_inbound_peer(self):
        meta, payload = make_torrent(4)
        share = tempfile.mkdtemp(prefix="tg-share-listen-")
        write_share(meta, payload, share)
        port = free_port()
        seeder = Seeder(meta, SeedConfig(share_dir=share, listen_port=port,
                                         duration=30), log=lambda _m: None)
        task = asyncio.create_task(seeder.run())
        client = RequesterClient(meta, port)
        try:
            await client.fetch(timeout=20)
        finally:
            seeder.stop()
            await asyncio.wait_for(task, timeout=15)
        self.assertEqual(bytes(client.data), payload)
        self.assertGreaterEqual(seeder.stats["inbound"], 1)

    async def test_share_byte_target_stops_the_seeder(self):
        meta, payload = make_torrent(4)              # 64 KiB
        share = tempfile.mkdtemp(prefix="tg-share-target-")
        write_share(meta, payload, share)
        requester = Requester(meta)
        await requester.start()
        seeder = Seeder(meta, SeedConfig(
            share_dir=share, peer_hints=[("127.0.0.1", requester.port)],
            share_bytes=32 * 1024, duration=30), log=lambda _m: None)
        task = asyncio.create_task(seeder.run())
        try:
            await asyncio.wait_for(task, timeout=25)
        finally:
            if not task.done():
                seeder.stop()
                await asyncio.wait_for(task, timeout=10)
            await requester.stop()
        self.assertTrue(seeder.stats["target_reached"])
        self.assertGreaterEqual(seeder.stats["uploaded"], 32 * 1024)

    def test_scheduling_window(self):
        meta, _payload = make_torrent(2)
        share = tempfile.mkdtemp(prefix="tg-share-sched-")
        hour = time.localtime().tm_hour
        closed = Seeder(meta, SeedConfig(share_dir=share, night=f"{hour}-{hour}"),
                        log=lambda _m: None)
        self.assertFalse(closed._allowed_now())
        opened = Seeder(meta, SeedConfig(
            share_dir=share, night=f"{hour}-{(hour + 1) % 24}"),
            log=lambda _m: None)
        self.assertTrue(opened._allowed_now())
        desktop = Seeder(meta, SeedConfig(share_dir=share, only_on_ac=True),
                         log=lambda _m: None)
        self.assertTrue(desktop._allowed_now())   # no battery on this machine

    async def test_no_verified_data_is_refused(self):
        meta, _payload = make_torrent(2)
        share = tempfile.mkdtemp(prefix="tg-share-empty-")
        seeder = Seeder(meta, SeedConfig(share_dir=share), log=lambda _m: None)
        with self.assertRaises(SeedError):
            await seeder.run()

    def test_corrupted_piece_is_dropped(self):
        meta, payload = make_torrent(2)
        share = tempfile.mkdtemp(prefix="tg-share-corrupt-")
        write_share(meta, payload, share)
        seeder = Seeder(meta, SeedConfig(share_dir=share), log=lambda _m: None)
        seeder.prepare()
        path = meta.files[0].local_path(share)
        with open(path, "r+b") as fh:
            fh.seek(0)
            fh.write(b"\x00" * 64)               # rot the first piece
        self.assertIsNone(seeder._piece_bytes(0))
        self.assertNotIn(0, seeder.have)
        self.assertIsNotNone(seeder._piece_bytes(1))

    def test_partial_share_refused_unless_allowed(self):
        meta, payload = make_torrent(4)
        share = tempfile.mkdtemp(prefix="tg-share-partial-")
        write_share(meta, payload, share)
        # truncate the last piece to make it fail verification
        path = meta.files[0].local_path(share)
        with open(path, "r+b") as fh:
            fh.truncate(meta.total_length - 100)
        strict = Seeder(meta, SeedConfig(share_dir=share, require_all=True),
                       log=lambda _m: None)
        with self.assertRaises(SeedError):
            strict.prepare()
        loose = Seeder(meta, SeedConfig(share_dir=share, require_all=False),
                       log=lambda _m: None)
        loose.prepare()
        self.assertGreater(len(loose.have), 0)


if __name__ == "__main__":
    unittest.main()
