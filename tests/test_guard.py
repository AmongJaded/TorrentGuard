import json
import os
import stat
import tempfile
import time
import unittest
import zipfile

from torrentguard import guard
from torrentguard.guard import (Policy, delete_quarantine, list_quarantine,
                                restore_quarantine, scan_download, scan_file)
from torrentguard.signatures import Risk

import os as _os
_os.environ.setdefault("TORRENTGUARD_DISABLE_CLAMAV", "1")


def write(path: str, data: bytes, mode: int = 0o644) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    os.chmod(path, mode)
    return path


def mkzip(path: str, entries: dict[str, bytes]) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


class TestScanFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-guard-")

    def test_media_is_safe(self):
        path = write(os.path.join(self.tmp, "movie.mkv"),
                     b"\x1a\x45\xdf\xa3" + b"\x00" * 5000)
        v = scan_file(path, "movie.mkv", Policy())
        self.assertEqual(v.risk, int(Risk.SAFE))
        self.assertEqual(v.reasons, [])  # no reasons emitted for clean media
        self.assertEqual(v.action, "keep")

    def test_exe_is_danger(self):
        path = write(os.path.join(self.tmp, "setup.exe"), b"MZ\x90\x00" + b"\x00" * 1000)
        v = scan_file(path, "setup.exe", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))

    def test_disguised_executable(self):
        path = write(os.path.join(self.tmp, "holiday.jpg"),
                     b"\x7fELF\x02\x01\x01" + b"\x00" * 500)
        v = scan_file(path, "holiday.jpg", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))
        self.assertTrue(any("disguised" in r for r in v.reasons), v.reasons)

    def test_script_shebang(self):
        path = write(os.path.join(self.tmp, "run.sh"), b"#!/bin/sh\necho hi\n", 0o755)
        v = scan_file(path, "run.sh", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))

    def test_zip_with_exe_inside(self):
        path = mkzip(os.path.join(self.tmp, "pack.zip"),
                     {"readme.txt": b"hi", "setup.exe": b"MZ" + b"x" * 100})
        v = scan_file(path, "pack.zip", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))
        self.assertTrue(any("executable/script" in r for r in v.reasons), v.reasons)

    def test_office_macros(self):
        path = mkzip(os.path.join(self.tmp, "invoice.docx"),
                     {"word/document.xml": b"<xml/>",
                      "word/vbaProject.bin": b"macro"})
        v = scan_file(path, "invoice.docx", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))
        self.assertTrue(any("VBA" in r for r in v.reasons), v.reasons)

    def test_zip_bomb_ratio(self):
        path = mkzip(os.path.join(self.tmp, "bomb.zip"), {"zeros.bin": b"\x00" * (2 << 20)})
        v = scan_file(path, "bomb.zip", Policy())
        self.assertTrue(any("bomb" in r or "ratio" in r for r in v.reasons), v.reasons)

    def test_pdf_javascript(self):
        path = write(os.path.join(self.tmp, "doc.pdf"),
                     b"%PDF-1.7\n1 0 obj<</JavaScript (app.alert(1))>>endobj\n")
        v = scan_file(path, "doc.pdf", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))

    def test_corrupt_zip(self):
        path = write(os.path.join(self.tmp, "broken.zip"), b"PK\x03\x04garbage")
        v = scan_file(path, "broken.zip", Policy())
        self.assertGreaterEqual(v.risk, int(Risk.CAUTION))

    def test_symlink_is_danger(self):
        target = write(os.path.join(self.tmp, "outside.txt"), b"secret")
        link = os.path.join(self.tmp, "link.txt")
        os.symlink(target, link)
        v = scan_file(link, "link.txt", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))
        self.assertEqual(v.kind, "symlink")

    def test_fifo_is_danger(self):
        path = os.path.join(self.tmp, "pipe")
        os.mkfifo(path)
        v = scan_file(path, "pipe", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))

    def test_setuid_flagged(self):
        path = write(os.path.join(self.tmp, "tool.bin"), b"\x00" * 100, 0o4755)
        v = scan_file(path, "tool.bin", Policy())
        self.assertEqual(v.risk, int(Risk.DANGER))

    def test_hash_recorded(self):
        path = write(os.path.join(self.tmp, "a.bin"), b"hello")
        v = scan_file(path, "a.bin", Policy())
        import hashlib
        self.assertEqual(v.sha256, hashlib.sha256(b"hello").hexdigest())


class TestClamAV(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-clam-")
        self.fake = os.path.join(self.tmp, "fakeclamscan")
        write(self.fake, b"#!/bin/sh\necho \"$3: Win.Test.EICAR_HDB FOUND\"\nexit 1\n", 0o755)
        self.target = write(os.path.join(self.tmp, "suspect.txt"), b"EICAR-ish")

    def test_infected_escalates_to_danger(self):
        policy = Policy(clamav=self.fake)
        v = scan_file(self.target, "suspect.bin", policy, clamscan=self.fake)
        self.assertEqual(v.risk, int(Risk.DANGER))
        self.assertTrue(v.clamav.startswith("infected"), v.clamav)

    def test_batch_note_escalates_to_danger(self):
        # the batched scan_download() path passes the verdict in, not a binary
        verdict = scan_file(self.target, "suspect.txt", Policy(),
                            clamav_note="infected: Some.Signature")
        self.assertEqual(verdict.risk, int(Risk.DANGER))
        self.assertTrue(any("ClamAV detected" in r for r in verdict.reasons))

    def test_clean_result(self):
        clean = os.path.join(self.tmp, "cleanclam")
        write(clean, b"#!/bin/sh\nexit 0\n", 0o755)
        v = scan_file(self.target, "suspect.txt", Policy(), clamscan=clean)
        self.assertEqual(v.clamav, "clean")
        self.assertEqual(v.risk, int(Risk.SAFE))


class TestScanDownload(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="tg-scan-")
        write(os.path.join(self.root, "good.mp4"), b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 400)
        write(os.path.join(self.root, "evil.exe"), b"MZ\x90\x00" + b"\x00" * 400)
        write(os.path.join(self.root, "notes.txt"), b"hello", 0o755)
        mkzip(os.path.join(self.root, "pack.zip"), {"setup.exe": b"MZ" + b"x" * 50})

    def test_policy_moves_danger_and_strips_exec(self):
        report = scan_download(self.root, None, policy=Policy())
        actions = {v.relpath: v for v in report.verdicts}
        self.assertEqual(actions["evil.exe"].action, "quarantine")
        self.assertEqual(actions["pack.zip"].action, "quarantine")
        self.assertEqual(actions["good.mp4"].action, "keep")
        self.assertEqual(actions["notes.txt"].action, "keep")

        self.assertFalse(os.path.exists(os.path.join(self.root, "evil.exe")))
        qdir = guard.quarantine_dir(self.root)
        moved = os.listdir(qdir)
        self.assertTrue(any("evil.exe" in n for n in moved), moved)
        for name in moved:
            if name.endswith(".json"):
                continue
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(qdir, name)).st_mode), 0)
        # exec bit stripped from kept files
        self.assertEqual(stat.S_IMODE(os.stat(
            os.path.join(self.root, "notes.txt")).st_mode) & 0o111, 0)
        # report written
        self.assertTrue(report.report_path)
        with open(report.report_path) as fh:
            data = json.load(fh)
        self.assertEqual(len(data["verdicts"]), 4)
        self.assertIn("danger", report.summary())

    def test_scan_progress_callback_covers_every_file(self):
        calls = []
        report = scan_download(
            self.root, None, policy=Policy(),
            progress=lambda done, total, verdict: calls.append(
                (done, total, verdict.relpath)))
        total = len(report.verdicts)
        self.assertEqual([c[0] for c in calls], list(range(1, total + 1)))
        self.assertEqual({c[1] for c in calls}, {total})

    def test_incremental_scan_reuses_unchanged_files(self):
        first = scan_download(self.root, None, policy=Policy())
        self.assertEqual(first.cached, 0)
        changed = os.path.join(self.root, "notes.txt")
        with open(changed, "ab") as fh:
            fh.write(b"changed")
        stamp = time.time() + 5
        os.utime(changed, (stamp, stamp))
        second = scan_download(self.root, None, policy=Policy(),
                               incremental=True)
        cached = {v.relpath for v in second.verdicts if v.cached}
        self.assertIn("good.mp4", cached)
        self.assertNotIn("notes.txt", cached)
        self.assertEqual(second.cached, len(cached))
        self.assertTrue(os.path.isfile(guard._cache_path(self.root)))

    def test_quarantine_list_restore_and_delete(self):
        scan_download(self.root, None, policy=Policy())
        entries = list_quarantine(self.root)
        evil = [e for e in entries if e.relpath == "evil.exe"]
        self.assertTrue(evil)
        name = evil[0].name
        ok, message = restore_quarantine(self.root, name)
        self.assertTrue(ok, message)
        restored = os.path.join(self.root, "evil.exe")
        self.assertTrue(os.path.isfile(restored))
        mode = stat.S_IMODE(os.stat(restored).st_mode)
        self.assertEqual(mode, 0o600)
        self.assertFalse(os.path.exists(os.path.join(
            guard.quarantine_dir(self.root), name + ".json")))

        # scan again, then delete through the manager
        scan_download(self.root, None, policy=Policy())
        entries = [e for e in list_quarantine(self.root)
                   if e.relpath == "evil.exe"]
        self.assertTrue(entries)
        ok, message = delete_quarantine(self.root, entries[0].name)
        self.assertTrue(ok, message)
        self.assertFalse(os.path.exists(os.path.join(
            guard.quarantine_dir(self.root), entries[0].name)))

    def test_quarantine_refuses_path_traversal(self):
        scan_download(self.root, None, policy=Policy())
        self.assertFalse(restore_quarantine(self.root, "../evil")[0])
        self.assertFalse(delete_quarantine(self.root, "../evil")[0])

    def test_quarantine_recursive_listing(self):
        sub = os.path.join(self.root, "sub")
        write(os.path.join(sub, "bad.dll"), b"MZ" + b"x" * 300)
        scan_download(sub, None, policy=Policy())
        direct = list_quarantine(self.root)
        self.assertFalse([e for e in direct if e.relpath == "bad.dll"])
        recursive = list_quarantine(self.root, recursive=True)
        self.assertTrue([e for e in recursive if e.relpath == "bad.dll"])

    def test_symlink_removed_not_chmodded(self):
        target = write(os.path.join(tempfile.mkdtemp(), "secret"), b"x")
        os.symlink(target, os.path.join(self.root, "link.txt"))
        report = scan_download(self.root, None, policy=Policy())
        link_verdict = [v for v in report.verdicts if v.relpath == "link.txt"][0]
        self.assertEqual(link_verdict.action, "quarantine")
        self.assertFalse(os.path.lexists(os.path.join(self.root, "link.txt")))
        # the symlink target must be untouched
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode) & 0o777, 0o644)

    def test_caution_kept_by_default(self):
        write(os.path.join(self.root, "doc.pdf"), b"%PDF-1.4\n" + b"\x00" * 100)
        report = scan_download(self.root, None, policy=Policy())
        pdf = [v for v in report.verdicts if v.relpath == "doc.pdf"][0]
        self.assertEqual(pdf.risk, int(Risk.CAUTION))
        self.assertEqual(pdf.action, "keep")
        self.assertTrue(os.path.exists(os.path.join(self.root, "doc.pdf")))

    def test_caution_quarantined_when_asked(self):
        write(os.path.join(self.root, "doc.pdf"), b"%PDF-1.4\n" + b"\x00" * 100)
        report = scan_download(self.root, None,
                               policy=Policy(quarantine_caution=True))
        pdf = [v for v in report.verdicts if v.relpath == "doc.pdf"][0]
        self.assertEqual(pdf.action, "quarantine")


if __name__ == "__main__":
    unittest.main()
