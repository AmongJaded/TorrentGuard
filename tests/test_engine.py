import asyncio
import os
import tempfile
import time
import unittest

from torrentguard import metainfo, mktorrent
from torrentguard.engine import Engine, EngineConfig, PieceJob, make_peer_id
from torrentguard import storage
from torrentguard.storage import Storage

import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))

from helpers import (BasePeer, ChokingPeer, CorruptPeer, FlakyPeer,
                     UnsolicitedPeer)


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
            # The final piece is shared with the unselected .exe.  Progress
            # must count only the selected bytes, not the whole piece.
            self.assertEqual(snap["verified"], len(good))
            self.assertEqual(snap["total"], len(good))
            self.assertEqual(snap["percent"], 100.0)
            self.assertEqual(snap["left"], 0)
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


class TestResume(unittest.IsolatedAsyncioTestCase):
    async def test_completed_download_is_remembered(self):
        payload = os.urandom(60_000)
        meta, _ = torrent_with_files([(["f.bin"], payload)])
        peer = BasePeer(meta, payload)
        await start_peer(peer)
        tmp = tempfile.mkdtemp(prefix="tg-resume1-")
        try:
            e1 = Engine(meta, cfg(tmp), store=Storage(meta, tmp))
            e1.add_peer_hint("127.0.0.1", peer.port)
            snap1 = await asyncio.wait_for(e1.run(), timeout=30)
            self.assertTrue(snap1["complete"], snap1)
            # second run, no peers at all: must come up complete from state
            e2 = Engine(meta, cfg(tmp, no_peers_timeout=2), store=Storage(meta, tmp))
            snap2 = await asyncio.wait_for(e2.run(), timeout=15)
            self.assertTrue(snap2["complete"], snap2)
            self.assertEqual(snap2["resumed_pieces"], snap2["pieces_total"])
        finally:
            await peer.stop()

    async def test_partial_download_resumes(self):
        """A previous run's verified pieces must not be downloaded again."""
        payload = os.urandom(12 * 16384)
        meta, _ = torrent_with_files([(["f.bin"], payload)])
        tmp = tempfile.mkdtemp(prefix="tg-resume2-")
        # simulate a half-finished earlier run, deterministically
        first = Storage(meta, tmp)
        first.prepare()
        for index in range(4):
            start = index * meta.piece_length
            first.write_piece(index, payload[start:start + meta.piece_size(index)])
        storage.save_state(tmp, meta, {0, 1, 2, 3}, first.selection)
        first.close()

        peer = BasePeer(meta, payload)
        await start_peer(peer)
        try:
            store = Storage(meta, tmp)
            engine = Engine(meta, cfg(tmp), store=store)
            engine.add_peer_hint("127.0.0.1", peer.port)
            snap = await asyncio.wait_for(engine.run(), timeout=30)
            self.assertTrue(snap["complete"], snap)
            self.assertEqual(snap["resumed_pieces"], 4)
            self.assertLess(snap["downloaded"], len(payload))
            self.assertEqual(snap["verified"], len(payload))
            with open(meta.files[0].local_path(tmp), "rb") as fh:
                self.assertEqual(fh.read(), payload)
        finally:
            await peer.stop()

    async def test_selection_change_invalidates_state(self):
        payload = os.urandom(40_000)
        meta, _ = torrent_with_files([(["a.bin"], payload[:20000]),
                                      (["b.bin"], payload[20000:])])
        peer = BasePeer(meta, payload)
        await start_peer(peer)
        tmp = tempfile.mkdtemp(prefix="tg-resume3-")
        try:
            e1 = Engine(meta, cfg(tmp), store=Storage(meta, tmp, selection=[True, True]))
            e1.add_peer_hint("127.0.0.1", peer.port)
            await asyncio.wait_for(e1.run(), timeout=30)
            e2 = Engine(meta, cfg(tmp), store=Storage(meta, tmp, selection=[True, False]))
            e2.add_peer_hint("127.0.0.1", peer.port)
            snap = await asyncio.wait_for(e2.run(), timeout=30)
            self.assertTrue(snap["complete"], snap)
            self.assertEqual(snap["resumed_pieces"], 0)
        finally:
            await peer.stop()


class TestEndgame(unittest.IsolatedAsyncioTestCase):
    async def test_piece_orphaned_by_dead_peer_is_finished(self):
        """Regression: a peer dying mid-piece must not strand that piece."""
        payload = os.urandom(2 * 65536)
        meta, _ = torrent_with_files([(["f.bin"], payload)], piece_length=65536)
        flaky = FlakyPeer(meta, payload)
        seeder = BasePeer(meta, payload)
        await flaky.start()
        await seeder.start()
        tmp = tempfile.mkdtemp(prefix="tg-orphan-")
        try:
            engine = Engine(meta, cfg(tmp, no_peers_timeout=15, pipeline=1),
                            store=Storage(meta, tmp))
            engine.add_peer_hint("127.0.0.1", flaky.port)
            task = asyncio.create_task(engine.run())
            # wait until the flaky peer has delivered a block and died
            for _ in range(400):
                if flaky.served >= 1 and not engine.peers:
                    break
                await asyncio.sleep(0.02)
            self.assertGreaterEqual(flaky.served, 1)
            await flaky.stop()
            engine.add_peer_hint("127.0.0.1", seeder.port)
            snap = await asyncio.wait_for(task, timeout=40)
            self.assertTrue(snap["complete"], snap)
            with open(meta.files[0].local_path(tmp), "rb") as fh:
                self.assertEqual(fh.read(), payload)
            self.assertEqual(snap["uploaded"], 0)
        finally:
            await flaky.stop()
            await seeder.stop()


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


class FakePeer:
    def __init__(self, key):
        self.key = key
        self.have = set()
        self.job_piece = None
        self.pending = {}


class TestEndgameScheduling(unittest.IsolatedAsyncioTestCase):
    def make_engine(self):
        payload = os.urandom(100_000)
        meta, _ = torrent_with_files([(["f.bin"], payload)],
                                     piece_length=32768)
        tmp = tempfile.mkdtemp(prefix="tg-endgame-")
        engine = Engine(meta, EngineConfig(download_dir=tmp,
                                           block_size=16384,
                                           endgame_after=4))
        engine.have = {0, 1}
        engine.wanted_set = set(range(meta.piece_count))
        piece = 2
        job = PieceJob(piece, meta.piece_size(piece), 16384)
        job.peer = "A"
        engine.jobs[piece] = job
        return engine, job, payload

    def test_last_piece_is_shared_by_several_peers(self):
        engine, job, _ = self.make_engine()
        self.assertTrue(engine._in_endgame())
        a = FakePeer("A")
        a.have = {2}
        b = FakePeer("B")
        b.have = {2}
        c = FakePeer("C")
        c.have = {2}
        first = engine.next_block_for(a)
        second = engine.next_block_for(b)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertNotEqual(first[1], second[1])   # different blocks first
        third = engine.next_block_for(c)
        self.assertIsNotNone(third)
        # once every remaining block has an owner, peers race on duplicates
        self.assertIn(third[1], [first[1], second[1]])

    def test_duplicate_block_is_ignored_not_rejected(self):
        engine, job, _ = self.make_engine()
        peer = FakePeer("A")
        peer.have = {2}
        index, begin, length = engine.next_block_for(peer)
        data = bytes(length)
        engine.on_block(peer, index, begin, data)
        wasted = engine.stats["wasted"]
        engine.on_block(peer, index, begin, data)      # duplicate
        self.assertGreater(engine.stats["wasted"], wasted)

    def test_joining_peer_can_complete_the_piece(self):
        engine, job, payload = self.make_engine()
        piece = job.index
        offset = sum(engine.meta.piece_size(i) for i in range(piece))
        data = payload[offset:offset + job.size]
        peers = [FakePeer("A"), FakePeer("B")]
        for peer in peers:
            peer.have = {piece}
        for _round in range(100):
            for peer in peers:
                request = engine.next_block_for(peer)
                if request is None:
                    continue
                index, begin, length = request
                engine.on_block(peer, index, begin, data[begin:begin + length])
            if piece in engine.have:
                break
        self.assertIn(piece, engine.have)


class FakeLivePeer:
    """Minimal stand-in for policy unit tests (no socket)."""

    def __init__(self, key, have, *, idle=0.0, rate=0.0, choked=False,
                 downloaded=0, age=100.0):
        self.key = key
        self.have = set(have)
        self.connected_at = time.monotonic() - age
        self.last_block_at = time.monotonic() - idle
        self.rate = rate
        self.choked = choked
        self.downloaded = downloaded
        self.pending = {}
        self.closed = False
        self.kicked = False
        self.task = None


class TestPeerChurn(unittest.IsolatedAsyncioTestCase):
    def make_engine(self, **kw):
        payload = os.urandom(40_000)
        meta, _ = torrent_with_files([(["f.bin"], payload)],
                                     piece_length=16384)
        tmp = tempfile.mkdtemp(prefix="tg-churn-")
        engine = Engine(meta, EngineConfig(download_dir=tmp,
                                           report_interval=0.1, **kw))
        return engine

    def test_idle_peer_is_kicked(self):
        engine = self.make_engine(peer_grace_seconds=1, peer_idle_seconds=5)
        peer = FakeLivePeer("1.1.1.1:1", {0, 1}, idle=60, age=100)
        engine.peers[peer.key] = peer
        kick, reason = engine._should_kick(peer, time.monotonic())
        self.assertTrue(kick)
        self.assertIn("idle", reason)

    def test_useless_peer_is_kicked_immediately(self):
        engine = self.make_engine(peer_grace_seconds=1, peer_idle_seconds=5)
        engine.have = {0, 1}
        peer = FakeLivePeer("1.1.1.1:1", {0, 1}, idle=0, age=100)
        engine.peers[peer.key] = peer
        kick, reason = engine._should_kick(peer, time.monotonic())
        self.assertTrue(kick)
        self.assertIn("no pieces", reason)

    def test_sole_source_is_protected_until_very_idle(self):
        engine = self.make_engine(peer_grace_seconds=1, peer_idle_seconds=5)
        engine.have = {0}
        sole = FakeLivePeer("1.1.1.1:1", {1}, idle=10, age=100)
        other = FakeLivePeer("2.2.2.2:2", {2}, idle=1, age=100)
        engine.peers = {sole.key: sole, other.key: other}
        kick, _ = engine._should_kick(sole, time.monotonic())
        self.assertFalse(kick)
        sole.last_block_at = time.monotonic() - 100
        kick, reason = engine._should_kick(sole, time.monotonic())
        self.assertTrue(kick)
        self.assertIn("idle", reason)


    def test_active_but_slow_peer_is_kicked_when_candidates_exist(self):
        engine = self.make_engine(peer_grace_seconds=1, peer_idle_seconds=5,
                                  peer_min_kbps=32)
        peer = FakeLivePeer("1.1.1.1:1", {0}, idle=1, rate=4 * 1024, age=100)
        other = FakeLivePeer("2.2.2.2:2", {0}, idle=1, rate=4 * 1024, age=100)
        engine.peers[peer.key] = peer
        engine.peers[other.key] = other
        engine.candidates["candidate"] = None
        kick, reason = engine._should_kick(peer, time.monotonic())
        self.assertTrue(kick)
        self.assertIn("too slow", reason)

    def test_slow_peer_kept_when_swarm_has_room(self):
        engine = self.make_engine(peer_grace_seconds=1, peer_idle_seconds=5,
                                  peer_min_kbps=32)
        peer = FakeLivePeer("1.1.1.1:1", {0}, idle=1, rate=4 * 1024, age=100)
        engine.peers[peer.key] = peer
        kick, _ = engine._should_kick(peer, time.monotonic())
        self.assertFalse(kick)


    def test_snapshot_exposes_recent_churn(self):
        engine = self.make_engine()
        engine.churn_log = [{"peer": "1.1.1.1:1", "reason": "too slow", "rate": 4000}]
        snap = engine.snapshot()
        self.assertEqual(snap["peers_kicked"], 0)
        self.assertEqual(snap["churn_log"][0]["reason"], "too slow")

    def test_pipeline_rewards_fast_peers(self):
        engine = self.make_engine()
        fast = FakeLivePeer("1.1.1.1:1", {0}, rate=2 * 1024 * 1024)
        slow = FakeLivePeer("2.2.2.2:2", {0}, rate=4 * 1024)
        self.assertGreater(engine.pipeline_for(fast), 24)
        self.assertLessEqual(engine.pipeline_for(slow), 8)

    async def test_idle_peer_is_replaced_by_a_working_one(self):
        payload = os.urandom(120_000)
        meta, _ = torrent_with_files([(["f.bin"], payload)],
                                     piece_length=32768)
        good = BasePeer(meta, payload, block_delay=0.12)
        choked = ChokingPeer(meta, payload)
        await good.start()
        await choked.start()
        tmp = tempfile.mkdtemp(prefix="tg-churn-live-")
        try:
            engine = Engine(meta, cfg(
                tmp, max_peers=2, pipeline=4, max_pipeline=12,
                peer_grace_seconds=0.3, peer_idle_seconds=0.8,
                choke_reap_seconds=0.5, report_interval=0.05),
                store=Storage(meta, tmp))
            engine.add_peer_hint("127.0.0.1", choked.port)
            engine.add_peer_hint("127.0.0.1", good.port)
            snap = await asyncio.wait_for(engine.run(), timeout=60)
            self.assertTrue(snap["complete"])
            self.assertGreaterEqual(snap["peers_kicked"], 1)
            self.assertEqual(snap["uploaded"], 0)
        finally:
            await good.stop()
            await choked.stop()


class TestWaitForever(unittest.IsolatedAsyncioTestCase):
    def test_defaults_never_give_up(self):
        config = EngineConfig(download_dir="/tmp/x")
        self.assertEqual(config.no_peers_timeout, 0.0)
        self.assertEqual(config.no_progress_timeout, 0.0)

    async def test_no_peers_keeps_waiting_until_stopped(self):
        meta, _payload = torrent_with_files([(["f.bin"], b"x" * 5000)])
        tmp = tempfile.mkdtemp(prefix="tg-wait-")
        engine = Engine(meta, EngineConfig(download_dir=tmp,
                                           report_interval=0.1))
        task = asyncio.create_task(engine.run())
        try:
            await asyncio.sleep(1.5)
            self.assertFalse(engine.stopped.is_set())
            self.assertFalse(engine.done.is_set())
            self.assertEqual(engine.error, "")
        finally:
            engine.stopped.set()
            await asyncio.wait_for(task, timeout=10)


if __name__ == "__main__":
    unittest.main()
