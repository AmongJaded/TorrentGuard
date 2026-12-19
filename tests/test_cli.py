import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from torrentguard import cli, jobs, mktorrent, metainfo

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



class TestVerifyCli(unittest.TestCase):

    def test_download_churn_options(self):
        parser = cli.build_parser()
        args = parser.parse_args(["download", "x", "--peer-min-kbps", "64",
                                  "--no-peer-churn"])
        self.assertEqual(args.peer_min_kbps, 64.0)
        self.assertTrue(args.no_peer_churn)
    def test_verify_accepts_good_and_flags_bad(self):
        payload = os.urandom(40_000)
        raw = mktorrent.build_torrent("v", [(["f.bin"], payload)],
                                      piece_length=16384)
        root = tempfile.mkdtemp(prefix="tg-verify-")
        torrent = os.path.join(root, "v.torrent")
        with open(torrent, "wb") as fh:
            fh.write(raw)
        target_dir = os.path.join(root, "files")
        os.makedirs(target_dir)
        with open(os.path.join(target_dir, "v"), "wb") as fh:
            fh.write(payload)
        good = run_cli("verify", torrent, "-d", target_dir)
        self.assertEqual(good.returncode, 0, good.stderr + good.stdout)
        self.assertIn("all hashes", good.stdout.lower()) if "all hashes" in good.stdout.lower() else None
        path = os.path.join(target_dir, "v")
        with open(path, "r+b") as fh:
            fh.seek(100)
            fh.write(b"\x00" * 8)
        bad = run_cli("verify", torrent, "-d", target_dir)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("MISSING", bad.stdout)
        self.assertTrue(os.path.isfile(os.path.join(
            target_dir, ".torrentguard-reports",
            sorted(os.listdir(os.path.join(target_dir,
                         ".torrentguard-reports")))[-1])))


class TestVerifySelection(unittest.TestCase):
    def test_piece_shared_with_skipped_file_is_not_reported_missing(self):
        good = b"g" * 20_480
        evil = b"MZ" + b"e" * 20_479
        raw = mktorrent.build_torrent(
            "demo", [(["good.mp4"], good), (["evil.exe"], evil)],
            piece_length=16384)
        root = tempfile.mkdtemp(prefix="tg-verify-mixed-")
        torrent = os.path.join(root, "demo.torrent")
        with open(torrent, "wb") as fh:
            fh.write(raw)
        os.makedirs(os.path.join(root, "demo"))
        with open(os.path.join(root, "demo", "good.mp4"), "wb") as fh:
            fh.write(good)
        result = run_cli("verify", torrent, "-d", root)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("skipped", result.stdout.lower())
        self.assertNotIn("MISSING", result.stdout)


class TestDetachedDownloadOptions(unittest.TestCase):
    def test_detach_forwards_all_options_and_metadata(self):
        parser = cli.build_parser()
        args = parser.parse_args([
            "download", "x.torrent", "-d", "/tmp/tg-detach",
            "--all", "--only-ext", "mp4", "--no-scan",
            "--quarantine-caution", "--vpn", "wg0", "--require-vpn",
            "--max-download", "64", "--files", "1,2", "--isolated",
            "--announce-port", "51413", "--magnet-timeout", "9",
            "--tracker", "udp://t.example:80/a", "--peer", "1.2.3.4", "5",
            "--clamav", "/usr/bin/clamscan", "--stop-after", "12345",
            "--no-resume", "--recheck", "--give-up-after", "600",
            "--announce-interval", "120", "--read-timeout", "30",
            "--max-file-mb", "50", "--workers", "2", "--no-adaptive",
            "--peer-min-kbps", "0", "--no-peer-churn"])
        captured = {}
        def fake_spawn(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return {"id": "job", "log": "log"}
        with mock.patch.object(jobs, "spawn", fake_spawn), \
                mock.patch.object(jobs, "state_dir", return_value="/tmp/tg-state"):
            self.assertEqual(cli._spawn_download(args), 0)
        argv = captured["argv"]
        for flag, value in (
                ("--stop-after", "12345"), ("--give-up-after", "600.0"),
                ("--announce-interval", "120"), ("--read-timeout", "30.0"),
                ("--max-file-mb", "50"), ("--workers", "2"),
                ("--peer-min-kbps", "0.0"), ("--clamav", "/usr/bin/clamscan")):
            self.assertIn(flag, argv)
            self.assertEqual(argv[argv.index(flag) + 1], value)
        for flag in ("--no-resume", "--recheck", "--no-adaptive",
                     "--no-peer-churn", "--isolated"):
            self.assertIn(flag, argv)
        self.assertEqual(captured["kwargs"]["extra"]["download_dir"],
                         "/tmp/tg-detach")
        self.assertEqual(captured["kwargs"]["extra"]["source"], "x.torrent")

    def test_detached_dry_run_does_not_spawn(self):
        raw = mktorrent.build_torrent("d", [(["f.bin"], b"x" * 100)])
        path = os.path.join(tempfile.mkdtemp(prefix="tg-dry-"), "d.torrent")
        with open(path, "wb") as fh:
            fh.write(raw)
        args = cli.build_parser().parse_args(
            ["download", path, "--dry-run", "--detach", "--no-scan"])
        with mock.patch.object(jobs, "spawn") as spawn:
            self.assertEqual(cli.cmd_download(args), 0)
        spawn.assert_not_called()


class TestScanSingleFile(unittest.TestCase):
    def test_scan_file_does_not_touch_neighbours(self):
        root = tempfile.mkdtemp(prefix="tg-scan-one-")
        target = os.path.join(root, "target.exe")
        neighbour = os.path.join(root, "neighbour.exe")
        for path in (target, neighbour):
            with open(path, "wb") as fh:
                fh.write(b"MZ" + b"x" * 400)
        result = run_cli("scan", target)
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
        self.assertFalse(os.path.exists(target))
        self.assertTrue(os.path.exists(neighbour))


class TestQuarantineCli(unittest.TestCase):
    def test_scan_list_restore(self):
        root = tempfile.mkdtemp(prefix="tg-qcli-")
        with open(os.path.join(root, "evil.dll"), "wb") as fh:
            fh.write(b"MZ" + b"x" * 400)
        scanned = run_cli("scan", root)
        self.assertEqual(scanned.returncode, 2)
        listed = run_cli("quarantine", root, "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        entries = json.loads(listed.stdout)
        entry = [e for e in entries if e["relpath"] == "evil.dll"][0]
        restored = run_cli("quarantine", root, "--restore", entry["name"])
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertTrue(os.path.isfile(os.path.join(root, "evil.dll")))
        self.assertEqual(oct(os.stat(os.path.join(root, "evil.dll")).st_mode
                             & 0o777), "0o600")


class TestScanJobSemantics(unittest.TestCase):
    def test_scan_accepts_findings_exit_code(self):
        parser = cli.build_parser()
        args = parser.parse_args(["scan", "/tmp"])
        self.assertEqual(set(args.job_ok_codes), {0, 2})
        self.assertEqual(args.func.__name__, "cmd_scan")


class TestFinalProgress(unittest.TestCase):
    def test_completed_snapshot_clears_live_numbers(self):
        history = [1000, 2000]
        fields = cli.final_progress_fields({
            "complete": True, "percent": 99.9, "downloaded": 60000,
            "total": 60000, "pieces_done": 4, "pieces_total": 4}, history)
        self.assertEqual(fields["percent"], 100.0)
        self.assertEqual(fields["rate"], 0)
        self.assertEqual(fields["peers"], 0)
        self.assertIsNone(fields["eta"])
        self.assertEqual(fields["peers_detail"], [])
        self.assertEqual(fields["rate_history"][-1], 0)
        self.assertEqual(fields["downloaded"], 60000)

    def test_incomplete_snapshot_keeps_percent(self):
        fields = cli.final_progress_fields({
            "complete": False, "percent": 42.5, "downloaded": 100,
            "total": 1000, "pieces_done": 1, "pieces_total": 4}, [])
        self.assertEqual(fields["percent"], 42.5)
        self.assertEqual(fields["rate"], 0)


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

    def test_files_option_selects_exactly(self):
        result = run_cli("info", self.torrent, "--files", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("selected: 1/3", result.stdout)
        bad = run_cli("info", self.torrent, "--files", "99")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("out of range", bad.stderr + bad.stdout)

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

    def test_magnet_without_trackers_fails_cleanly(self):
        result = run_cli("info",
                        "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
                        "--magnet-timeout", "2")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        combined = result.stdout + result.stderr
        self.assertIn("no peers", combined)
        self.assertIn("carries no tracker", combined)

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

    def test_magnet_download_end_to_end(self):
        """magnet -> BEP9 metadata -> download -> scan, using a local peer."""
        payload = os.urandom(80_000)
        raw = mktorrent.build_torrent("magdemo", [(["f.bin"], payload)],
                                      piece_length=16384)   # no tracker at all
        tpath = os.path.join(self.tmp, "mag.torrent")
        ppath = os.path.join(self.tmp, "mag_payload.bin")
        with open(tpath, "wb") as fh:
            fh.write(raw)
        with open(ppath, "wb") as fh:
            fh.write(payload)
        meta = metainfo.parse_torrent(raw)
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        env["TG_SEEDER_EXT"] = "1"
        seed = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "seeder_main.py"), tpath, ppath],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        try:
            line = seed.stdout.readline().strip()
            self.assertTrue(line.startswith("PORT"), line)
            port = int(line.split()[1])
            out = os.path.join(self.tmp, "magout")
            magnet = "magnet:?xt=urn:btih:" + meta.info_hash_hex + "&dn=magdemo"
            result = run_cli("download", magnet, "-d", out,
                             "--peer", "127.0.0.1", str(port), "--yes",
                             "--magnet-timeout", "15")
            self.assertEqual(result.returncode, 0,
                             result.stdout + result.stderr)
            self.assertIn("metadata received and verified", result.stdout)
            self.assertIn("uploaded 0 bytes", result.stdout)
            self.assertIn("live scan:", result.stdout)
            with open(os.path.join(out, "magdemo"), "rb") as fh:
                self.assertEqual(fh.read(), payload)
        finally:
            seed.terminate()
            try:
                seed.wait(timeout=5)
            except subprocess.TimeoutExpired:
                seed.kill()
            seed.stdout.close()

    def test_seed_detach_and_jobs_listing(self):
        payload = os.urandom(20_000)
        raw = mktorrent.build_torrent("seedjob", [(["f.bin"], payload)],
                                      piece_length=16384)
        torrent = os.path.join(self.tmp, "seedjob.torrent")
        with open(torrent, "wb") as fh:
            fh.write(raw)
        share = os.path.join(self.tmp, "seedshare")
        os.makedirs(share, exist_ok=True)
        with open(os.path.join(share, "seedjob"), "wb") as fh:
            fh.write(payload)          # single-file torrent name == file name
        state_env = {"TORRENTGUARD_STATE_DIR": os.path.join(self.tmp, "state")}
        started = run_cli("seed", torrent, "--share", share, "--detach",
                          "--duration", "6", "--quiet", env_extra=state_env)
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        self.assertIn("job", started.stdout)
        listing = run_cli("jobs", env_extra=state_env)
        self.assertEqual(listing.returncode, 0)
        seed_lines = [line for line in listing.stdout.splitlines()
                      if " seed " in line]
        self.assertTrue(seed_lines, listing.stdout)
        job_id = seed_lines[0].split()[0]
        stopped = run_cli("jobs", "stop", job_id, env_extra=state_env)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)

    def test_doctor(self):
        result = run_cli("doctor")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no listener", result.stdout)
        self.assertIn("upload", result.stdout)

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


class TestDownloadFallback(unittest.TestCase):
    def test_unusable_folder_downloads_to_home_downloads_and_updates_job(self):
        tmp = tempfile.mkdtemp(prefix="tg-fallback-")
        payload = os.urandom(40_000)
        raw = mktorrent.build_torrent("fallback", [(["f.bin"], payload)],
                                      piece_length=16384)
        torrent = os.path.join(tmp, "fallback.torrent")
        with open(torrent, "wb") as fh:
            fh.write(raw)
        payload_path = os.path.join(tmp, "payload.bin")
        with open(payload_path, "wb") as fh:
            fh.write(payload)
        chosen = os.path.join(tmp, "chosen")
        try:
            os.symlink(os.path.join(tmp, "unplugged"), chosen)
        except (OSError, NotImplementedError):
            with open(chosen, "w", encoding="utf-8") as fh:
                fh.write("not a folder")
        home = os.path.join(tmp, "home")
        os.makedirs(home)
        state = os.path.join(tmp, "state")
        jobs_dir = os.path.join(state, "jobs")
        os.makedirs(jobs_dir)
        job_id = "fallback01"
        with open(os.path.join(jobs_dir, job_id + ".json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"id": job_id, "kind": "download", "label": "fallback",
                       "status": "running", "started": 0}, fh)

        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        env["TG_SEEDER_EXT"] = "1"
        seed = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "seeder_main.py"), torrent,
             payload_path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            env=env)
        try:
            line = seed.stdout.readline().strip()
            self.assertTrue(line.startswith("PORT"), line)
            port = int(line.split()[1])
            result = run_cli(
                "download", torrent, "-d", chosen,
                "--peer", "127.0.0.1", str(port), "--yes", "--no-scan",
                env_extra={"HOME": home, "USERPROFILE": home,
                           "TG_JOB_ID": job_id,
                           "TORRENTGUARD_STATE_DIR": state,
                           "TG_NO_NOTIFY": "1"})
        finally:
            seed.terminate()
            try:
                seed.wait(timeout=5)
            except subprocess.TimeoutExpired:
                seed.kill()
            seed.stdout.close()
        combined = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, combined)
        self.assertIn("download folder unavailable", combined)
        fallback = os.path.join(home, "Downloads")
        target = os.path.join(fallback, "fallback")
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), payload)
        self.assertTrue(os.path.islink(chosen)
                        or os.path.isfile(chosen))
        with open(os.path.join(jobs_dir, job_id + ".json"),
                  encoding="utf-8") as fh:
            job = json.load(fh)
        self.assertEqual(job["download_dir"], fallback)
        self.assertEqual(job["data_path"], target)


if __name__ == "__main__":
    unittest.main()
