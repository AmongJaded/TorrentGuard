import json
import os
import stat
import tempfile
import time
import unittest
import zipfile
from unittest import mock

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

    def test_verdict_has_a_risk_label(self):
        path = write(os.path.join(self.tmp, "a.txt"), b"hello")
        verdict = scan_file(path, "a.txt", Policy())
        self.assertEqual(verdict.risk_label, "safe")
        self.assertEqual(verdict.to_dict()["risk_label"], "safe")

    def test_hash_recorded(self):
        path = write(os.path.join(self.tmp, "a.bin"), b"hello")
        v = scan_file(path, "a.bin", Policy())
        import hashlib
        self.assertEqual(v.sha256, hashlib.sha256(b"hello").hexdigest())


class TestClamAV(unittest.TestCase):
    def setUp(self):
        self._defs = mock.patch.object(
            guard, "_definitions_allow_safe", return_value=True)
        self._defs.start()
        self.addCleanup(self._defs.stop)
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

    def test_clean_executable_is_type_warning_not_danger(self):
        exe = os.path.join(self.tmp, "clean.exe")
        write(exe, b"MZ" + b"\x00" * 500)
        v = scan_file(exe, "clean.exe", Policy(), clamav_note="clean")
        self.assertEqual(v.risk, int(Risk.SAFE))
        self.assertTrue(v.type_warning)
        self.assertTrue(any("no malware" in r for r in v.reasons))

    def test_clean_unknown_extension_is_safe(self):
        data = os.path.join(self.tmp, "data.rpf")
        write(data, b"\x00\x01" * 500)
        v = scan_file(data, "data.rpf", Policy(), clamav_note="clean")
        self.assertEqual(v.risk, int(Risk.SAFE))
        self.assertFalse(v.type_warning)

    def test_clean_does_not_clear_structural_findings(self):
        disguised = os.path.join(self.tmp, "movie.mkv")
        write(disguised, b"MZ" + b"\x00" * 500)
        v = scan_file(disguised, "movie.mkv", Policy(), clamav_note="clean")
        self.assertEqual(v.risk, int(Risk.DANGER))
        self.assertTrue(any("disguised" in r for r in v.reasons))

    def test_keygen_signature_is_advisory_not_malware(self):
        exe = os.path.join(self.tmp, "keygen.exe")
        write(exe, b"MZ" + b"\x00" * 500)
        v = scan_file(exe, "keygen.exe", Policy(),
                      clamav_note="infected: PUA.Win.Keygen-123")
        self.assertEqual(v.risk, int(Risk.SAFE))
        self.assertTrue(v.advisory)
        self.assertTrue(v.type_warning)
        self.assertTrue(any("advisory" in r.lower() for r in v.reasons))

    def test_hacktool_is_advisory_but_trojan_is_malware(self):
        exe = os.path.join(self.tmp, "tool.exe")
        write(exe, b"MZ" + b"\x00" * 500)
        tool = scan_file(exe, "tool.exe", Policy(),
                         clamav_note="infected: HackTool.Keygen")
        self.assertTrue(tool.advisory)
        self.assertNotEqual(tool.risk, int(Risk.DANGER))
        trojan = scan_file(exe, "tool.exe", Policy(),
                           clamav_note="infected: Win.Trojan.Agent-1")
        self.assertFalse(trojan.advisory)
        self.assertEqual(trojan.risk, int(Risk.DANGER))

    def test_skipped_file_is_not_marked_clean(self):
        exe = os.path.join(self.tmp, "big.exe")
        write(exe, b"MZ" + b"\x00" * 500)
        v = scan_file(exe, "big.exe", Policy(),
                      clamav_note="skipped: MaxFileSize")
        self.assertNotEqual(v.risk, int(Risk.SAFE))
        self.assertTrue(any("did not inspect" in r for r in v.reasons))

    def test_full_scan_is_default_and_worker_count_is_a_quarter(self):
        self.assertEqual(Policy().clamav_max_file_mb, 0)
        from unittest import mock
        with mock.patch.object(guard.os, "cpu_count", return_value=16), \
             mock.patch.object(guard.os, "getloadavg", return_value=(0.1, 0.1, 0.1)):
            self.assertEqual(Policy().effective_workers(), 4)
        self.assertEqual(Policy(scan_workers=2).effective_workers(), 2)
        with mock.patch.object(guard.os, "cpu_count", return_value=16), \
             mock.patch.object(guard.os, "getloadavg", return_value=(10.0, 5.0, 2.0)):
            self.assertEqual(Policy().effective_workers(), 1)
        with mock.patch.object(guard.os, "cpu_count", return_value=16), \
             mock.patch.object(guard.os, "getloadavg", return_value=(5.0, 3.0, 2.0)):
            self.assertEqual(Policy().effective_workers(), 2)

    def test_clean_result(self):
        clean = os.path.join(self.tmp, "cleanclam")
        write(clean, b"#!/bin/sh\nexit 0\n", 0o755)
        v = scan_file(self.target, "suspect.txt", Policy(), clamscan=clean)
        self.assertEqual(v.clamav, "clean")
        self.assertEqual(v.risk, int(Risk.SAFE))


class TestChunkedScan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg-chunk-")
        self.fake = os.path.join(self.tmp, "fakeclamscan")
        write(self.fake, b"""#!/bin/sh
for a in "$@"; do
  [ -f "$a" ] || continue
  if grep -q TGCHUNKMARKER "$a"; then
    echo "$a: Fake.Marker FOUND"
    exit 1
  fi
done
exit 0
""", 0o755)

    def test_marker_at_chunk_boundary_is_found(self):
        path = os.path.join(self.tmp, "big.bin")
        chunk = 512 * 1024
        with open(path, "wb") as fh:
            fh.write(b"\0" * (chunk - 4))
            fh.write(b"TGCHUNKMARKER")
            fh.truncate(3 * 1024 * 1024)
        note = guard._scan_chunked(path, self.fake, 30, 0, 1,
                                   chunk_bytes=chunk, overlap=64 * 1024)
        self.assertTrue(note.startswith("infected"), note)

    def test_clean_large_file_is_fully_scanned(self):
        path = os.path.join(self.tmp, "clean.bin")
        with open(path, "wb") as fh:
            fh.write(b"\0" * (3 * 1024 * 1024))
        note = guard._scan_chunked(path, self.fake, 30, 0, 1,
                                   chunk_bytes=512 * 1024,
                                   overlap=64 * 1024)
        self.assertEqual(note, "clean (chunked)")

    def test_clamav_scan_files_routes_huge_files_to_chunks(self):
        path = os.path.join(self.tmp, "huge.bin")
        with open(path, "wb") as fh:
            fh.write(b"\0" * (2 * 1024 * 1024))
        with mock.patch.object(guard, "CLAMAV_MAX_BYTES", 1024 * 1024):
            results = guard.clamav_scan_files([path], self.fake, 30,
                                              workers=1)
        self.assertTrue(results[os.path.abspath(path)].startswith("clean"))


class TestClamScanDiscovery(unittest.TestCase):
    def test_vendored_engine_preferred_over_path_wrapper(self):
        tmp = tempfile.mkdtemp(prefix="tg-claim-")
        fake_pkg = os.path.join(tmp, "pkg", "torrentguard")
        os.makedirs(fake_pkg)
        vendor = write(os.path.join(tmp, "pkg", "vendor", "clamav", "usr",
                                    "bin", "clamscan"), b"#!/bin/sh\n", 0o755)
        write(os.path.join(tmp, "bin", "clamscan"), b"#!/bin/sh\n", 0o755)
        with mock.patch.object(guard, "__file__",
                               os.path.join(fake_pkg, "guard.py")), \
             mock.patch.dict(os.environ, {
                 "PATH": os.path.join(tmp, "bin"),
                 "TORRENTGUARD_DISABLE_CLAMAV": ""}):
            self.assertEqual(guard.find_clamscan(), vendor)


class TestRealClamAV(unittest.TestCase):
    def test_engine_detects_eicar_and_clears_clean_files(self):
        with mock.patch.dict(
                os.environ, {"TORRENTGUARD_DISABLE_CLAMAV": ""}):
            clam = guard.find_clamscan()
        if not clam:
            self.skipTest("ClamAV not installed")
        root = tempfile.mkdtemp(prefix="tg-real-scan-")
        write(os.path.join(root, "clean.dll"), b"MZ" + b"\x00" * 2000)
        write(os.path.join(root, "data.rpf"), os.urandom(3000))
        write(os.path.join(root, "eicar.com"), guard.EICAR_BYTES)
        with mock.patch.dict(os.environ,
                                      {"TORRENTGUARD_DISABLE_CLAMAV": ""}):
            report = scan_download(root, None, policy=Policy())
        self.assertTrue(report.clamav_used)
        self.assertTrue(report.clamav_verified)
        self.assertEqual([v.relpath for v in report.dangerous],
                         ["eicar.com"])
        self.assertEqual(report.type_warnings, 1)
        self.assertTrue(os.path.isfile(os.path.join(root, "clean.dll")))
        self.assertTrue(os.path.isfile(os.path.join(root, "data.rpf")))
        self.assertFalse(os.path.exists(os.path.join(root, "eicar.com")))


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

    def test_prescanned_quarantine_survives_missing_file(self):
        path = os.path.join(self.root, "evil.exe")
        os.unlink(path)
        verdict = guard.Verdict(
            relpath="evil.exe", size=400, risk=int(Risk.DANGER),
            kind="executable", name_risk=int(Risk.DANGER),
            content_risk=int(Risk.DANGER), reasons=["test finding"],
            action="quarantine")
        report = scan_download(self.root, None, policy=Policy(),
                               prescanned={"evil.exe": verdict})
        self.assertIn(verdict, report.verdicts)
        self.assertIn(verdict, report.dangerous)
        self.assertEqual(report.prescanned, 1)

    def test_scan_progress_callback_covers_every_file(self):
        calls = []
        report = scan_download(
            self.root, None, policy=Policy(),
            progress=lambda done, total, verdict: calls.append(
                (done, total, verdict.relpath)))
        total = len(report.verdicts)
        # first callback is the content-scan phase (done=0); then every file
        done_values = [c[0] for c in calls if c[0] > 0]
        self.assertEqual(done_values, list(range(1, total + 1)))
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

    def test_old_scan_cache_version_is_rejected(self):
        first = scan_download(self.root, None, policy=Policy())
        self.assertEqual(first.cached, 0)
        cache_path = guard._cache_path(self.root)
        with open(cache_path, encoding="utf-8") as fh:
            cache = json.load(fh)
        self.assertEqual(cache.get("__version__"), guard.SCAN_CACHE_VERSION)
        cache["__version__"] = 1
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(cache, fh)
        again = scan_download(self.root, None, policy=Policy(),
                              incremental=True)
        self.assertEqual(again.cached, 0)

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


class TestRestoreCleanQuarantine(unittest.TestCase):
    def test_restores_only_clamav_clean_entries(self):
        root = tempfile.mkdtemp(prefix="tg-restore-clean-")
        clean = write(os.path.join(root, "clean.dll"), b"MZ" + b"x" * 200)
        bad = write(os.path.join(root, "bad.mkv"), b"MZ" + b"y" * 200)
        clean_verdict = guard.Verdict(
            relpath="clean.dll", size=os.path.getsize(clean), risk=2,
            kind="executable", name_risk=2, content_risk=2,
            reasons=[".dll files execute or auto-run on open"],
            clamav="clean", type_warning=True, mode=0o644)
        structural = guard.Verdict(
            relpath="bad.mkv", size=os.path.getsize(bad), risk=2,
            kind="executable", name_risk=0, content_risk=2,
            reasons=["disguised file: named .mkv but contains an executable"],
            clamav="clean", mode=0o644)
        guard.apply_policy(root, clean_verdict, clean, Policy())
        guard.apply_policy(root, structural, bad, Policy())
        restored, failures = guard.restore_clean_quarantine(root)
        self.assertEqual(restored, 1)
        self.assertTrue(os.path.isfile(os.path.join(root, "clean.dll")))
        self.assertEqual(oct(os.stat(os.path.join(root, "clean.dll")).st_mode
                             & 0o777), "0o600")
        self.assertFalse(os.path.exists(os.path.join(root, "bad.mkv")))
        self.assertEqual(len(failures), 1)


if __name__ == "__main__":
    unittest.main()
