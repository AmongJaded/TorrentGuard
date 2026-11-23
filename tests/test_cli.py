import os
import subprocess
import sys
import tempfile
import unittest

from torrentguard import mktorrent, metainfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def run_cli(*args, env_extra=None, stdin=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    env["TORRENTGUARD_DISABLE_CLAMAV"] = "1"   # keep the CLI tests fast
    if env_extra:
        env.update(env_extra)
    return subprocess.run([sys.executable, "-m", "torrentguard", *args],
                          capture_output=True, text=True, env=env,
                          timeout=180, input=stdin)


class TestCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tg-cli-")
        files = [(["video.mkv"], b"\x1a\x45\xdf\xa3" + b"v" * 5000),
                 (["setup.exe"], b"MZ" + b"e" * 5000),
                 (["notes.txt"], b"hello" * 100)]
        raw = mktorrent.build_torrent("demo", files, piece_length=16384,
                                      announce="http://127.0.0.1:1/announce")
        cls.torrent = os.path.join(cls.tmp, "demo.torrent")
        with open(cls.torrent, "wb") as fh:
            fh.write(raw)
        cls.meta = metainfo.parse_torrent(raw)

    def test_help(self):
        result = run_cli("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("download", result.stdout)
        self.assertIn("download-only", result.stdout)

    def test_info_shows_risk_and_blocks_exe(self):
        result = run_cli("info", self.torrent)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("demo", result.stdout)
        self.assertIn("BLOCK", result.stdout)
        self.assertIn("SAFE MODE", result.stdout)
        self.assertIn("danger=1", result.stdout)

    def test_dry_run_does_not_download(self):
        out = os.path.join(self.tmp, "dry")
        result = run_cli("download", self.torrent, "-d", out, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.exists(out) and os.listdir(out))

    def test_magnet_is_refused_with_helpful_message(self):
        result = run_cli("download",
                         "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(result.returncode, 1)
        self.assertIn("magnet", result.stderr.lower())
        self.assertIn(".torrent", result.stderr)

    def test_missing_file(self):
        result = run_cli("info", os.path.join(self.tmp, "nope.torrent"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("no such file", result.stderr)

    def test_scan_quarantines_and_exits_2(self):
        folder = tempfile.mkdtemp(prefix="tg-cli-scan-")
        with open(os.path.join(folder, "evil.exe"), "wb") as fh:
            fh.write(b"MZ" + b"\x00" * 200)
        with open(os.path.join(folder, "good.txt"), "w") as fh:
            fh.write("hi")
        result = run_cli("scan", folder)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(os.path.join(folder, "evil.exe")))
        self.assertTrue(os.path.exists(os.path.join(folder, "good.txt")))
        self.assertIn("quarantined", result.stdout.lower())

    def test_require_vpn_refuses_without_vpn(self):
        from torrentguard import netshield
        try:
            if netshield.vpn_candidates(include_mesh=False):
                self.skipTest("a real VPN interface is up on this machine")
        except netshield.InterfaceError:
            self.skipTest("cannot enumerate interfaces")
        result = run_cli("download", self.torrent, "-d",
                         os.path.join(self.tmp, "vpn"), "--require-vpn", "--yes")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("no anonymity VPN", result.stdout)

    def test_doctor(self):
        result = run_cli("doctor")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no listener", result.stdout)
        self.assertIn("upload capability", result.stdout)

    def test_audit(self):
        result = run_cli("audit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no inbound port open", result.stdout)
        self.assertIn("listening sockets", result.stdout)

    def test_create_roundtrip(self):
        src = os.path.join(self.tmp, "payload.bin")
        with open(src, "wb") as fh:
            fh.write(os.urandom(50000))
        out = os.path.join(self.tmp, "made.torrent")
        result = run_cli("create", src, "-o", out)
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = metainfo.read_torrent_file(out)
        self.assertEqual(meta.total_length, 50000)
        self.assertEqual(meta.files[0].path[-1], "payload.bin")

    def test_nothing_selected_is_refused(self):
        # a torrent with only executables: safe mode leaves nothing to fetch
        raw = mktorrent.build_torrent("virus.exe", [(["virus.exe"], b"MZ" + b"x" * 4000)],
                                      piece_length=16384,
                                      announce="http://127.0.0.1:1/announce")
        path = os.path.join(self.tmp, "onlybad.torrent")
        with open(path, "wb") as fh:
            fh.write(raw)
        result = run_cli("download", path, "-d", os.path.join(self.tmp, "x"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("nothing selected", result.stdout)


if __name__ == "__main__":
    unittest.main()
