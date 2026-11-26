import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from torrentguard import clamupdate, guard
from torrentguard.guard import Policy, scan_file
from torrentguard.signatures import Risk


def write(path: str, data: bytes, mode: int = 0o644) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    os.chmod(path, mode)
    return path


class TestClamUpdate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-update-")
        self.env = mock.patch.dict(
            os.environ, {"TORRENTGUARD_STATE_DIR": self.tmp})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.db = pathlib.Path(self.tmp, "clamdb")
        self.db.mkdir()

    def fake_freshclam(self, *, fail: bool = False) -> str:
        path = os.path.join(self.tmp, "freshclam")
        body = b"""#!/usr/bin/env python3
import os, sys
db = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--datadir=")][0]
open(os.path.join(db, "daily.cld"), "wb").write(
    b"ClamAV-VDB:26 Nov 2026 00-00 +0000:1:1:1:0:0\\n")
sys.exit(1 if os.environ.get("TG_FAKE_FAIL") else 0)
"""
        write(path, body, 0o755)
        return path

    def test_date_comes_from_database_header(self):
        write(str(self.db / "daily.cld"),
              b"ClamAV-VDB:24 Nov 2026 06-24 +0000:1:1:1:0:0\n")
        date = clamupdate.database_date(str(self.db))
        self.assertEqual(date, datetime(2026, 11, 24, 6, 24,
                                         tzinfo=timezone.utc))

    def test_update_success_and_failure_never_raise(self):
        fake = self.fake_freshclam()
        self.assertTrue(clamupdate.update_once(freshclam=fake))
        self.assertTrue(clamupdate.definitions_ready())
        self.assertTrue(clamupdate.usable_db_dir())
        self.assertTrue(clamupdate.load_status()["ready"])
        with mock.patch.dict(os.environ, {"TG_FAKE_FAIL": "1"}):
            self.assertFalse(clamupdate.update_once(freshclam=fake))
        # The last successful database remains usable, but the error is kept.
        self.assertTrue(clamupdate.load_status()["ready"])
        self.assertTrue(clamupdate.load_status()["error"])

    def test_clean_scan_is_caution_until_an_update_succeeds(self):
        path = write(os.path.join(self.tmp, "data.rpf"), b"\x00\x01" * 500)
        with mock.patch.object(guard, "_definitions_allow_safe",
                               return_value=False):
            verdict = scan_file(path, "data.rpf", Policy(),
                                clamav_note="clean")
        self.assertEqual(verdict.risk, int(Risk.CAUTION))
        self.assertTrue(any("not treated as safe" in r
                            for r in verdict.reasons))
        fake = self.fake_freshclam()
        self.assertTrue(clamupdate.update_once(freshclam=fake))
        verdict = scan_file(path, "data.rpf", Policy(), clamav_note="clean")
        self.assertEqual(verdict.risk, int(Risk.SAFE))

    def test_cli_timeout_is_passed_and_timeout_falls_back(self):
        with mock.patch.object(clamupdate, "load_status",
                              return_value={"ready": False, "stale": True}), \
             mock.patch.object(clamupdate, "update_once",
                              return_value=False) as update:
            clamupdate.refresh_if_stale(timeout=90)
            update.assert_called_once_with(log=None, timeout=90)
        fake = self.fake_freshclam()
        with mock.patch.object(clamupdate.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(
                                   "freshclam", 90)):
            self.assertFalse(clamupdate.update_once(
                freshclam=fake, timeout=90))
        self.assertIn("timed out after 90s",
                      clamupdate.load_status(force=True)["error"])

    def test_refresh_if_stale_only_runs_when_needed(self):
        with mock.patch.object(clamupdate, "load_status",
                              return_value={"ready": True, "stale": False}), \
             mock.patch.object(clamupdate, "update_once") as update:
            self.assertFalse(clamupdate.refresh_if_stale())
            update.assert_not_called()
        with mock.patch.object(clamupdate, "load_status",
                              return_value={"ready": True, "stale": True}), \
             mock.patch.object(clamupdate, "update_once",
                              return_value=True) as update:
            self.assertTrue(clamupdate.refresh_if_stale())
            update.assert_called_once()
        with mock.patch.object(clamupdate, "load_status",
                              return_value={"ready": False, "stale": False}), \
             mock.patch.object(clamupdate, "update_once",
                              return_value=False) as update:
            self.assertFalse(clamupdate.refresh_if_stale())
            update.assert_called_once()

    def test_stale_status_warns_after_three_days(self):
        fake = self.fake_freshclam()
        self.assertTrue(clamupdate.update_once(freshclam=fake))
        # Backdate the definition header instead of sleeping three days.
        write(str(self.db / "daily.cld"),
              b"ClamAV-VDB:20 Nov 2026 00-00 +0000:1:1:1:0:0\n")
        status = clamupdate.load_status(force=True)
        self.assertTrue(status["ready"])
        self.assertTrue(status["stale"])
        self.assertGreater(status["age_days"], 3)


if __name__ == "__main__":
    unittest.main()
