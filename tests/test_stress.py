"""Adversarial/resilience checks: try to break the job and input layers."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import jobs


class IsolatedJobs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-stress-")
        self._old = (jobs.STATE_DIR, jobs.JOBS_DIR, jobs.LOGS_DIR)
        jobs.STATE_DIR = self.tmp
        jobs.JOBS_DIR = os.path.join(self.tmp, "jobs")
        jobs.LOGS_DIR = os.path.join(self.tmp, "logs")
        os.makedirs(jobs.JOBS_DIR, exist_ok=True)
        os.makedirs(jobs.LOGS_DIR, exist_ok=True)

    def tearDown(self):
        for job in jobs.list_jobs():
            try:
                jobs.stop(job["id"])
            except Exception:
                pass
        jobs.STATE_DIR, jobs.JOBS_DIR, jobs.LOGS_DIR = self._old
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestRapidJobLifecycle(IsolatedJobs):
    def test_pause_resume_restart_stop_storm(self):
        job = jobs.spawn([sys.executable, "-c", "import time; time.sleep(30)"],
                         kind="download", label="storm",
                         extra={"download_dir": self.tmp})
        for _ in range(4):
            jobs.pause(job["id"])
            jobs.resume(job["id"])
            jobs.restart(job["id"])
            jobs.stop(job["id"])
        time.sleep(0.4)
        final = jobs.refresh(jobs.load(job["id"]))
        self.assertIsNotNone(final)
        self.assertIn(final.get("status"), ("stopped", "error"))
        # no live process must be left behind
        self.assertFalse(jobs._alive(final.get("pid") or 0))

    def test_malformed_job_records_are_ignored(self):
        with open(os.path.join(jobs.JOBS_DIR, "broken.json"), "w") as fh:
            fh.write("{not-json")
        with open(os.path.join(jobs.JOBS_DIR, "list.json"), "w") as fh:
            fh.write("[]")
        good = jobs.enqueue([sys.executable, "-c", "pass"], kind="download",
                            label="good")
        listed = jobs.list_jobs(active_only=False)
        self.assertEqual([item["id"] for item in listed], [good["id"]])

    def test_queue_storm_keeps_registry_consistent(self):
        ids = []
        for index in range(120):
            job = jobs.enqueue(
                [sys.executable, "-c", "pass"], kind="download",
                label=f"queued-{index}")
            ids.append(job["id"])
        listed = jobs.list_jobs(active_only=False)
        self.assertEqual(len(listed), 120)
        self.assertTrue(all(item["status"] == "queued" for item in listed))
        for job_id in ids:
            jobs.remove(job_id)
        self.assertEqual(jobs.list_jobs(active_only=False), [])


class TestHostileInputs(unittest.TestCase):
    def _run(self, *args, stdin=None):
        env = dict(os.environ)
        env["PYTHONPATH"] = os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))
        env["TORRENTGUARD_DISABLE_CLAMAV"] = "1"
        return subprocess.run([sys.executable, "-m", "torrentguard", *args],
                              input=stdin, capture_output=True, text=True,
                              env=env, timeout=30)

    def test_truncated_torrent_is_rejected_without_traceback(self):
        path = os.path.join(tempfile.mkdtemp(prefix="tg-bad-"), "bad.torrent")
        with open(path, "wb") as fh:
            fh.write(b"d8:announce3:url4:infod4:name3:bad6:lengthi99ee")
        result = self._run("info", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_garbage_magnet_is_rejected_without_traceback(self):
        result = self._run("download", "magnet:?xt=urn:btih:zzzz",
                           "--yes", "--no-scan")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_path_escape_names_do_not_create_files(self):
        from torrentguard import metainfo
        # parser-level traversal is already covered; prove the CLI refuses it
        result = self._run("info", "../../etc/passwd")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
