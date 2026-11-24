import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import io

from torrentguard import notify, notifier


class TestNotifier(unittest.TestCase):
    def test_open_path_launches_opener(self):
        folder = tempfile.mkdtemp(prefix="tg-notify-")
        calls = []

        def which(name):
            return "/usr/bin/xdg-open" if name == "xdg-open" else None

        with mock.patch.object(notifier.shutil, "which", which):
            ok = notifier.open_path(folder, runner=lambda argv, **kw: calls.append(argv))
        self.assertTrue(ok)
        self.assertEqual(calls[0][1], folder)

    def test_open_path_missing_is_false(self):
        self.assertFalse(notifier.open_path("/nonexistent/tg-folder"))

    def test_actionable_notify_spawns_helper(self):
        folder = tempfile.mkdtemp(prefix="tg-notify-")
        captured = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return object()

        with mock.patch.object(notify.shutil, "which",
                               lambda _n: "/usr/bin/notify-send"), \
             mock.patch.object(notify.subprocess, "Popen", fake_popen):
            self.assertTrue(notify.notify("title", "body", path=folder))
        argv = captured["argv"]
        self.assertIn("torrentguard.notifier", " ".join(argv))
        self.assertIn("--path", argv)
        self.assertIn(folder, argv)
        self.assertTrue(captured["kwargs"]["start_new_session"])

    def test_send_opens_target_on_action(self):
        folder = tempfile.mkdtemp(prefix="tg-notify-")
        opened = []

        class Proc:
            stdout = io.StringIO("default\n")

        with mock.patch.object(notifier.shutil, "which",
                               lambda _n: "/usr/bin/notify-send"), \
             mock.patch.object(notifier.subprocess, "Popen",
                               lambda *a, **k: Proc()), \
             mock.patch.object(notifier, "open_path",
                               lambda p: opened.append(p) or True):
            self.assertTrue(notifier.send("t", "b", folder, "Open folder"))
        self.assertEqual(opened, [folder])

    def test_send_does_not_open_without_action(self):
        folder = tempfile.mkdtemp(prefix="tg-notify-")
        opened = []

        class Proc:
            stdout = io.StringIO("")

        with mock.patch.object(notifier.shutil, "which",
                               lambda _n: "/usr/bin/notify-send"), \
             mock.patch.object(notifier.subprocess, "Popen",
                               lambda *a, **k: Proc()), \
             mock.patch.object(notifier, "open_path",
                               lambda p: opened.append(p) or True):
            self.assertTrue(notifier.send("t", "b", folder, "Open folder"))
        self.assertFalse(opened)

    def test_plain_notify_runs_notify_send(self):
        captured = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = argv
            return mock.Mock(returncode=0)

        with mock.patch.object(notify.shutil, "which",
                               lambda _n: "/usr/bin/notify-send"), \
             mock.patch.object(notify.subprocess, "run", fake_run):
            self.assertTrue(notify.notify("title", "body"))
        self.assertNotIn("--action", " ".join(captured["argv"]))


if __name__ == "__main__":
    unittest.main()
