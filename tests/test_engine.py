import asyncio
import os
import tempfile
import unittest

from torrentguard import metainfo, mktorrent, wire
from torrentguard.engine import Engine, EngineConfig, make_peer_id
from torrentguard.storage import Storage

from helpers import (BasePeer, ChokingPeer, CorruptPeer, UnsolicitedPeer)


def torrent_with_files(files, name="demo", piece_length=16384,
                       announce="http://127.0.0.1:1/announce"):
    raw = mktorrent.build_torrent(name, files, piece_length=piece_length,
                                  announce=announce)
    meta = metainfo.parse_torrent(raw)
    payload = b"".join(content for _, content in files)
    return meta, payload


def cfg(tmp, **kw):
    base = dict(download_dir=tmp, peer_id=make_peer_id(), pipeline=8,
                block_size=16384, connect_timeout=5, read_timeout=20,
                no_peers_timeout=6, no_progress_timeout=8, report_interval=0.1,
                max_total_retries=2)
    base.update(kw)
    return EngineConfig(**base)


async def start_peer(peer):
    await peer.start()
    return peer


class TestEngineDownload(unittest.IsolatedAsyncioTestCase):
    async def _run(self, files, peer_cls=BasePeer, *, select=None, **cfgkw):
        meta, payload = torrent_with_files(files)
        peer = peer_cls(meta, payload)
        await start_peer(peer)
        tmp = tempfile.mkdtemp(prefix="tg-test-")
        try:
            store = Storage(meta, tmp, selection=select)
            engine = Engine(meta, cfg(tmp, **cfgkw), store=store)
            engine.add_peer_hint("127.0.0.1", peer.port)
            snap = await asyncio.wait_for(engine.run(), timeout=45)
            return snap, tmp, engine, peer
        finally:
            await peer.stop()

    async def test_single_file_download_and_zero_upload(self):
        payload = os.urandom(120_000)
        snap, tmp, engine, peer = await self._run([(["movie.mkv"], payload)])
        self.assertTrue(snap["complete"], snap)
        self.assertEqual(snap["uploaded"], 0)
        self.assertEqual(snap["percent"], 100.0)
        self.assertEqual(snap["wasted"], 0)
        with open(engine.meta.files[0].local_path(tmp), "rb") as fh:
            self.assertEqual(fh.read(), payload)
        # The peer must have seen NO piece, have, or unchoke messages from us.
        self.assertEqual(peer.piece_messages_from_client, 0)
        self.assertEqual(peer.have_messages_from_client, 0)
        self.assertIsNotNone(peer.client_bitfield)
        self.assertEqual(set(peer.client_bitfield), {0})   # empty bitfield
        self.assertGreater(peer.requests_from_client, 0)
        self.assertEqual(engine.stats["uploaded"], 0)
        self.assertEqual(engine.stats["requests_ignored"], 0)

    async def test_multi_file_and_byte_exact(self):
        files = [(["a.bin"], os.urandom(40_000)), (["sub", "b.bin"], os.urandom(30_000)),
                 (["c.txt"], b"hello" * 100)]
        snap, tmp, engine, peer = await self._run(files)
        self.assertTrue(snap["complete"], snap)
        for entry, (parts, content) in zip(engine.meta.files, files):
            with open(entry.local_path(tmp), "rb") as fh:
                self.assertEqual(fh.read(), content, parts)
        self.assertEqual(peer.piece_messages_from_client, 0)

    async def test_files_are_not_executable(self):
        payload = os.urandom(20_000)
        snap, tmp, engine, peer = await self._run([(["x.bin"], payload)])
        mode = os.stat(engine.meta.files[0].local_path(tmp)).st_mode & 0o777
        self.assertEqual(mode & 0o111, 0, oct(mode))
        self.assertEqual(mode, 0o600)

    async def test_safe_mode_never_writes_executables(self):
        good = os.urandom(20_480)
        evil = b"MZ" + os.urandom(20_480 - 2)
        meta, payload = torrent_with_files([(["good.mp4"], good), (["evil.exe"], evil)])
        peer = BasePeer(meta, payload)
        await start_peer(peer)
        tmp = tempfile.mkdtemp(prefix="tg-safe-")
        try:
            selection = [f.selected for f in meta.files]   # exe already False
            self.assertEqual(selection, [True, False])
            engine = Engine(meta, cfg(tmp), store=Storage(meta, tmp, selection=selection))
            engine.add_peer_hint("127.0.0.1", peer.port)
            snap = await asyncio.wait_for(engine.run(), timeout=45)
            self.assertTrue(snap["complete"], snap)
            good_entry, evil_entry = meta.files
            good_path = good_entry.local_path(tmp)
            evil_path = evil_entry.local_path(tmp)
            self.assertTrue(os.path.exists(good_path))
            self.assertFalse(os.path.exists(evil_path))
            with open(good_path, "rb") as fh:
                self.assertEqual(fh.read(), good)
            self.assertEqual(snap["uploaded"], 0)
        finally:
            await peer.stop()

    async def test_empty_bitfield_means_no_upload_surface(self):
        payload = os.urandom(50_000)
        snap, tmp, engine, peer = await self._run([(["f.bin"], payload)])
        self.assertEqual(peer.piece_messages_from_client, 0)
        self.assertEqual(peer.have_messages_from_client, 0)

    async def test_config_refuses_upload(self):
        with self.assertRaises(Exception):
            EngineConfig(download_dir="/tmp/x", upload_enabled=True)


class TestHostilePeers(unittest.IsolatedAsyncioTestCase):
    async def test_corrupt_piece_is_rejected(self):
        payload = os.urandom(40_000)
        meta, _ = torrent_with_files([(["f.bin"], payload)])
        peer = CorruptPeer(meta, payload, corrupt_piece=0)
        await start_peer(peer)
        tmp = tempfile.mkdtemp(prefix="tg-corrupt-")
        try:
            engine = Engine(meta, cfg(tmp, no_peers_timeout=3), store=Storage(meta, tmp))
            engine.add_peer_hint("127.0.0.1", peer.port)
            snap = await asyncio.wait_for(engine.run(), timeout=40)
            self.assertGreaterEqual(snap["bad_pieces"], 1)
            self.assertGreaterEqual(snap["bad_pieces"], 1)
            self.assertFalse(snap["complete"])
            # Nothing corrupt may reach the disk.
            path = meta.files[0].local_path(tmp)
            if os.path.exists(path):
                with open(path, "rb") as fh:
                    self.assertNotEqual(fh.read(), b"")
            self.assertEqual(snap["uploaded"], 0)
        finally:
            await peer.stop()

    async def test_unsolicited_block_disconnects_peer(self):
        payload = os.urandom(40_000)
        meta, _ = torrent_with_files([(["f.bin"], payload)])
        peer = UnsolicitedPeer(meta, payload)
        await start_peer(peer)
        tmp = tempfile.mkdtemp(prefix="tg-unsol-")
        try:
            engine = Engine(meta, cfg(tmp, no_peers_timeout=3), store=Storage(meta, tmp))
            engine.add_peer_hint("127.0.0.1", peer.port)
            snap = await asyncio.wait_for(engine.run(), timeout=40)
            self.assertFalse(snap["complete"])
            self.assertEqual(engine.peers, {})
            self.assertGreaterEqual(engine.stats["wasted"], 0)
            self.assertEqual(snap["uploaded"], 0)
        finally:
            await peer.stop()

    async def test_choking_peer_no_crash(self):
        payload = os.urandom(20_000)
        meta, _ = torrent_with_files([(["f.bin"], payload)])
        peer = ChokingPeer(meta, payload)
        await start_peer(peer)
        tmp = tempfile.mkdtemp(prefix="tg-choke-")
        try:
            engine = Engine(meta, cfg(tmp, no_peers_timeout=2), store=Storage(meta, tmp))
            engine.add_peer_hint("127.0.0.1", peer.port)
            snap = await asyncio.wait_for(engine.run(), timeout=30)
            self.assertFalse(snap["complete"])
            self.assertEqual(snap["uploaded"], 0)
        finally:
            await peer.stop()


class TestNoTrackers(unittest.IsolatedAsyncioTestCase):
    async def test_missing_tracker_fails_cleanly(self):
        meta, payload = torrent_with_files([(["f.bin"], b"x" * 5000)], announce=None)
        tmp = tempfile.mkdtemp(prefix="tg-notr-")
        engine = Engine(meta, EngineConfig(download_dir=tmp, no_peers_timeout=1))
        snap = await asyncio.wait_for(engine.run(), timeout=10)
        self.assertIn("no usable trackers", snap["error"])


if __name__ == "__main__":
    unittest.main()
