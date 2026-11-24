import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import jobs


def state_of(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return fh.read().rsplit(b")", 1)[1].strip().split()[0].decode()
    except OSError:
        return "gone"


class TestJobControl(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-control-")
        self._saved = (jobs.STATE_DIR, jobs.JOBS_DIR, jobs.LOGS_DIR)
        jobs.STATE_DIR = self.tmp
        jobs.JOBS_DIR = os.path.join(self.tmp, "jobs")
        jobs.LOGS_DIR = os.path.join(self.tmp, "logs")
        os.makedirs(jobs.JOBS_DIR, exist_ok=True)
        os.makedirs(jobs.LOGS_DIR, exist_ok=True)
        self.ids: list[str] = []

    def tearDown(self):
        for job_id in self.ids:
            jobs.stop(job_id)
        jobs.STATE_DIR, jobs.JOBS_DIR, jobs.LOGS_DIR = self._saved

    def sleeper(self, seconds=30):
        job = jobs.spawn([sys.executable, "-c",
                          f"import time;time.sleep({seconds})"],
                         kind="scan", label="sleeper")
        self.ids.append(job["id"])
        return job

    def test_pause_freezes_and_resume_continues(self):
        job = self.sleeper()
        self.assertTrue(jobs.pause(job["id"]))
        self.assertEqual(jobs.load(job["id"])["status"], "paused")
        self.assertEqual(state_of(job["pid"]), "T")
        resumed = jobs.resume(job["id"])
        self.assertIsNotNone(resumed)
        self.assertEqual(resumed["status"], "running")
        self.assertIn(state_of(job["pid"]), ("S", "R"))
        self.assertEqual(resumed["pid"], job["pid"])

    def test_pause_stops_the_whole_tree(self):
        script = ("import subprocess,sys,time;"
                  "p=subprocess.Popen([sys.executable,'-c',"
                  "'import time;time.sleep(30)']);"
                  "print(p.pid, flush=True);time.sleep(30)")
        job = jobs.spawn([sys.executable, "-c", script], kind="scan",
                         label="tree")
        self.ids.append(job["id"])
        time.sleep(0.4)
        # find the child through the recorded tree
        self.assertTrue(jobs.pause(job["id"]))
        tree = jobs.load(job["id"]).get("paused_pids") or []
        self.assertGreaterEqual(len(tree), 2)
        for pid in tree:
            self.assertEqual(state_of(pid), "T")
        jobs.resume(job["id"])

    def test_resume_stopped_job_relaunches(self):
        job = self.sleeper(0.3)
        time.sleep(0.6)
        self.assertEqual(jobs.refresh(jobs.load(job["id"]))["status"],
                         "stopped")
        resumed = jobs.resume(job["id"])
        self.assertIsNotNone(resumed)
        self.assertEqual(resumed["status"], "running")
        self.assertNotEqual(resumed["pid"], job["pid"])

    def test_restart_replaces_the_process(self):
        job = self.sleeper()
        restarted = jobs.restart(job["id"])
        self.assertIsNotNone(restarted)
        self.assertNotEqual(restarted["pid"], job["pid"])
        self.assertEqual(jobs.load(job["id"])["status"], "running")

    def test_enqueue_then_start(self):
        job = jobs.enqueue([sys.executable, "-c", "import time;time.sleep(30)"],
                           kind="download", label="queued")
        self.ids.append(job["id"])
        self.assertEqual(job["status"], "queued")
        self.assertIn(job["id"], [j["id"] for j in jobs.list_jobs(active_only=True)])
        started = jobs.start_queued(job["id"])
        self.assertIsNotNone(started)
        self.assertEqual(started["status"], "running")
        self.assertGreater(started["pid"], 0)

    def test_paused_jobs_are_active(self):
        job = self.sleeper()
        jobs.pause(job["id"])
        active = [j["id"] for j in jobs.list_jobs(active_only=True)]
        self.assertIn(job["id"], active)


if __name__ == "__main__":
    unittest.main()
