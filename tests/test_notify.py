import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import notify as notify_mod


class TestNotify(unittest.TestCase):
    def setUp(self):
        self._saved = os.environ.get("TG_NO_NOTIFY")
        self._which = notify_mod.shutil.which

    def tearDown(self):
        if self._saved is None:
            os.environ.pop("TG_NO_NOTIFY", None)
        else:
            os.environ["TG_NO_NOTIFY"] = self._saved
        notify_mod.shutil.which = self._which

    def test_disabled_by_environment(self):
        os.environ["TG_NO_NOTIFY"] = "1"
        self.assertFalse(notify_mod.notify("t", "b"))

    def test_missing_binary_is_silent(self):
        os.environ.pop("TG_NO_NOTIFY", None)
        notify_mod.shutil.which = lambda _name: None
        self.assertFalse(notify_mod.notify("t", "b"))


if __name__ == "__main__":
    unittest.main()
