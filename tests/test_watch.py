import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import mktorrent, watch


def old(path):
    stamp = time.time() - 30
    os.utime(path, (stamp, stamp))


class TestWatch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tg-watch-")
        self.dl = tempfile.mkdtemp(prefix="tg-watch-dl-")
        self.spawned = []

    def spawn(self, argv, **kwargs):
        self.spawned.append((argv, kwargs))
        return {"id": f"job-{len(self.spawned)}"}

    def test_valid_torrent_is_queued_and_archived(self):
        raw = mktorrent.build_torrent("w", [(["f.bin"], b"x" * 5000)])
        path = os.path.join(self.dir, "one.torrent")
        with open(path, "wb") as fh:
            fh.write(raw)
        old(path)
        started = watch.process_once(self.dir, self.dl, spawn=self.spawn,
                                     log=lambda _m: None)
        self.assertEqual(started, 1)
        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.isfile(os.path.join(
            self.dir, watch.WATCHED_DIRNAME, "one.torrent")))
        argv, kwargs = self.spawned[0]
        self.assertIn("download", argv)
        self.assertEqual(kwargs["kind"], "download")
        # The detached job must point at a stable copy, not the source file
        # the watcher is about to move away.
        self.assertTrue(os.path.isfile(kwargs["extra"]["source"]))

    def test_magnet_file_is_queued(self):
        path = os.path.join(self.dir, "x.magnet")
        with open(path, "w") as fh:
            fh.write("magnet:?xt=urn:btih:"
                     "0123456789abcdef0123456789abcdef01234567")
        old(path)
        started = watch.process_once(self.dir, self.dl, spawn=self.spawn,
                                     log=lambda _m: None)
        self.assertEqual(started, 1)
        self.assertTrue(self.spawned[0][1]["extra"]["source"].startswith(
            "magnet:?"))

    def test_invalid_file_is_left_alone(self):
        path = os.path.join(self.dir, "bad.torrent")
        with open(path, "wb") as fh:
            fh.write(b"not a torrent")
        old(path)
        started = watch.process_once(self.dir, self.dl, spawn=self.spawn,
                                     log=lambda _m: None)
        self.assertEqual(started, 0)
        self.assertTrue(os.path.exists(path))
        self.assertFalse(self.spawned)

    def test_ignores_subdirectories_and_other_files(self):
        os.makedirs(os.path.join(self.dir, "nested"))
        for name in ("a.txt", "b.pdf"):
            with open(os.path.join(self.dir, name), "w") as fh:
                fh.write("x")
        self.assertEqual(watch.pending_files(self.dir), [])

    def test_fresh_file_waits_one_pass(self):
        raw = mktorrent.build_torrent("w", [(["f.bin"], b"x" * 5000)])
        path = os.path.join(self.dir, "fresh.torrent")
        with open(path, "wb") as fh:
            fh.write(raw)
        # mtime is now: the first pass only records the size
        settled = {}
        started = watch.process_once(self.dir, self.dl, spawn=self.spawn,
                                     log=lambda _m: None, settled=settled)
        self.assertEqual(started, 0)
        started = watch.process_once(self.dir, self.dl, spawn=self.spawn,
                                     log=lambda _m: None, settled=settled)
        self.assertEqual(started, 1)


if __name__ == "__main__":
    unittest.main()
