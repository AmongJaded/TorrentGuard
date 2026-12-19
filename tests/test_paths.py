import os
import tempfile
import unittest
from unittest import mock

from torrentguard import paths


class TestResolveDownloadDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-paths-")
        self.fallback = os.path.join(self.tmp, "downloads")

    def test_missing_folder_is_created(self):
        requested = os.path.join(self.tmp, "a", "b", "TorrentGuard")
        folder, notice = paths.resolve_download_dir(
            requested, fallback=self.fallback)
        self.assertEqual(folder, requested)
        self.assertTrue(os.path.isdir(requested))
        self.assertEqual(notice, "")
        self.assertFalse(os.path.exists(self.fallback))

    def test_existing_folder_is_used(self):
        requested = os.path.join(self.tmp, "chosen")
        os.makedirs(requested)
        folder, notice = paths.resolve_download_dir(
            requested, fallback=self.fallback)
        self.assertEqual(folder, requested)
        self.assertEqual(notice, "")

    def test_file_instead_of_folder_falls_back(self):
        requested = os.path.join(self.tmp, "chosen")
        with open(requested, "w", encoding="utf-8") as fh:
            fh.write("not a folder")
        folder, notice = paths.resolve_download_dir(
            requested, fallback=self.fallback)
        self.assertEqual(folder, self.fallback)
        self.assertTrue(os.path.isdir(self.fallback))
        self.assertIn(requested, notice)
        self.assertIn(self.fallback, notice)

    def test_default_fallback_is_home_downloads(self):
        requested = os.path.join(self.tmp, "chosen")
        with open(requested, "w", encoding="utf-8") as fh:
            fh.write("not a folder")
        with mock.patch.object(paths, "default_downloads_dir",
                               return_value=self.fallback):
            folder, notice = paths.resolve_download_dir(requested)
        self.assertEqual(folder, self.fallback)
        self.assertIn("using", notice)

    def test_both_folders_unavailable_raises(self):
        requested = os.path.join(self.tmp, "chosen")
        with open(requested, "w", encoding="utf-8") as fh:
            fh.write("not a folder")
        with open(self.fallback, "w", encoding="utf-8") as fh:
            fh.write("not a folder")
        with self.assertRaises(OSError) as caught:
            paths.resolve_download_dir(requested, fallback=self.fallback)
        message = str(caught.exception)
        self.assertIn(requested, message)
        self.assertIn(self.fallback, message)

    def test_dangling_symlink_falls_back_and_is_kept(self):
        requested = os.path.join(self.tmp, "chosen")
        try:
            os.symlink(os.path.join(self.tmp, "unplugged"), requested)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        folder, notice = paths.resolve_download_dir(
            requested, fallback=self.fallback)
        self.assertEqual(folder, self.fallback)
        self.assertTrue(os.path.islink(requested))
        self.assertIn("using", notice)

    def test_symlink_to_existing_folder_is_used(self):
        real = os.path.join(self.tmp, "real")
        os.makedirs(real)
        requested = os.path.join(self.tmp, "chosen")
        try:
            os.symlink(real, requested)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        folder, notice = paths.resolve_download_dir(
            requested, fallback=self.fallback)
        self.assertEqual(folder, requested)
        self.assertEqual(notice, "")


if __name__ == "__main__":
    unittest.main()
