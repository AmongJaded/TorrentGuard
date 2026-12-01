import os
import tempfile
import unittest

from torrentguard import bencode, mktorrent, metainfo


class TestStreamingBuilders(unittest.TestCase):
    def test_build_from_file_matches_in_memory_builder(self):
        payload = os.urandom(100_000)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "movie.mkv")
            with open(path, "wb") as fh:
                fh.write(payload)
            streamed = mktorrent.build_from_file(path, piece_length=16384)
        reference = mktorrent.build_torrent(
            "movie.mkv", [(["movie.mkv"], payload)], piece_length=16384)
        self.assertEqual(bencode.decode(streamed)[b"info"],
                         bencode.decode(reference)[b"info"])
        self.assertEqual(metainfo.parse_torrent(streamed).total_length,
                         len(payload))

    def test_build_from_directory_matches_in_memory_builder(self):
        files = {
            "a.bin": os.urandom(40_000),
            os.path.join("sub", "b.bin"): os.urandom(25_000),
            "empty.txt": b"",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for rel, content in files.items():
                path = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(content)
            base = os.path.basename(tmp)
            streamed = mktorrent.build_from_directory(
                tmp, piece_length=16384)
        reference = mktorrent.build_torrent(
            base, [(rel.split(os.sep), content)
                   for rel, content in sorted(files.items())],
            piece_length=16384)
        self.assertEqual(bencode.decode(streamed)[b"info"],
                         bencode.decode(reference)[b"info"])


if __name__ == "__main__":
    unittest.main()
