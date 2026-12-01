import hashlib
import os
import tempfile
import unittest

from torrentguard import bencode, metainfo, mktorrent
from torrentguard.metainfo import MagnetInfo, TorrentError, parse_magnet
from torrentguard.signatures import Risk


def simple_torrent(payload: bytes = b"hello torrent world" * 100,
                   name: str = "payload.bin") -> bytes:
    """Single-file torrent: in v1 the torrent `name` IS the file name."""
    return mktorrent.build_torrent(name, [([name], payload)], piece_length=16384)


def multi_torrent(parts=("target", "file.bin"), payload: bytes = b"m" * 400) -> bytes:
    """Multi-file torrent, so the `files` list exists for hostile rewrites."""
    return mktorrent.build_torrent(
        "demo", [(list(parts), payload), (["zzz-readme.txt"], b"readme")],
        piece_length=16384)


def rewrite(data: bytes, mutator) -> bytes:
    """Decode, mutate the dict, re-encode -- for building hostile fixtures."""
    obj = bencode.decode(data)
    mutator(obj)
    return bencode.encode(obj)


def unsorted_info_torrent(raw: bytes) -> tuple[bytes, bytes]:
    """Return a valid .torrent whose top-level info keys are in reverse order."""
    info = bencode.decode(raw)[b"info"]
    body = b"".join(
        str(len(key)).encode() + b":" + key + bencode.encode(value)
        for key, value in reversed(list(info.items())))
    info_bytes = b"d" + body + b"e"
    return b"d4:info" + info_bytes + b"e", info_bytes


class TestParseValid(unittest.TestCase):
    def test_single_file(self):
        payload = os.urandom(100_000)
        raw = mktorrent.build_torrent("movie.mkv", [(["movie.mkv"], payload)],
                                      piece_length=16384,
                                      announce="http://tracker.example/announce")
        meta = metainfo.parse_torrent(raw)
        self.assertEqual(meta.name, "movie.mkv")
        self.assertEqual(meta.total_length, len(payload))
        self.assertEqual(meta.piece_count, 7)
        self.assertEqual(meta.files[0].path, ("movie.mkv",))
        self.assertEqual(meta.trackers, ["http://tracker.example/announce"])
        self.assertEqual(meta.info_hash, bencode.sha1_info_hash(
            bencode.decode(raw)[b"info"]))
        self.assertEqual(meta.risk_summary()["overall"], "safe")

    def test_multi_file_and_offsets(self):
        files = [(["a.txt"], b"a" * 100), (["sub", "b.txt"], b"b" * 200)]
        raw = mktorrent.build_torrent("pack", files, piece_length=16384)
        meta = metainfo.parse_torrent(raw)
        self.assertEqual(len(meta.files), 2)
        self.assertEqual(meta.files[0].offset, 0)
        self.assertEqual(meta.files[1].offset, 100)
        self.assertEqual(meta.files[1].path, ("pack", "sub", "b.txt"))
        self.assertEqual(meta.total_length, 300)

    def test_last_piece_size(self):
        raw = mktorrent.build_torrent("x", [(["x.bin"], b"q" * 40000)],
                                      piece_length=16384)
        meta = metainfo.parse_torrent(raw)
        self.assertEqual(meta.piece_count, 3)
        self.assertEqual(meta.piece_size(0), 16384)
        self.assertEqual(meta.piece_size(2), 40000 - 32768)

    def test_dangerous_files_deselected(self):
        raw = mktorrent.build_torrent(
            "mixed", [(["good.mp4"], b"x" * 500), (["evil.exe"], b"MZ" + b"x" * 500)],
            piece_length=16384)
        meta = metainfo.parse_torrent(raw)
        by_name = {f.path[-1]: f for f in meta.files}
        self.assertFalse(by_name["evil.exe"].selected)
        self.assertTrue(by_name["good.mp4"].selected)
        self.assertEqual(meta.risk_summary()["overall"], "danger")
        self.assertEqual(by_name["evil.exe"].risk, Risk.DANGER)


class TestHostileMetadata(unittest.TestCase):
    def test_path_traversal_rejected(self):
        raw = multi_torrent()
        raw = rewrite(raw, lambda o: o[b"info"][b"files"].__setitem__(
            0, {b"length": 10, b"path": [b"..", b"..", b"evil.sh"]}))
        with self.assertRaises(TorrentError):
            metainfo.parse_torrent(raw)

    def test_absolute_path_neutralised(self):
        raw = multi_torrent()
        raw = rewrite(raw, lambda o: o[b"info"][b"files"].__setitem__(
            0, {b"length": 50, b"path": [b"/etc/cron.d/pwn"]}))
        meta = metainfo.parse_torrent(raw)
        # Single component: slashes become underscores, never a real path.
        self.assertEqual(meta.files[0].path, ("demo", "_etc_cron.d_pwn"))

    def test_rtl_override_stripped(self):
        name = "holiday\u202egnp.exe"
        self.assertEqual(metainfo.sanitize_component(name), "holidaygnp.exe")
        raw = multi_torrent()
        raw = rewrite(raw, lambda o: o[b"info"][b"files"].__setitem__(
            0, {b"length": 50, b"path": [name.encode("utf-8")]}))
        meta = metainfo.parse_torrent(raw)
        self.assertNotIn("\u202e", meta.files[0].path[-1])

    def test_nul_byte_rejected(self):
        raw = multi_torrent()
        raw = rewrite(raw, lambda o: o[b"info"][b"files"].__setitem__(
            0, {b"length": 50, b"path": [b"bad\x00name.bin"]}))
        with self.assertRaises(TorrentError):
            metainfo.parse_torrent(raw)

    def test_duplicate_paths_rejected(self):
        raw = multi_torrent()
        def dup(o):
            o[b"info"][b"files"][1][b"path"] = list(o[b"info"][b"files"][0][b"path"])
        with self.assertRaises(TorrentError):
            metainfo.parse_torrent(rewrite(raw, dup))

    def test_piece_count_mismatch_rejected(self):
        raw = simple_torrent()
        def shrink(o):
            o[b"info"][b"pieces"] = o[b"info"][b"pieces"][:-20]
        with self.assertRaises(TorrentError):
            metainfo.parse_torrent(rewrite(raw, shrink))

    def test_absurd_piece_length_rejected(self):
        for bad in (1024, 1 << 30):
            raw = simple_torrent()
            with self.assertRaises(TorrentError):
                metainfo.parse_torrent(
                    rewrite(raw, lambda o, b=bad: o[b"info"].__setitem__(
                        b"piece length", b)))

    def test_negative_length_rejected(self):
        raw = simple_torrent()
        with self.assertRaises(TorrentError):
            metainfo.parse_torrent(rewrite(
                raw, lambda o: o[b"info"].__setitem__(b"length", -5)))

    def test_garbage_trackers_dropped(self):
        raw = mktorrent.build_torrent(
            "t", [(["x"], b"d" * 50)], piece_length=16384,
            announce_list=[["javascript:alert(1)"], ["http://ok.example/a"],
                           ["wss://bad.example/"]])
        raw = rewrite(raw, lambda o: o[b"announce-list"].__setitem__(
            0, [b"javascript:alert(1)"]))
        meta = metainfo.parse_torrent(raw)
        self.assertEqual(meta.trackers, ["http://ok.example/a"])

    def test_not_a_torrent(self):
        with self.assertRaises(TorrentError):
            metainfo.parse_torrent(b"i42e")
        with self.assertRaises(TorrentError):
            metainfo.parse_torrent(b"l1:ae")

    def test_reserved_device_name(self):
        raw = multi_torrent(("CON.txt",))
        meta = metainfo.parse_torrent(raw)
        self.assertEqual(meta.files[0].path[-1], "_CON.txt")

    def test_local_path_stays_inside(self):
        raw = multi_torrent()
        meta = metainfo.parse_torrent(raw)
        with tempfile.TemporaryDirectory() as tmp:
            p = meta.files[0].local_path(tmp)
            self.assertTrue(os.path.realpath(p).startswith(os.path.realpath(tmp)))

    def test_non_bytes_utf8_name_falls_back(self):
        raw = simple_torrent()
        def bad_name(obj):
            obj[b"info"][b"name.utf-8"] = 123
        meta = metainfo.parse_torrent(rewrite(raw, bad_name))
        self.assertEqual(meta.name, "payload.bin")

    def test_empty_utf8_name_falls_back_to_name(self):
        raw = simple_torrent()
        def empty_name(obj):
            obj[b"info"][b"name.utf-8"] = b""
        meta = metainfo.parse_torrent(rewrite(raw, empty_name))
        self.assertEqual(meta.name, "payload.bin")

    def test_non_text_path_component_rejected(self):
        raw = multi_torrent()
        def bad_path(obj):
            obj[b"info"][b"files"][0][b"path"][0] = 123
        with self.assertRaises(TorrentError):
            metainfo.parse_torrent(rewrite(raw, bad_path))

    def test_tracker_list_is_capped(self):
        raw = mktorrent.build_torrent(
            "t", [(["x"], b"d" * 50)], piece_length=16384,
            announce_list=[[f"http://tracker{i}.example/a"] for i in range(100)])
        meta = metainfo.parse_torrent(raw)
        self.assertEqual(len(meta.trackers), metainfo.MAX_TRACKERS)


class TestRawInfoHash(unittest.TestCase):
    def test_hash_uses_bytes_as_written_not_re_encoding(self):
        canonical = simple_torrent()
        raw, info_bytes = unsorted_info_torrent(canonical)
        info = bencode.decode(raw)[b"info"]
        self.assertNotEqual(
            bencode.sha1_info_hash(info),
            hashlib.sha1(info_bytes).digest())
        meta = metainfo.parse_torrent(raw)
        self.assertEqual(
            meta.info_hash, hashlib.sha1(info_bytes).digest())
        self.assertEqual(meta.info_hash_hex, meta.info_hash.hex())

    def test_to_torrent_bytes_preserves_unsorted_info(self):
        canonical = simple_torrent()
        raw, info_bytes = unsorted_info_torrent(canonical)
        meta = metainfo.parse_torrent(raw)
        rebuilt = metainfo.to_torrent_bytes(meta)
        self.assertIn(b"4:info" + info_bytes, rebuilt)
        reparsed = metainfo.parse_torrent(rebuilt)
        self.assertEqual(reparsed.info_hash, meta.info_hash)
        self.assertEqual(reparsed.total_length, meta.total_length)


class TestMagnet(unittest.TestCase):
    def test_hex(self):
        h = "0123456789abcdef0123456789abcdef01234567"
        m = parse_magnet(f"magnet:?xt=urn:btih:{h}&dn=My+File&tr=http%3A%2F%2Ft.example%2Fa")
        self.assertEqual(m.info_hash_hex, h)
        self.assertEqual(m.name, "My File")
        self.assertEqual(m.trackers, ["http://t.example/a"])

    def test_base32(self):
        import base64
        raw = bytes.fromhex("0123456789abcdef0123456789abcdef01234567")
        b32 = base64.b32encode(raw).decode()
        m = parse_magnet(f"magnet:?xt=urn:btih:{b32}")
        self.assertEqual(m.info_hash, raw)

    def test_bad(self):
        for bad in ("magnet:?dn=x", "magnet:?xt=urn:btih:zz",
                    "http://example/x", "magnet:?xt=urn:btih:abc"):
            with self.assertRaises(TorrentError, msg=bad):
                parse_magnet(bad)

    def test_roundtrip(self):
        m = MagnetInfo(info_hash=bytes(20), name="a b", trackers=["udp://x:80/a"])
        again = parse_magnet(m.to_magnet())
        self.assertEqual(again.info_hash, m.info_hash)
        self.assertEqual(again.trackers, ["udp://x:80/a"])


if __name__ == "__main__":
    unittest.main()
