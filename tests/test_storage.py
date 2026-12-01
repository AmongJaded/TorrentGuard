import tempfile
import unittest
from unittest import mock

from torrentguard import metainfo, mktorrent, storage


class TestPortableFileIO(unittest.TestCase):
    """Exercise the Windows fallback used when os.pwrite/preadv are absent."""

    def test_write_and_recheck_without_positional_io(self):
        payload = b"portable-data-" * 4000
        raw = mktorrent.build_torrent(
            "x", [(["x.bin"], payload)], piece_length=16384)
        meta = metainfo.parse_torrent(raw)
        with tempfile.TemporaryDirectory() as tmp:
            store = storage.Storage(meta, tmp)
            store.prepare()
            try:
                with mock.patch.object(storage.os, "pwrite", None), \
                        mock.patch.object(storage.os, "preadv", None):
                    for index in range(meta.piece_count):
                        start = index * meta.piece_length
                        store.write_piece(
                            index, payload[start:start + meta.piece_size(index)])
                    self.assertEqual(store.recheck(),
                                     set(range(meta.piece_count)))
            finally:
                store.close()
            with open(meta.files[0].local_path(tmp), "rb") as fh:
                self.assertEqual(fh.read(), payload)


if __name__ == "__main__":
    unittest.main()
