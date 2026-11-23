import os
import subprocess
import sys
import tempfile
import time
import unittest

from torrentguard import mktorrent, metainfo
from torrentguard.appstate import AppState, Settings, Phase, human
from torrentguard.signatures import Risk

import os as _os
_os.environ.setdefault("TORRENTGUARD_DISABLE_CLAMAV", "1")

HERE = os.path.dirname(os.path.abspath(__file__))
TG_ROOT = os.path.dirname(HERE)


def build(files, name="demo", piece_length=16384,
          announce="http://127.0.0.1:1/announce"):
    raw = mktorrent.build_torrent(name, files, piece_length=piece_length,
                                  announce=announce)
    return metainfo.parse_torrent(raw), raw


class SeederProcess:
    def __init__(self, torrent_bytes: bytes, payload: bytes, tmp: str):
        self.torrent_path = os.path.join(tmp, "input.torrent")
        self.payload_path = os.path.join(tmp, "payload.bin")
        with open(self.torrent_path, "wb") as fh:
            fh.write(torrent_bytes)
        with open(self.payload_path, "wb") as fh:
            fh.write(payload)
        self.proc = None
        self.port = 0

    def start(self) -> int:
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "seeder_main.py"),
             self.torrent_path, self.payload_path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        line = self.proc.stdout.readline().strip()
        if not line.startswith("PORT"):
            raise RuntimeError(f"seeder failed to start: {line!r}")
        self.port = int(line.split()[1])
        return self.port

    def stop(self) -> None:
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class TestPreflight(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-app-")
        self.state = AppState(Settings(download_dir=os.path.join(self.tmp, "out")))

    def test_open_shows_rows_and_blocks_danger(self):
        meta, raw = build([(["movie.mp4"], b"x" * 5000),
                           (["setup.exe"], b"MZ" + b"y" * 5000),
                           (["notes.txt"], b"hello" * 100)])
        path = os.path.join(self.tmp, "a.torrent")
        with open(path, "wb") as fh:
            fh.write(raw)
        self.assertTrue(self.state.open_torrent(path))
        self.assertEqual(self.state.phase, Phase.PREFLIGHT)
        self.assertEqual(len(self.state.rows), 3)
        by_name = {r.relpath: r for r in self.state.rows}
        self.assertFalse(by_name["demo/setup.exe"].selected)
        self.assertTrue(by_name["demo/movie.mp4"].selected)
        self.assertEqual(by_name["demo/setup.exe"].badge, "BLOCK")
        self.assertEqual(self.state.blocked_count(), 1)
        self.assertEqual(self.state.selected_files(), 2)
        self.assertIn("danger=1", self.state.summary_text())

    def test_toggle_and_select_all(self):
        meta, raw = build([(["a.txt"], b"a" * 100), (["b.txt"], b"b" * 100)])
        path = os.path.join(self.tmp, "b.torrent")
        with open(path, "wb") as fh:
            fh.write(raw)
        self.state.open_torrent(path)
        self.state.toggle_row(0)
        self.assertFalse(self.state.rows[0].selected)
        self.state.select_all(True)
        self.assertTrue(all(r.selected for r in self.state.rows))
        self.state.select_all(False)
        ok, reason = self.state.can_start()
        self.assertFalse(ok)
        self.assertIn("no files", reason)

    def test_no_tracker_blocks_start(self):
        meta, raw = build([(["a.txt"], b"a" * 500)], announce=None)
        path = os.path.join(self.tmp, "c.torrent")
        with open(path, "wb") as fh:
            fh.write(raw)
        self.state.open_torrent(path)
        ok, reason = self.state.can_start()
        self.assertFalse(ok)
        self.assertIn("tracker", reason)

    def test_magnet_rejected_clearly(self):
        ok = self.state.open_torrent(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567")
        self.assertFalse(ok)
        self.assertIn("Magnet", self.state.error)

    def test_bad_file(self):
        path = os.path.join(self.tmp, "junk.torrent")
        with open(path, "wb") as fh:
            fh.write(b"<html>not a torrent</html>")
        self.assertFalse(self.state.open_torrent(path))
        self.assertEqual(self.state.phase, Phase.ERROR)

    def test_clear_resets(self):
        meta, raw = build([(["a.txt"], b"a" * 500)])
        path = os.path.join(self.tmp, "d.torrent")
        with open(path, "wb") as fh:
            fh.write(raw)
        self.state.open_torrent(path)
        self.state.clear()
        self.assertEqual(self.state.phase, Phase.IDLE)
        self.assertEqual(self.state.rows, [])
        self.assertIsNone(self.state.meta)

    def test_badges(self):
        labels = dict(self.state.badges())
        self.assertTrue(labels["no upload"])
        self.assertIn("hash-verified", labels)
        self.assertTrue(labels["no open port"])

    def test_human(self):
        self.assertEqual(human(999), "999 B")
        self.assertEqual(human(2048), "2.0 KiB")
        self.assertIn("GiB", human(5 * 1024 ** 3))


class TestEndToEnd(unittest.IsolatedAsyncioTestCase):
    """Preflight -> download -> scan -> quarantine, through AppState."""

    def test_full_cycle_with_disguised_executable(self):
        tmp = tempfile.mkdtemp(prefix="tg-e2e-")
        good = b"\x1a\x45\xdf\xa3" + os.urandom(9000)          # real matroska
        disguised = b"\x7fELF\x02\x01\x01" + os.urandom(9000)  # claims .mp4
        files = [(["video.mkv"], good), (["movie.mp4"], disguised),
                 (["readme.txt"], b"hello world\n")]
        meta, raw = build(files)
        payload = b"".join(content for _, content in files)
        seeder = SeederProcess(raw, payload, tmp)
        port = seeder.start()
        try:
            out = os.path.join(tmp, "out")
            state = AppState(Settings(
                download_dir=out, peer_hints=[("127.0.0.1", port)],
                no_peers_timeout=10, scan_after=True, safe_mode=True))
            path = os.path.join(tmp, "input2.torrent")
            with open(path, "wb") as fh:
                fh.write(raw)
            self.assertTrue(state.open_torrent(path))
            ok, reason = state.can_start()
            self.assertTrue(ok, reason)
            self.assertTrue(state.start())
            deadline = time.time() + 45
            while time.time() < deadline and state.phase in (
                    Phase.DOWNLOADING, Phase.SCANNING):
                time.sleep(0.15)
            self.assertEqual(state.phase, Phase.DONE, state.error)
            snap = state.snapshot
            self.assertEqual(snap["uploaded"], 0)
            self.assertTrue(snap["complete"])
            self.assertEqual(snap["requests_ignored"], 0)
            # real media kept
            mkv = meta.files[0].local_path(out)
            self.assertTrue(os.path.exists(mkv))
            with open(mkv, "rb") as fh:
                self.assertEqual(fh.read(), good)
            # disguised executable quarantined, not left in place
            mp4 = meta.files[1].local_path(out)
            self.assertFalse(os.path.exists(mp4))
            self.assertIsNotNone(state.scan_report)
            dangerous = {v.relpath for v in state.scan_report.dangerous}
            self.assertIn("demo/movie.mp4", dangerous)
            quarantined = os.listdir(os.path.join(out, ".torrentguard-quarantine"))
            self.assertTrue(any("movie.mp4" in n for n in quarantined), quarantined)
            # no exec bits anywhere kept
            self.assertEqual(os.stat(mkv).st_mode & 0o111, 0)
        finally:
            seeder.stop()

    def test_scan_existing_folder(self):
        tmp = tempfile.mkdtemp(prefix="tg-e2e-scan-")
        with open(os.path.join(tmp, "evil.exe"), "wb") as fh:
            fh.write(b"MZ" + b"\x00" * 100)
        with open(os.path.join(tmp, "ok.txt"), "w") as fh:
            fh.write("hello")
        state = AppState(Settings(download_dir=tmp))
        state.scan_existing()
        self.assertEqual(state.phase, Phase.DONE)
        self.assertFalse(os.path.exists(os.path.join(tmp, "evil.exe")))
        self.assertTrue(os.path.exists(os.path.join(tmp, "ok.txt")))


if __name__ == "__main__":
    unittest.main()
