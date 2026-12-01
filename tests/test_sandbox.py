import asyncio
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import BasePeer
from torrentguard import metainfo, mktorrent

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard.ratelimit import TokenBucket, kbps_to_bps
from torrentguard.sandbox import SANDBOX_SHARE, build_bwrap_argv, bwrap_available


class TestRateLimiter(unittest.IsolatedAsyncioTestCase):
    async def test_unlimited_returns_immediately(self):
        bucket = TokenBucket(0)
        started = time.monotonic()
        await bucket.consume(10 * 1024 * 1024)
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertFalse(bucket.enabled)

    async def test_rate_is_enforced(self):
        bucket = TokenBucket(64 * 1024)
        started = time.monotonic()
        await bucket.consume(128 * 1024)          # 64 KiB burst + 1 s
        elapsed = time.monotonic() - started
        self.assertGreater(elapsed, 0.7)
        self.assertLess(elapsed, 4.0)

    def test_kbps_conversion(self):
        self.assertEqual(kbps_to_bps(0), 0)
        self.assertEqual(kbps_to_bps(512), 512 * 1024)
        self.assertEqual(kbps_to_bps("64"), 64 * 1024)


@unittest.skipUnless(bwrap_available(), "bubblewrap not installed")
class TestSandbox(unittest.TestCase):
    def setUp(self):
        self.share = tempfile.mkdtemp(prefix="tg-sbx-share-")
        with open(os.path.join(self.share, "data.txt"), "w") as fh:
            fh.write("shared\n")
        self.repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.canary = os.path.join(os.path.expanduser("~"), ".tg_sandbox_canary")
        with open(self.canary, "w") as fh:
            fh.write("secret\n")

    def tearDown(self):
        try:
            os.unlink(self.canary)
        except OSError:
            pass

    def _run(self, cmd, rw_dir=None):
        argv = build_bwrap_argv(self.share, self.repo, cmd, rw_dir=rw_dir)
        return subprocess.run(argv, capture_output=True, text=True, timeout=60)

    def test_share_is_visible(self):
        result = self._run(["/usr/bin/ls", "-1", SANDBOX_SHARE])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("data.txt", result.stdout)

    def test_home_is_hidden(self):
        result = self._run(["/usr/bin/ls", "-1", "/home"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("deck", result.stdout)
        self.assertEqual(result.stdout.strip(), "")

    def test_file_outside_share_is_unreadable(self):
        result = self._run(["/usr/bin/cat", self.canary])
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("secret", result.stdout)

    def test_application_code_is_importable(self):
        result = self._run([
            "/usr/bin/python3", "-c",
            "import sys; sys.path.insert(0, '/opt/torrentguard'); "
            "import torrentguard.metainfo; print('ok')"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_writable_state_dir_is_optional(self):
        state = tempfile.mkdtemp(prefix="tg-sbx-state-")
        target = os.path.join(state, "status.json")
        result = self._run(["/usr/bin/python3", "-c",
                            f"open({target!r}, 'w').write('x'); print('wrote')"],
                           rw_dir=state)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(target))

    def test_missing_share_rejected(self):
        with self.assertRaises(ValueError):
            build_bwrap_argv("/nonexistent/share", self.repo, ["/bin/true"])


if __name__ == "__main__":
    unittest.main()


class TestSandboxedDownload(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(bwrap_available(), "bubblewrap not installed")
    async def test_isolated_download_writes_the_file(self):
        payload = os.urandom(40_000)
        raw = mktorrent.build_torrent("iso", [(["f.bin"], payload)],
                                      piece_length=16384)
        meta = metainfo.parse_torrent(raw)
        tmp = tempfile.mkdtemp(prefix="tg-sbx-dl-")
        torrent = os.path.join(tmp, "iso.torrent")
        with open(torrent, "wb") as fh:
            fh.write(raw)
        download_dir = os.path.join(tmp, "dl")
        os.makedirs(download_dir, exist_ok=True)
        seeder = BasePeer(meta, payload)
        await seeder.start()
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ)
        env["PYTHONPATH"] = repo
        env["TORRENTGUARD_DISABLE_CLAMAV"] = "1"
        # The sandbox deliberately exposes only /usr.  A test runner living in
        # a virtualenv under $HOME is invisible there; use the system Python
        # that the real launcher uses.
        python = sys.executable
        if not python.startswith("/usr/") and os.path.exists("/usr/bin/python3"):
            python = "/usr/bin/python3"
        cmd = [python, "-m", "torrentguard", "download", torrent,
               "-d", download_dir, "--peer", "127.0.0.1", str(seeder.port),
               "--isolated", "--yes", "--quiet", "--no-scan"]
        proc = await asyncio.create_subprocess_exec(
            *cmd, env=env, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
        try:
            out = await asyncio.wait_for(proc.communicate(), timeout=120)
        finally:
            await seeder.stop()
        self.assertEqual(proc.returncode, 0, out[0].decode("utf-8", "replace")[-800:])
        with open(meta.files[0].local_path(download_dir), "rb") as fh:
            self.assertEqual(fh.read(), payload)
