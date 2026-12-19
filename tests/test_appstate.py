import asyncio
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_os = os
_os.environ.setdefault("TORRENTGUARD_DISABLE_CLAMAV", "1")

from helpers import ExtPeer  # noqa: E402

from torrentguard import appstate as appstate_mod  # noqa: E402
from torrentguard import jobs as jobs_mod  # noqa: E402
from torrentguard import metainfo, mktorrent, paths as paths_mod  # noqa: E402
from torrentguard.appstate import AppState, Phase, Settings, human  # noqa: E402


def build(files, name="demo", piece_length=16384,
          announce="http://127.0.0.1:1/announce"):
    raw = mktorrent.build_torrent(name, files, piece_length=piece_length,
                                  announce=announce)
    payload = b"".join(content for _, content in files)
    return metainfo.parse_torrent(raw), raw, payload


def write_torrent(raw: bytes, tmp: str, name: str = "input.torrent") -> str:
    path = os.path.join(tmp, name)
    with open(path, "wb") as fh:
        fh.write(raw)
    return path


class IsolatedStateDir(unittest.TestCase):
    """Keep job records and resolved torrents inside the test's temp dir."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-app-")
        self._saved = (jobs_mod.STATE_DIR, jobs_mod.JOBS_DIR, jobs_mod.LOGS_DIR)
        jobs_mod.STATE_DIR = os.path.join(self.tmp, "state")
        jobs_mod.JOBS_DIR = os.path.join(jobs_mod.STATE_DIR, "jobs")
        jobs_mod.LOGS_DIR = os.path.join(jobs_mod.STATE_DIR, "logs")
        os.makedirs(jobs_mod.JOBS_DIR, exist_ok=True)
        os.makedirs(jobs_mod.LOGS_DIR, exist_ok=True)

    def tearDown(self):
        jobs_mod.STATE_DIR, jobs_mod.JOBS_DIR, jobs_mod.LOGS_DIR = self._saved


class TestResolve(IsolatedStateDir):
    def test_torrent_rows_and_safe_mode(self):
        meta, raw, _ = build([(["video.mkv"], os.urandom(5000)),
                              (["setup.exe"], b"MZ" + b"x" * 5000),
                              (["notes.txt"], b"hi")])
        state = AppState(Settings(download_dir=self.tmp))
        self.assertTrue(state.resolve(write_torrent(raw, self.tmp)))
        self.assertEqual(state.phase, Phase.SELECTING)
        self.assertEqual(len(state.rows), 3)
        rows = {row.relpath: row for row in state.rows}
        self.assertFalse(rows["demo/setup.exe"].selected)
        self.assertEqual(rows["demo/setup.exe"].badge, "BLOCK")
        self.assertEqual(state.selected_numbers(), [1, 3])
        self.assertEqual(state.danger_selected(), 0)
        self.assertIn("danger=1", state.log_lines[-1])

    def test_missing_file(self):
        state = AppState(Settings(download_dir=self.tmp))
        self.assertFalse(state.resolve(os.path.join(self.tmp, "nope.torrent")))
        self.assertEqual(state.phase, Phase.ERROR)

    def test_bad_magnet(self):
        state = AppState(Settings(download_dir=self.tmp))
        self.assertFalse(state.resolve("magnet:?xt=urn:btih:zzz"))
        self.assertEqual(state.phase, Phase.ERROR)

    def test_magnet_is_accepted_asynchronously(self):
        state = AppState(Settings(download_dir=self.tmp, magnet_timeout=1))
        self.assertTrue(state.resolve(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"))
        self.assertEqual(state.phase, Phase.RESOLVING)

    def test_selection_helpers(self):
        _, raw, _ = build([(["a.mkv"], b"a" * 100), (["b.exe"], b"MZ" + b"x" * 100),
                           (["c.txt"], b"c" * 100)])
        state = AppState(Settings(download_dir=self.tmp))
        state.resolve(write_torrent(raw, self.tmp))
        state.select_all(True)
        self.assertEqual(state.danger_selected(), 1)
        state.select_safe_only()
        self.assertEqual(state.selected_numbers(), [1, 3])
        state.toggle_row(3)
        self.assertEqual(state.selected_numbers(), [1])
        state.select_all(False)
        ok, reason = state.can_start()
        self.assertFalse(ok)
        self.assertIn("no files", reason)

    def test_no_tracker_blocks_start(self):
        _, raw, _ = build([(["a.mkv"], b"a" * 100)], announce=None)
        state = AppState(Settings(download_dir=self.tmp))
        state.resolve(write_torrent(raw, self.tmp))
        ok, reason = state.can_start()
        self.assertFalse(ok)
        self.assertIn("tracker", reason)


class TestMagnetResolve(IsolatedStateDir, unittest.IsolatedAsyncioTestCase):
    async def test_magnet_resolves_to_selection(self):
        payload = os.urandom(30_000)
        meta, raw, _ = build([(["video.mkv"], payload), (["readme.txt"], b"hi")])
        peer = ExtPeer(meta, payload, raw)
        await peer.start()
        try:
            state = AppState(Settings(
                download_dir=self.tmp, magnet_timeout=10,
                magnet_peer_hints=[("127.0.0.1", peer.port)]))
            uri = ("magnet:?xt=urn:btih:" + meta.info_hash_hex +
                   "&dn=demo&tr=http%3A%2F%2F127.0.0.1%3A1%2Fannounce")
            self.assertTrue(state.resolve(uri))
            self.assertEqual(state.phase, Phase.RESOLVING)
            deadline = time.time() + 20
            while time.time() < deadline and state.phase == Phase.RESOLVING:
                await asyncio.sleep(0.05)
            self.assertEqual(state.phase, Phase.SELECTING, state.error)
            self.assertEqual(state.meta.info_hash, meta.info_hash)
            self.assertTrue(os.path.isfile(state.torrent_path))
            reparsed = metainfo.read_torrent_file(state.torrent_path)
            self.assertEqual(reparsed.info_hash, meta.info_hash)
        finally:
            await peer.stop()

    async def test_unresolvable_magnet_errors(self):
        state = AppState(Settings(download_dir=self.tmp, magnet_timeout=1))
        self.assertTrue(state.resolve(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"))
        deadline = time.time() + 15
        while time.time() < deadline and state.phase == Phase.RESOLVING:
            await asyncio.sleep(0.05)
        self.assertEqual(state.phase, Phase.ERROR)
        self.assertIn("no peers", state.error)


class TestStartJobs(IsolatedStateDir):
    def setUp(self):
        super().setUp()
        self.spawned: list[dict] = []
        self._orig_spawn = jobs_mod.spawn
        self._orig_stop = jobs_mod.stop
        self._orig_remove = jobs_mod.remove
        self._orig_list = jobs_mod.list_jobs

        def fake_spawn(argv, **kwargs):
            self.spawned.append({"argv": argv, **kwargs})
            return {"id": "job-test", "kind": kwargs.get("kind", "?"),
                    "label": kwargs.get("label", "")}

        jobs_mod.spawn = fake_spawn
        jobs_mod.stop = lambda job_id: True
        jobs_mod.remove = lambda job_id: True

    def tearDown(self):
        jobs_mod.spawn = self._orig_spawn
        jobs_mod.stop = self._orig_stop
        jobs_mod.remove = self._orig_remove
        jobs_mod.list_jobs = self._orig_list
        super().tearDown()

    def _state_with_torrent(self, files=None):
        files = files or [(["a.mkv"], b"a" * 500), (["b.exe"], b"MZ" + b"b" * 500)]
        _, raw, _ = build(files)
        state = AppState(Settings(download_dir=os.path.join(self.tmp, "dl")))
        state.resolve(write_torrent(raw, self.tmp))
        return state

    def test_start_download_builds_explicit_file_list(self):
        state = self._state_with_torrent()
        state.settings.max_download_kbps = 512
        state.settings.sandbox_downloads = True
        state.settings.scan_after = False
        job_id = state.start_download()
        self.assertEqual(job_id, "job-test")
        self.assertEqual(state.phase, Phase.RUNNING)
        argv = self.spawned[-1]["argv"]
        self.assertIn("download", argv)
        self.assertIn("--files", argv)
        self.assertEqual(argv[argv.index("--files") + 1], "1")
        self.assertEqual(float(argv[argv.index("--max-download") + 1]), 512.0)
        self.assertIn("--isolated", argv)
        self.assertIn("--no-scan", argv)
        self.assertEqual(self.spawned[-1]["kind"], "download")
        self.assertEqual(self.spawned[-1]["extra"]["files"], 1)

    def test_start_download_creates_missing_chosen_folder(self):
        state = self._state_with_torrent()
        folder = os.path.join(self.tmp, "dl")
        self.assertFalse(os.path.exists(folder))
        self.assertTrue(state.start_download())
        self.assertTrue(os.path.isdir(folder))
        argv = self.spawned[-1]["argv"]
        self.assertEqual(argv[argv.index("-d") + 1], folder)

    def test_start_download_falls_back_when_chosen_folder_is_unusable(self):
        chosen = os.path.join(self.tmp, "chosen")
        with open(chosen, "w", encoding="utf-8") as fh:
            fh.write("not a folder")
        fallback = os.path.join(self.tmp, "downloads")
        with mock.patch.object(paths_mod, "default_downloads_dir",
                               return_value=fallback):
            state = AppState(Settings(download_dir=chosen))
            _, raw, _ = build([(["a.mkv"], b"a" * 500)])
            state.resolve(write_torrent(raw, self.tmp))
            self.assertTrue(state.start_download())
        argv = self.spawned[-1]["argv"]
        self.assertEqual(argv[argv.index("-d") + 1], fallback)
        self.assertEqual(self.spawned[-1]["extra"]["download_dir"], fallback)
        self.assertEqual(self.spawned[-1]["extra"]["data_path"],
                         os.path.join(fallback, "demo"))
        self.assertTrue(os.path.isdir(fallback))
        self.assertTrue(any("download folder unavailable" in line
                            for line in state.log_lines))
        self.assertEqual(state.settings.download_dir, chosen)

    def test_share_paths_uses_sandbox_and_limit(self):
        state = AppState(Settings(download_dir=self.tmp, max_upload_kbps=128))
        torrent = write_torrent(b"d4:infode", self.tmp, "s.torrent")
        job = state.share_paths(torrent, self.tmp, listen_port=0,
                                share_bytes=1024 ** 3)
        self.assertEqual(job, "job-test")
        argv = self.spawned[-1]["argv"]
        self.assertIn("seed", argv)
        self.assertIn("--share", argv)
        self.assertIn("--limit", argv)
        self.assertEqual(argv[argv.index("--limit") + 1], "128")
        self.assertIn("--isolated", argv)
        self.assertIn("--share-bytes", argv)

    def test_bad_queued_job_does_not_break_the_queue(self):
        state = AppState(Settings(download_dir=self.tmp))
        original_start = jobs_mod.start_queued
        jobs_mod.start_queued = lambda job_id: (_ for _ in ()).throw(
            ValueError("broken record"))
        jobs_mod.list_jobs = lambda active_only=False: [
            {"id": "qbad", "kind": "download", "status": "queued",
             "started": 1.0}]
        try:
            self.assertEqual(state.process_queue(), 0)
            self.assertTrue(any("failed to start" in line
                                for line in state.log_lines))
        finally:
            jobs_mod.start_queued = original_start
            jobs_mod.list_jobs = self._orig_list

    def test_night_window_queues_instead_of_starting(self):
        state = self._state_with_torrent()
        hour = time.localtime().tm_hour
        state.settings.night = f"{hour}-{hour}"
        self.assertFalse(state.schedule_allows()[0])
        jobs_mod.list_jobs = lambda active_only=False: []
        queued = []
        original = jobs_mod.enqueue

        def fake_enqueue(argv, **kwargs):
            queued.append(argv)
            return {"id": "queued-night", "status": "queued"}

        jobs_mod.enqueue = fake_enqueue
        try:
            job = state.start_download()
            self.assertEqual(job, "queued-night")
            self.assertTrue(queued)
        finally:
            jobs_mod.enqueue = original
            jobs_mod.list_jobs = self._orig_list

    def test_queue_waits_for_the_window(self):
        state = AppState(Settings(download_dir=self.tmp))
        hour = time.localtime().tm_hour
        state.settings.night = f"{hour}-{hour}"
        started = []
        original_start = jobs_mod.start_queued
        jobs_mod.start_queued = lambda job_id: started.append(job_id)
        jobs_mod.list_jobs = lambda active_only=False: [
            {"id": "q1", "kind": "download", "status": "queued",
             "started": 1.0}]
        try:
            self.assertEqual(state.process_queue(), 0)
            self.assertFalse(started)
        finally:
            jobs_mod.start_queued = original_start
            jobs_mod.list_jobs = self._orig_list

    def test_active_download_limit_queues(self):
        state = self._state_with_torrent()
        state.settings.max_active_downloads = 1
        jobs_mod.list_jobs = lambda active_only=False: [
            {"id": "running-1", "kind": "download", "status": "running"}]
        self._orig_enqueue = jobs_mod.enqueue
        queued = []

        def fake_enqueue(argv, **kwargs):
            queued.append(argv)
            return {"id": "queued-1", "status": "queued"}

        jobs_mod.enqueue = fake_enqueue
        try:
            job = state.start_download()
            self.assertEqual(job, "queued-1")
            self.assertTrue(queued)
            self.assertIn("download", queued[-1])
        finally:
            jobs_mod.enqueue = self._orig_enqueue
            jobs_mod.list_jobs = self._orig_list

    def test_scan_after_can_be_chosen_per_download(self):
        state = self._state_with_torrent()
        state.start_download(scan_after=False)
        self.assertIn("--no-scan", self.spawned[-1]["argv"])
        state.phase = Phase.SELECTING
        state.start_download(scan_after=True)
        self.assertNotIn("--no-scan", self.spawned[-1]["argv"])
        self.assertFalse(self.spawned[-2]["extra"]["scan_after"])
        self.assertTrue(self.spawned[-1]["extra"]["scan_after"])

    def test_verify_and_watch_actions_spawn_jobs(self):
        state = self._state_with_torrent()
        verify_id = state.verify_job({
            "source": state.torrent_path,
            "download_dir": self.tmp, "label": "demo"})
        self.assertEqual(verify_id, "job-test")
        self.assertEqual(self.spawned[-1]["kind"], "verify")
        self.assertIn("verify", self.spawned[-1]["argv"])
        watch_id = state.watch_folder()
        self.assertEqual(watch_id, "job-test")
        self.assertEqual(self.spawned[-1]["kind"], "watch")
        self.assertIn("watch", self.spawned[-1]["argv"])

    def test_windows_sharing_skips_bubblewrap(self):
        state = AppState(Settings(download_dir=self.tmp,
                                  sandbox_uploads=True))
        _, raw, _ = build([(["a.mkv"], b"a" * 500)])
        torrent = write_torrent(raw, self.tmp, "win.torrent")
        with mock.patch.object(appstate_mod.os, "name", "nt"):
            state.share_paths(torrent, self.tmp)
        argv = self.spawned[-1]["argv"]
        self.assertNotIn("--isolated", argv)

    def test_scan_folder_spawns_job(self):
        state = AppState(Settings(download_dir=self.tmp))
        job = state.scan_folder()
        self.assertEqual(job, "job-test")
        self.assertEqual(self.spawned[-1]["kind"], "scan")
        self.assertIn("scan", self.spawned[-1]["argv"])

    def test_scan_job_uses_the_torrent_folder(self):
        state = AppState(Settings(download_dir=self.tmp))
        folder = os.path.join(self.tmp, "demo")
        os.makedirs(folder)
        job = state.scan_job({"label": "demo", "download_dir": self.tmp})
        self.assertEqual(job, "job-test")
        argv = self.spawned[-1]["argv"]
        self.assertEqual(argv[argv.index("scan") + 1], folder)

    def test_scan_job_uses_data_path_not_truncated_label(self):
        state = AppState(Settings(download_dir=self.tmp))
        folder = os.path.join(self.tmp, "a-very-long-name-" + "x" * 80)
        os.makedirs(folder)
        state.scan_job({"label": os.path.basename(folder)[:60],
                        "data_path": folder, "download_dir": self.tmp})
        argv = self.spawned[-1]["argv"]
        self.assertEqual(argv[argv.index("scan") + 1], folder)

    def test_scan_job_can_target_a_single_file(self):
        state = AppState(Settings(download_dir=self.tmp))
        path = os.path.join(self.tmp, "movie.mkv")
        with open(path, "wb") as fh:
            fh.write(b"data")
        state.scan_job({"label": "movie.mkv", "data_path": path,
                        "download_dir": self.tmp})
        argv = self.spawned[-1]["argv"]
        self.assertEqual(argv[argv.index("scan") + 1], path)

    def test_share_job_uses_data_path_not_truncated_label(self):
        state = AppState(Settings(download_dir=self.tmp))
        _, raw, _ = build([(["a.mkv"], b"a" * 500)])
        torrent = write_torrent(raw, self.tmp, "share.torrent")
        folder = os.path.join(self.tmp, "a-very-long-name-" + "y" * 80)
        os.makedirs(folder)
        state.share_job({"source": torrent, "label": "y" * 60,
                         "data_path": folder, "download_dir": self.tmp})
        argv = self.spawned[-1]["argv"]
        self.assertEqual(argv[argv.index("--share") + 1], folder)


class TestCleanup(IsolatedStateDir):
    def _job(self, job_id="del1", **extra):
        job = {"id": job_id, "kind": "download", "label": "demo",
               "pid": 1, "started": time.time(), "status": "done",
               "download_dir": self.tmp, "source": "x.torrent"}
        job.update(extra)
        jobs_mod._write(job)
        return job


    def test_duplicate_jobs_match_data_not_just_source(self):
        _, raw, _ = build([(["a.mkv"], b"a" * 500)])
        state = AppState(Settings(download_dir=self.tmp))
        state.resolve(write_torrent(raw, self.tmp))
        target = os.path.join(self.tmp, state.meta.name)
        self._job(job_id="other", source="different.torrent",
                  data_path=target, label=state.meta.name, status="paused")
        self.assertEqual(len(state.duplicate_jobs()), 1)

    def test_resume_prefers_highest_progress_duplicate(self):
        _, raw, _ = build([(["a.mkv"], b"a" * 500)])
        state = AppState(Settings(download_dir=self.tmp))
        state.resolve(write_torrent(raw, self.tmp))
        target = os.path.join(self.tmp, state.meta.name)
        self._job(job_id="zero", data_path=target, label=state.meta.name,
                  status="stopped", percent=0.0, pieces="0/1")
        self._job(job_id="high", data_path=target, label=state.meta.name,
                  status="paused", percent=81.4, pieces="10868/13345")
        best = state.best_resume_job("zero")
        self.assertEqual(best["id"], "high")

    def test_resume_job_selects_the_best_duplicate(self):
        _, raw, _ = build([(["a.mkv"], b"a" * 500)])
        state = AppState(Settings(download_dir=self.tmp))
        state.resolve(write_torrent(raw, self.tmp))
        target = os.path.join(self.tmp, state.meta.name)
        self._job(job_id="zero", data_path=target, label=state.meta.name,
                  status="stopped", percent=0.0, pieces="0/1")
        self._job(job_id="high", data_path=target, label=state.meta.name,
                  status="paused", percent=81.4, pieces="10868/13345")
        calls = []
        def fake_resume(job_id):
            calls.append(job_id)
            return jobs_mod.load(job_id)
        with mock.patch.object(jobs_mod, "resume", fake_resume):
            self.assertTrue(state.resume_job("zero"))
        self.assertEqual(calls, ["high"])
        self.assertEqual(state.selected_job, "high")

    def test_delete_data_removes_folder_and_record(self):
        state = AppState(Settings(download_dir=self.tmp))
        target = os.path.join(self.tmp, "demo")
        os.makedirs(target)
        with open(os.path.join(target, "f.bin"), "w") as fh:
            fh.write("x")
        self._job(data_path=target)
        ok, message = state.delete_data("del1")
        self.assertTrue(ok, message)
        self.assertFalse(os.path.exists(target))
        self.assertIsNone(jobs_mod.load("del1"))

    def test_delete_data_refuses_running_job(self):
        state = AppState(Settings(download_dir=self.tmp))
        self._job(status="running")
        ok, message = state.delete_data("del1")
        self.assertFalse(ok)
        self.assertIn("stop", message)
        self.assertIsNotNone(jobs_mod.load("del1"))

    def test_duplicate_jobs_use_the_same_source(self):
        _, raw, _ = build([(["a.mkv"], b"a" * 500)])
        state = AppState(Settings(download_dir=self.tmp))
        state.resolve(write_torrent(raw, self.tmp))
        self._job(source=state.torrent_path, status="done")
        self.assertEqual(len(state.duplicate_jobs()), 1)

    def test_clear_finished_keeps_paused_and_queued_records(self):
        state = AppState(Settings(download_dir=self.tmp))
        self._job(job_id="paused", status="paused", pid=os.getpid())
        self._job(job_id="queued", status="queued", pid=0)
        self.assertEqual(state.clear_finished(), 0)
        self.assertIsNotNone(jobs_mod.load("paused"))
        self.assertIsNotNone(jobs_mod.load("queued"))
        self._job(job_id="done", status="done", pid=0)
        self.assertEqual(state.clear_finished(), 1)
        self.assertIsNone(jobs_mod.load("done"))

    def test_remove_job_refuses_an_active_record(self):
        state = AppState(Settings(download_dir=self.tmp))
        self._job(job_id="live", status="running", pid=os.getpid())
        self.assertFalse(state.remove_job("live"))
        self.assertIsNotNone(jobs_mod.load("live"))
        self._job(job_id="live", status="stopped", pid=0)
        self.assertTrue(state.remove_job("live"))
        self.assertIsNone(jobs_mod.load("live"))


    def test_download_totals_prefers_verified_bytes(self):
        from torrentguard.appstate import download_totals
        job = {"size": 208 * 1024**3, "downloaded": 484 * 1024**2,
               "verified": 170 * 1024**3, "percent": 81.5}
        verified, total = download_totals(job)
        self.assertEqual(total, 208 * 1024**3)
        self.assertEqual(verified, 170 * 1024**3)

    def test_download_totals_uses_percent_for_legacy_job(self):
        from torrentguard.appstate import download_totals
        job = {"size": 1000, "downloaded": 10, "percent": 80.0,
               "status": "running"}
        verified, total = download_totals(job)
        self.assertEqual((verified, total), (800, 1000))

    def test_download_totals_falls_back_to_session_bytes(self):
        from torrentguard.appstate import download_totals
        job = {"size": 1000, "downloaded": 10, "percent": 0.0}
        self.assertEqual(download_totals(job), (10, 1000))

class TestFrozenRuntime(unittest.TestCase):
    def test_frozen_exe_reenters_through_entry_flags(self):
        from torrentguard import runtime
        import sys
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(sys, "frozen", True, create=True):
            os.environ.pop("TORRENTGUARD_SELF", None)
            self.assertEqual(runtime.command("download", "x"),
                             [sys.executable, "--tg-cli", "download", "x"])
            self.assertEqual(runtime.command("--title", "x", notifier=True),
                             [sys.executable, "--tg-notify", "--title", "x"])


class TestDisplayHelpers(unittest.TestCase):
    def test_human(self):
        self.assertEqual(human(999), "999 B")
        self.assertEqual(human(2048), "2.0 KiB")

    def test_progress_text(self):
        state = AppState(Settings(download_dir=tempfile.mkdtemp()))
        text = state.job_progress_text({
            "status": "running", "percent": 42.0, "rate": 1048576,
            "peers": 3, "downloaded": 1048576, "size": 2097152})
        self.assertIn("42.0%", text)
        self.assertIn("1.0 MiB/s", text)
        self.assertIn("peers 3", text)
        done = state.job_progress_text({"status": "done", "downloaded": 5,
                                        "uploaded": 0})
        self.assertIn("complete", done)


if __name__ == "__main__":
    unittest.main()
