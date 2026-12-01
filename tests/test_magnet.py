import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import BasePeer, ExtPeer

from torrentguard import bencode, magnet, metainfo, mktorrent

INFO_HASH = bytes(range(20))


def build(files, name="demo", piece_length=16384,
          announce="http://127.0.0.1:1/announce"):
    raw = mktorrent.build_torrent(name, files, piece_length=piece_length,
                                  announce=announce)
    payload = b"".join(content for _, content in files)
    return metainfo.parse_torrent(raw), raw, payload


async def start(peer):
    await peer.start()
    return peer


class TestMetadataFetch(unittest.IsolatedAsyncioTestCase):
    async def _run(self, peer, *, magnet_trackers=None, timeout=10):
        info_hash = peer.meta.info_hash
        m = metainfo.MagnetInfo(info_hash=info_hash, name="demo",
                                trackers=magnet_trackers or [])
        return await magnet.metadata_from_magnet(
            m, timeout=timeout, peer_hints=[("127.0.0.1", peer.port)])

    async def test_fetch_from_peer(self):
        meta, raw, payload = build([(["video.mkv"], os.urandom(30000)),
                           (["notes.txt"], b"hello")])
        peer = ExtPeer(meta, payload, raw)
        await start(peer)
        try:
            resolved = await self._run(peer)
            self.assertEqual(resolved.info_hash, meta.info_hash)
            self.assertEqual(resolved.name, meta.name)
            self.assertEqual(len(resolved.files), 2)
            self.assertEqual(resolved.total_length, meta.total_length)
            self.assertEqual([f.relpath for f in resolved.files],
                             [f.relpath for f in meta.files])
            self.assertGreaterEqual(peer.metadata_requests, 1)
            # the metadata client must not have uploaded anything
            self.assertEqual(peer.piece_messages_from_client, 0)
            self.assertEqual(peer.have_messages_from_client, 0)
        finally:
            await peer.stop()

    async def test_magnet_trackers_are_kept(self):
        meta, raw, payload = build([(["a.bin"], b"a" * 5000)], announce=None)
        peer = ExtPeer(meta, payload, raw)
        await start(peer)
        try:
            resolved = await self._run(peer, magnet_trackers=[
                "udp://tracker.example:1337/announce"])
            self.assertEqual(resolved.trackers,
                             ["udp://tracker.example:1337/announce"])
        finally:
            await peer.stop()

    async def test_extra_trackers_are_used_and_kept(self):
        meta, raw, payload = build([(["a.bin"], b"a" * 5000)], announce=None)
        peer = ExtPeer(meta, payload, raw)
        await start(peer)
        try:
            m = metainfo.MagnetInfo(info_hash=meta.info_hash, name="demo",
                                    trackers=[])
            resolved = await magnet.metadata_from_magnet(
                m, timeout=8, peer_hints=[("127.0.0.1", peer.port)],
                extra_trackers=["udp://tracker.example:1337/announce"])
            self.assertEqual(resolved.trackers,
                             ["udp://tracker.example:1337/announce"])
        finally:
            await peer.stop()

    async def test_corrupt_metadata_rejected(self):
        meta, raw, payload = build([(["a.bin"], b"a" * 5000)])
        peer = ExtPeer(meta, payload, raw, corrupt_metadata=True)
        await start(peer)
        try:
            with self.assertRaises(magnet.MagnetError):
                await self._run(peer, timeout=5)
            self.assertEqual(peer.piece_messages_from_client, 0)
        finally:
            await peer.stop()

    async def test_reject_is_handled(self):
        meta, raw, payload = build([(["a.bin"], b"a" * 5000)])
        peer = ExtPeer(meta, payload, raw, reject=True)
        await start(peer)
        try:
            with self.assertRaises(magnet.MagnetError):
                await self._run(peer, timeout=5)
        finally:
            await peer.stop()

    async def test_oversized_metadata_rejected(self):
        meta, raw, payload = build([(["a.bin"], b"a" * 5000)])
        peer = ExtPeer(meta, payload, raw,
                       total_size_override=64 * 1024 * 1024)
        await start(peer)
        try:
            with self.assertRaises(magnet.MagnetError):
                await self._run(peer, timeout=5)
        finally:
            await peer.stop()

    async def test_peer_without_extension_support(self):
        meta, raw, payload = build([(["a.bin"], b"a" * 5000)])
        peer = BasePeer(meta, payload)
        await start(peer)
        try:
            with self.assertRaises(magnet.MagnetError):
                await self._run(peer, timeout=5)
        finally:
            await peer.stop()

    async def test_no_peers_message(self):
        m = metainfo.MagnetInfo(info_hash=INFO_HASH, name="x", trackers=[])
        with self.assertRaises(magnet.MagnetError) as ctx:
            await magnet.metadata_from_magnet(m, timeout=2)
        self.assertIn("no peers", str(ctx.exception))


class TestWrapper(unittest.IsolatedAsyncioTestCase):
    async def test_build_torrent_dict_rejects_hash_mismatch(self):
        meta, raw, payload = build([(["a.bin"], b"a" * 5000)])
        info = bencode.decode(raw)[b"info"]
        info_bytes = bencode.encode(info)
        m = metainfo.MagnetInfo(info_hash=b"\x00" * 20, name="x")
        with self.assertRaises(magnet.MagnetError):
            magnet.build_torrent_dict(info_bytes, b"\x00" * 20, m)

    async def test_wrapper_roundtrip(self):
        meta, raw, payload = build([(["a.bin"], b"a" * 5000),
                           (["sub", "b.txt"], b"b" * 900)])
        info_bytes = bencode.encode(bencode.decode(raw)[b"info"])
        m = metainfo.MagnetInfo(info_hash=meta.info_hash, name="demo",
                                trackers=["http://t.example/announce"])
        torrent_bytes = magnet.build_torrent_dict(info_bytes, meta.info_hash, m)
        parsed = metainfo.parse_torrent(torrent_bytes)
        self.assertEqual(parsed.info_hash, meta.info_hash)
        self.assertEqual(parsed.total_length, meta.total_length)
        self.assertEqual(parsed.trackers, ["http://t.example/announce"])

    def test_wrapper_preserves_noncanonical_info_bytes(self):
        meta, raw, _payload = build([(["a.bin"], b"a" * 5000)])
        info = bencode.decode(raw)[b"info"]
        info_bytes = b"d" + b"".join(
            str(len(key)).encode() + b":" + key + bencode.encode(value)
            for key, value in reversed(list(info.items()))) + b"e"
        info_hash = hashlib.sha1(info_bytes).digest()
        self.assertNotEqual(info_hash, meta.info_hash)
        m = metainfo.MagnetInfo(info_hash=info_hash, name="demo")
        torrent_bytes = magnet.build_torrent_dict(info_bytes, info_hash, m)
        self.assertIn(b"4:info" + info_bytes, torrent_bytes)
        parsed = metainfo.parse_torrent(torrent_bytes)
        self.assertEqual(parsed.info_hash, info_hash)


class TestExtHandshakeBits(unittest.TestCase):
    def test_reserved_bit_is_bep10(self):
        # bit 20 from the end of the field == reserved[5] & 0x10
        self.assertEqual(magnet.EXT_RESERVED[5], 0x10)
        self.assertEqual(magnet.EXT_RESERVED[2], 0x00)
        handshake = magnet.wire.build_handshake(INFO_HASH, b"-TG0100-" + b"a" * 12,
                                                reserved=magnet.EXT_RESERVED)
        self.assertEqual(handshake[25], 0x10)   # 20 (pstr+protocol) + 5
        self.assertEqual(len(handshake), 68)


if __name__ == "__main__":
    unittest.main()
