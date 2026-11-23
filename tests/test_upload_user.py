import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import cli, mktorrent, upload_user


class TestUploadUser(unittest.TestCase):
    def test_prefix(self):
        self.assertEqual(upload_user.run_as_prefix("bob"),
                         ["sudo", "-n", "-u", "bob", "--"])

    def test_missing_user(self):
        info = upload_user.detect("definitely-no-such-user-xyz")
        self.assertFalse(info["available"])
        self.assertIn("does not exist", info["reason"])

    def test_detect_configured_user(self):
        # environment dependent: only assert consistency with the system
        if upload_user.user_exists("tgupload"):
            info = upload_user.detect("tgupload")
            self.assertEqual(info["user"], "tgupload")
            if info["available"]:
                self.assertIsInstance(info["uid"], int)

    def test_prepare_acl_numeric_uid(self):
        tmp = tempfile.mkdtemp(prefix="tg-acl-")
        path = os.path.join(tmp, "file.bin")
        with open(path, "w") as fh:
            fh.write("x")
        ok, error = upload_user.prepare_acl([path], "12345")
        self.assertTrue(ok, error)
        out = subprocess.run(["getfacl", "-p", path], capture_output=True,
                             text=True, timeout=10).stdout
        self.assertIn("user:12345:r--", out)

    def test_prepare_acl_directory_recursive(self):
        tmp = tempfile.mkdtemp(prefix="tg-acl-dir-")
        sub = os.path.join(tmp, "sub")
        os.makedirs(sub)
        with open(os.path.join(sub, "f"), "w") as fh:
            fh.write("x")
        ok, error = upload_user.prepare_acl([tmp], "12345")
        self.assertTrue(ok, error)
        out = subprocess.run(["getfacl", "-R", "-p", tmp], capture_output=True,
                             text=True, timeout=10).stdout
        self.assertIn("user:12345:r-x", out)

    def test_prepare_acl_missing_path(self):
        ok, error = upload_user.prepare_acl(["/nonexistent/file"], "12345")
        self.assertFalse(ok)
        self.assertIn("does not exist", error)


class TestRunAsCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-runas-")
        payload = os.urandom(4000)
        raw = mktorrent.build_torrent("demo", [(["f.bin"], payload)],
                                      piece_length=16384)
        self.torrent = os.path.join(self.tmp, "demo.torrent")
        with open(self.torrent, "wb") as fh:
            fh.write(raw)
        self.share = os.path.join(self.tmp, "share")
        os.makedirs(self.share, exist_ok=True)
        with open(os.path.join(self.share, "demo"), "wb") as fh:
            fh.write(payload)
        self.executed = []
        self._saved = (cli.os.execvp, upload_user.detect,
                       upload_user.prepare_acl)
        cli.os.execvp = lambda prog, argv: self.executed.append(argv)
        upload_user.detect = lambda user="tgupload": {
            "available": True, "user": user, "uid": 960, "reason": ""}
        upload_user.prepare_acl = lambda paths, user="tgupload": (True, "")
        os.environ.pop("TG_UPLOAD_ACTIVE", None)

    def tearDown(self):
        cli.os.execvp, upload_user.detect, upload_user.prepare_acl = self._saved

    def test_seed_switches_user_and_sandboxes(self):
        code = cli.main(["seed", self.torrent, "--share", self.share,
                         "--run-as", "tgupload", "--quiet"])
        self.assertEqual(code, 1)          # fake exec returns; paths ends
        self.assertTrue(self.executed, "exec was not called")
        argv = self.executed[-1]
        self.assertEqual(argv[:5], ["sudo", "-n", "-u", "tgupload", "--"])
        self.assertIn("/usr/bin/bwrap", argv)
        self.assertIn("/usr/bin/python3", argv)
        self.assertIn("--share", argv)
        self.assertEqual(argv[argv.index("--share") + 1], "/share")
        self.assertIn("--sandboxed", argv)

    def test_no_run_as_stays_sandboxed_but_same_user(self):
        code = cli.main(["seed", self.torrent, "--share", self.share,
                         "--no-run-as", "--isolated", "--quiet"])
        self.assertEqual(code, 1)
        self.assertTrue(self.executed)
        self.assertNotEqual(self.executed[-1][0], "sudo")


if __name__ == "__main__":
    unittest.main()
