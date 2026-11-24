import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import guard, livescan, metainfo
from torrentguard.guard import Policy


def write(path, data, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    os.chmod(path, mode)
    return path


class TestCompletedFiles(unittest.TestCase):
    def test_file_completion_uses_all_overlapping_pieces(self):
        root = tempfile.mkdtemp(prefix="tg-live-")
        payload = b"a" * 40_000
        raw = __import__("torrentguard.mktorrent", fromlist=["x"]).build_torrent(
            "live", [(["a.bin"], payload[:20_000]), (["b.bin"], payload[20_000:])],
            piece_length=16_384)
        meta = metainfo.parse_torrent(raw)
        have = set()
        entry = meta.files[0]
        first = entry.offset // meta.piece_length
        last = (entry.offset + entry.length - 1) // meta.piece_length
        have.update(range(first, last + 1))
        self.assertTrue(livescan.file_is_complete(meta, entry, have))
        self.assertFalse(livescan.file_is_complete(meta, meta.files[1], have))
        seen = set()
        got = list(livescan.completed_files(meta, have, seen))
        self.assertEqual([e.relpath for e in got], ["live/a.bin"])
        self.assertEqual(list(livescan.completed_files(meta, have, seen)), [])


class TestLiveScanner(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="tg-live-scan-")
        self.fake = os.path.join(self.root, "fakeclamscan")
        write(self.fake, b"""#!/bin/sh
for a in "$@"; do
  [ -f "$a" ] || continue
  if grep -q EICAR "$a"; then echo "$a: Eicar FOUND"; exit 1; fi
  if grep -q LIVESCAN "$a"; then echo "$a: Test.Malware FOUND"; exit 1; fi
done
exit 0
""", 0o755)
        self.bad = write(os.path.join(self.root, "bad.bin"),
                         b"LIVESCAN" + b"x" * 100)
        self.clean = write(os.path.join(self.root, "clean.bin"), b"clean")

    def test_scanner_applies_verdict_while_download_continues(self):
        policy = Policy(clamav=self.fake, scan_workers=1,
                        scan_adaptive=False)
        scanner = livescan.LiveScanner(self.root, policy).start()
        entries = [
            metainfo.FileEntry(0, ("bad.bin",), os.path.getsize(self.bad), 0),
            metainfo.FileEntry(1, ("clean.bin",), os.path.getsize(self.clean),
                               os.path.getsize(self.bad)),
        ]
        for entry in entries:
            scanner.add(entry)
        verdicts = scanner.finish()
        self.assertIn("bad.bin", verdicts)
        self.assertIn("clean.bin", verdicts)
        self.assertEqual(verdicts["bad.bin"].risk, 2)
        self.assertFalse(os.path.exists(self.bad))
        self.assertTrue(os.path.exists(self.clean))


if __name__ == "__main__":
    unittest.main()
