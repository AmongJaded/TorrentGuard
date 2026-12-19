"""Post-download defence: inspect what actually arrived, then act on it.

The engine's job ends when a piece's SHA-1 matches the torrent.  That proves
the file is the file the torrent *described* -- it proves nothing about
whether the file is safe.  This module is the second gate:

  * magic-number check of the real bytes against the claimed extension
    (a "movie.mkv" that starts with `MZ` is a Windows executable)
  * archive inspection (ZIP/Office: embedded executables, macro projects,
    zip-bomb ratios) without extracting anything
  * symlinks, setuid bits, hidden executables, odd permissions
  * optional ClamAV pass when a `clamscan` binary is available
  * a **policy**: DANGER files are moved into quarantine at mode 0000
    (kept for inspection, impossible to run or open by accident), every
    remaining file has its execute bits stripped, and a JSON report is
    written next to the download

Nothing here executes, opens for writing, or follows a symlink.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
import zipfile
from dataclasses import dataclass, field, asdict

from . import signatures
from .metainfo import MetaInfo
from .signatures import Assessment, Risk

CLAMAV_MAX_BYTES = (2 ** 31) - 1       # ClamAV's per-file hard limit
CHUNK_BYTES = 1536 * 1024 * 1024       # 1.5 GiB chunks for huge files
CHUNK_OVERLAP = 64 * 1024 * 1024       # every boundary byte is in two chunks

__all__ = [
    "Policy",
    "Verdict",
    "ScanReport",
    "scan_download",
    "scan_file",
    "find_clamscan",
    "quarantine_dir",
    "apply_policy",
]

SNIFF_LIMIT = signatures.SNIFF_BYTES
DEEP_LIMIT = 32 * 1024 * 1024          # scan the whole file up to this size
HASH_LIMIT = 2 * 1024 * 1024 * 1024    # hash files up to 2 GiB for the report
QUARANTINE_DIRNAME = ".torrentguard-quarantine"
REPORT_DIRNAME = ".torrentguard-reports"


@dataclass(slots=True)
class Policy:
    quarantine_danger: bool = True
    quarantine_caution: bool = False
    strip_exec: bool = True
    deep_scan_archives: bool = True
    scan_symlinks: bool = True
    clamav: str | None = None          # path to clamscan, None = auto-detect
    clamav_timeout: float = 0.0       # 0 = wait as long as ClamAV needs
    # 0 = no size limit: every file is content-scanned, large or small.
    # Set a positive MB value only for a deliberately quick scan.
    clamav_max_file_mb: int = 0
    scan_workers: int = 0              # 0 = one quarter of the system cores
    scan_adaptive: bool = True         # drop to 1 worker when the CPU is busy
    max_archive_entries: int = 5000
    max_zip_ratio: int = 250
    max_zip_uncompressed: int = 8 * 1024 * 1024 * 1024

    def effective_clamav(self) -> str | None:
        return self.clamav if self.clamav is not None else find_clamscan()

    def effective_workers(self) -> int:
        if self.scan_workers > 0:
            return self.scan_workers
        try:
            override = int(os.environ.get("TORRENTGUARD_SCAN_WORKERS", "0"))
            if override > 0:
                return override
        except ValueError:
            pass
        cpus = os.cpu_count() or 1
        quarter = max(1, cpus // 4)
        if not self.scan_adaptive:
            return quarter
        try:
            load = os.getloadavg()[0]
        except (OSError, AttributeError):
            return quarter
        # Playing a game / rendering: leave the machine alone.
        if load >= cpus * 0.45:
            return 1
        if load >= cpus * 0.20:
            return max(1, quarter // 2)
        return quarter


@dataclass(slots=True)
class Verdict:
    relpath: str
    size: int
    risk: int
    kind: str
    name_risk: int
    content_risk: int
    reasons: list[str] = field(default_factory=list)
    sha256: str = ""
    action: str = "keep"               # keep | quarantine | error
    quarantined_to: str = ""
    clamav: str = ""                   # "", "clean", "infected: Name"
    mode: int = 0
    cached: bool = False               # verdict reused from the scan cache
    type_warning: bool = False         # executable/script type, ClamAV clean
    advisory: bool = False             # keygen/PUA/HackTool signature, not malware

    @property
    def risk_label(self) -> str:
        return {0: "safe", 1: "caution", 2: "danger"}[self.risk]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["risk_label"] = self.risk_label
        return d


@dataclass(slots=True)
class ScanReport:
    root: str
    torrent: str = ""
    started: float = field(default_factory=time.time)
    verdicts: list[Verdict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    clamav_used: bool = False
    report_path: str = ""
    cached: int = 0
    clamav_verified: bool = False
    type_warnings: int = 0
    content_scanned: int = 0
    not_scanned: int = 0
    advisories: int = 0
    chunked_files: int = 0
    prescanned: int = 0
    max_file_mb: int = 0
    workers: int = 1

    @property
    def dangerous(self) -> list[Verdict]:
        return [v for v in self.verdicts if v.risk >= int(Risk.DANGER)]

    @property
    def cautionary(self) -> list[Verdict]:
        return [v for v in self.verdicts if v.risk == int(Risk.CAUTION)]

    @property
    def quarantined(self) -> list[Verdict]:
        return [v for v in self.verdicts if v.action == "quarantine"]

    def summary(self) -> str:
        safe = sum(1 for v in self.verdicts if v.risk == 0)
        lines = [
            f"scanned      : {len(self.verdicts)} file(s) in {self.root}",
            f"safe         : {safe}",
            f"caution      : {len(self.cautionary)}",
            f"danger       : {len(self.dangerous)}",
            f"quarantined  : {len(self.quarantined)}",
            f"type warnings: {self.type_warnings}",
            f"advisories   : {self.advisories} (keygen/PUA, not quarantined)",
            f"content scan : {self.content_scanned}/{len(self.verdicts)} file(s)"
            + (f" ({self.chunked_files} chunked)" if self.chunked_files else ""),
            f"scan workers : {self.workers} (of {os.cpu_count() or 1} cores)",
            f"pre-scanned  : {self.prescanned} (scanned during download)",
            f"not scanned  : {self.not_scanned} (over size limit)",
            f"cached       : {self.cached}",
            f"clamav       : "
            f"{'used, self-test ok' if self.clamav_used and self.clamav_verified else 'not available'}",
        ]
        for v in self.verdicts:
            if v.risk == 0 and v.action == "keep":
                continue
            badge = {0: "ok  ", 1: "WARN", 2: "BLKD"}[v.risk]
            lines.append(f"  {badge} {v.relpath}  [{v.kind}] {v.action}")
            for reason in v.reasons[:4]:
                lines.append(f"        - {reason}")
            if v.clamav.startswith("infected"):
                lines.append(f"        - ClamAV: {v.clamav}")
        for err in self.errors:
            lines.append(f"  ERROR {err}")
        if self.report_path:
            lines.append(f"report       : {self.report_path}")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "root": self.root,
            "torrent": self.torrent,
            "started": self.started,
            "finished": time.time(),
            "clamav_used": self.clamav_used,
            "clamav_verified": self.clamav_verified,
            "cached": self.cached,
            "type_warnings": self.type_warnings,
            "advisories": self.advisories,
            "chunked_files": self.chunked_files,
            "prescanned": self.prescanned,
            "content_scanned": self.content_scanned,
            "not_scanned": self.not_scanned,
            "max_file_mb": self.max_file_mb,
            "workers": self.workers,
            "verdicts": [v.to_dict() for v in self.verdicts],
            "errors": self.errors,
        }


# --------------------------------------------------------------------------
# ClamAV
# --------------------------------------------------------------------------

_CLAM_CANDIDATES = (
    "clamscan",
    "/usr/bin/clamscan",
    "/usr/local/bin/clamscan",
    "/var/lib/flatpak/exports/bin/clamscan",
    r"C:\Program Files\ClamAV\clamscan.exe",
    r"C:\Program Files (x86)\ClamAV\clamscan.exe",
)


def find_clamscan() -> str | None:
    """Locate a usable clamscan binary (vendored copy, host, or flatpak).

    Set TORRENTGUARD_DISABLE_CLAMAV=1 to skip scanning entirely (tests, or a
    user who does not want the extra CPU time).
    """
    if os.environ.get("TORRENTGUARD_DISABLE_CLAMAV", "").lower() in ("1", "true", "yes"):
        return None
    # The bundled engine is the one this app updates and tests; use it before
    # a system/third-party wrapper that may rewrite freshclam's arguments.
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in (("vendor", "clamav", "usr", "bin", "clamscan"),
                ("vendor", "clamav", "bin", "clamscan"),
                ("vendor", "clamav-win", "clamscan.exe"),
                ("vendor", "clamav", "win64", "clamscan.exe")):
        vendored = os.path.join(here, *rel)
        if os.path.isfile(vendored) and os.access(vendored, os.X_OK):
            return vendored
    for cand in _CLAM_CANDIDATES:
        if os.path.isabs(cand):
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        else:
            found = shutil.which(cand)
            if found:
                return found
    return None


def vendored_root(clamscan_path: str) -> str | None:
    """Return the vendored ClamAV root containing this binary, if any."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    target = os.path.normcase(os.path.abspath(clamscan_path))
    for name in ("clamav", "clamav-win"):
        root = os.path.join(here, "vendor", name)
        try:
            if os.path.commonpath(
                    [os.path.normcase(root), target]) == os.path.normcase(root):
                return root
        except ValueError:
            continue
    return None


def clamav_certs_dir(root: str) -> str | None:
    """Certificate directory for a vendored ClamAV tree (Unix or Windows)."""
    for rel in (("etc", "clamav", "certs"), ("certs",)):
        candidate = os.path.join(root, *rel)
        if os.path.isdir(candidate):
            return candidate
    return None


def _clamav_command(clamscan: str, max_file_mb: int = 512) -> list[str]:
    cmd = [clamscan, "--no-summary", "--stdout", "--infected"]
    cap = max_file_mb if max_file_mb > 0 else 1_000_000
    cap = max(1, cap)
    cmd += [f"--max-filesize={cap}M",
            f"--max-scansize={min(cap * 2, 2_000_000)}M",
            f"--pcre-max-filesize={cap}M",
            "--alert-exceeds-max=yes"]
    vendored = vendored_root(clamscan)
    env_db = None
    if vendored is not None:
        certs = clamav_certs_dir(vendored)
        if certs:
            cmd.append("--cvdcertsdir=" + certs)
        env_db = os.path.join(vendored, "db")
    db = os.environ.get("TORRENTGUARD_CLAMDB") or env_db
    if not db:
        try:
            from . import clamupdate
            db = clamupdate.usable_db_dir()
        except Exception:                       # noqa: BLE001
            db = None
    if db and os.path.isdir(db):
        cmd += ["--database", db]
    return cmd

def _definitions_allow_safe() -> bool:
    """Only a successfully updated database may turn a clean scan into SAFE."""
    try:
        from . import clamupdate
        return clamupdate.definitions_ready()
    except Exception:                           # noqa: BLE001
        return False


def _clamav_env(clamscan: str) -> dict:
    env = dict(os.environ)
    vendored = vendored_root(clamscan)
    if vendored is not None and os.name != "nt":
        lib = os.path.join(vendored, "usr", "lib")
        env["LD_LIBRARY_PATH"] = lib + (
            ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    return env


def clamav_scan_paths(paths: list[str], clamscan: str, timeout: float,
                      chunk: int = 250,
                      max_file_mb: int = 512) -> dict[str, str]:
    """Scan many files in as few ClamAV runs as possible.

    Loading a 100 MB signature database costs seconds, so batching matters:
    one `clamscan` call for the whole download instead of one per file.
    """
    results: dict[str, str] = {}
    if os.name == "nt":
        # Windows command lines are limited to 32K characters; long torrent
        # paths add up quickly, so use smaller ClamAV batches there.
        chunk = min(chunk, 16)
    for start in range(0, len(paths), chunk):
        batch = paths[start:start + chunk]
        cmd = _clamav_command(clamscan, max_file_mb) + batch
        try:
            proc = subprocess.run(cmd, capture_output=True,
                                  timeout=timeout or None,
                                  env=_clamav_env(clamscan), check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        skipped = 0
        hard_error = False
        for line in out.splitlines():
            if "ERROR" in line or "Can't open file" in line:
                hard_error = True
            if "FOUND" not in line or ": " not in line:
                continue
            pathpart, _, sigpart = line.rpartition(": ")
            name = sigpart.replace("FOUND", "").strip()
            key = os.path.abspath(pathpart)
            if name.startswith("Heuristics.Limits.Exceeded"):
                results[key] = f"skipped: {name.split('.', 2)[-1]}"[:120]
                skipped += 1
            else:
                results[key] = f"infected: {name}"[:120]
        # --infected prints nothing for clean files.  Exit 0/1 means the run
        # succeeded; exit 2 with limit alerts means oversized files were
        # skipped but the rest were inspected.  Other exits/errors are not
        # treated as clean.
        if proc.returncode in (0, 1) or (proc.returncode == 2
                                         and skipped and not hard_error):
            for path in batch:
                key = os.path.abspath(path)
                if key not in results:
                    results[key] = "clean"
    return results


def _parallel_scan(paths: list[str], clamscan: str, timeout: float,
                   max_file_mb: int, workers: int) -> dict[str, str]:
    if not paths:
        return {}
    workers = max(1, min(workers, len(paths)))
    buckets: list[list[str]] = [[] for _ in range(workers)]
    loads = [0] * workers
    for path in paths:
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        index = min(range(workers), key=lambda i: loads[i])
        buckets[index].append(path)
        loads[index] += size
    if workers == 1:
        return clamav_scan_paths(buckets[0], clamscan, timeout, 250,
                                 max_file_mb)
    from concurrent.futures import ThreadPoolExecutor
    results: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(clamav_scan_paths, bucket, clamscan, timeout,
                               250, max_file_mb)
                   for bucket in buckets]
        for future in futures:
            try:
                results.update(future.result())
            except Exception:                     # noqa: BLE001
                continue
    return results


def _copy_range(src: str, dst: str, start: int, length: int) -> None:
    with open(src, "rb") as source, open(dst, "wb") as target:
        source.seek(start)
        left = length
        while left > 0:
            block = source.read(min(8 * 1024 * 1024, left))
            if not block:
                break
            target.write(block)
            left -= len(block)


def _scan_chunked(path: str, clamscan: str, timeout: float,
                  max_file_mb: int, workers: int,
                  chunk_bytes: int = CHUNK_BYTES,
                  overlap: int = CHUNK_OVERLAP) -> str:
    """Scan a >2 GiB file in overlapping pieces; every byte is inspected.

    ClamAV 1.5 refuses a single file larger than 2 GiB.  Chunking preserves
    full byte coverage (the overlap covers signatures crossing a boundary)
    but cannot reconstruct container-level context across chunks; such files
    are marked "chunked" in the report.
    """
    import tempfile
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        return f"skipped: cannot stat ({exc})"
    step = max(1, chunk_bytes - overlap)
    starts = list(range(0, size, step))
    if starts and starts[-1] + chunk_bytes < size:
        starts.append(size - chunk_bytes)
    temp_dir = tempfile.mkdtemp(prefix="tg-chunks-")
    try:
        for wave_start in range(0, len(starts), workers):
            wave = starts[wave_start:wave_start + workers]
            temp_paths: list[str] = []
            try:
                for index, start in enumerate(wave):
                    temp = os.path.join(temp_dir, f"chunk-{wave_start + index:05d}")
                    _copy_range(path, temp, start,
                                min(chunk_bytes, size - start))
                    temp_paths.append(temp)
                results = _parallel_scan(temp_paths, clamscan, timeout,
                                         max_file_mb, workers)
                for temp in temp_paths:
                    note = results.get(os.path.abspath(temp), "")
                    if note.startswith("infected"):
                        return note
                    if not note.startswith("clean"):
                        return (note or "skipped: chunk scan failed")
            finally:
                for temp in temp_paths:
                    try:
                        os.unlink(temp)
                    except OSError:
                        pass
        return "clean (chunked)"
    finally:
        try:
            import shutil
            shutil.rmtree(temp_dir, ignore_errors=True)
        except OSError:
            pass


def clamav_scan_files(paths: list[str], clamscan: str, timeout: float,
                      max_file_mb: int = 0, workers: int = 0) -> dict[str, str]:
    """Scan every path; >2 GiB files use full-coverage chunking."""
    if not paths:
        return {}
    workers = workers or max(1, (os.cpu_count() or 1) // 4)
    normal: list[str] = []
    huge: list[str] = []
    for path in paths:
        try:
            (huge if os.path.getsize(path) > CLAMAV_MAX_BYTES else normal).append(path)
        except OSError:
            normal.append(path)
    results = _parallel_scan(normal, clamscan, timeout, max_file_mb, workers)
    for path in huge:
        results[os.path.abspath(path)] = _scan_chunked(
            path, clamscan, timeout, max_file_mb, workers)
    return results



def _clamav_scan(path: str, clamscan: str, timeout: float,
                 max_file_mb: int = 512) -> str:
    """Return '', 'clean', 'infected: <name>' or 'skipped: <reason>'."""
    try:
        if os.path.getsize(path) > CLAMAV_MAX_BYTES:
            return "skipped: larger than ClamAV's 2 GiB limit (use scan_download)"
    except OSError:
        pass
    cmd = _clamav_command(clamscan, max_file_mb) + [path]
    try:
        proc = subprocess.run(cmd, capture_output=True,
                              timeout=timeout or None,
                              env=_clamav_env(clamscan), check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    for line in out.splitlines():
        if "FOUND" in line:
            name = line.rsplit(":", 1)[-1].replace("FOUND", "").strip()
            if name.startswith("Heuristics.Limits.Exceeded"):
                return f"skipped: {name.split('.', 2)[-1]}"[:120]
            return f"infected: {name}"[:120]
    if proc.returncode == 0:
        return "clean"
    return ""


# --------------------------------------------------------------------------
# Inspection
# --------------------------------------------------------------------------

def _read_head(path: str, limit: int) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(limit)
    except OSError:
        return b""


def _sha256(path: str) -> str:
    import hashlib
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _archive_findings(path: str, policy: Policy) -> list[str]:
    """Inspect a ZIP-compatible file without extracting it."""
    findings: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            if len(infos) > policy.max_archive_entries:
                findings.append(
                    f"archive holds {len(infos)} entries (limit "
                    f"{policy.max_archive_entries})")
                return findings
            total_uncompressed = sum(i.file_size for i in infos)
            total_compressed = sum(max(1, i.compress_size) for i in infos)
            if total_uncompressed > policy.max_zip_uncompressed:
                findings.append("archive expands to over 8 GiB (bomb guard)")
            if total_compressed and total_uncompressed / total_compressed > policy.max_zip_ratio:
                findings.append(
                    f"archive compression ratio {total_uncompressed / total_compressed:.0f}:1 "
                    "(zip-bomb pattern)")
            names = [i.filename for i in infos]
            for marker in ("vbaproject.bin", "vbaproject.bin/"):
                if any(marker in n.lower() for n in names):
                    findings.append("Office document contains VBA macros "
                                    "(vbaproject.bin)")
                    break
            for marker in ("autoopen", "auto_open", "workbook_open",
                           "document_open"):
                if any(marker in n.lower() for n in names):
                    findings.append("Office document has an auto-run macro entry")
                    break
            danger_inside = [n for n in names
                             if signatures.extension_of(n) in signatures.DANGER_EXTS]
            if danger_inside:
                sample = ", ".join(danger_inside[:4])
                findings.append(
                    f"archive contains {len(danger_inside)} executable/script "
                    f"file(s): {sample}")
            for info in infos:
                mode = (info.external_attr >> 16) & 0o777
                if mode & 0o6000:
                    findings.append(f"archive member has setuid/setgid bits: {info.filename}")
                    break
                if not info.is_dir() and info.filename.startswith(("/", "..")):
                    findings.append("archive contains absolute or traversing paths")
                    break
    except zipfile.BadZipFile:
        findings.append("file claims to be a ZIP archive but its structure is corrupt")
    except (OSError, ValueError):
        findings.append("archive could not be inspected safely")
    return findings


def clamav_advisory(name: str) -> bool:
    """True for signatures that are not confirmed malware.

    Keygens, PUA, HackTool/Riskware tools and generic heuristic hits are
    reported and kept, not quarantined.  Signature names in a real malware
    family (Trojan/Worm/Virus/Backdoor/Rootkit/Ransom/...) remain malware.
    """
    low = name.lower()
    if any(tag in low for tag in ("keygen", "pua", "hacktool", "riskware",
                                  "unwanted", "tool.")):
        return True
    if low.startswith("heuristics.") and not low.startswith(
            "heuristics.limits."):
        return True
    return False


def scan_file(path: str, relpath: str, policy: Policy, *,
              clamscan: str | None = None,
              clamav_note: str | None = None) -> Verdict:
    """Assess one file. Never follows symlinks, never executes anything."""
    findings: list[str] = []
    escalate = False          # set only by rules that genuinely mean "dangerous"
    try:
        st = os.lstat(path)
    except OSError as exc:
        return Verdict(relpath=relpath, size=0, risk=int(Risk.CAUTION),
                       kind="unknown", name_risk=0, content_risk=0,
                       reasons=[f"cannot stat file: {exc}"], action="error")

    if stat.S_ISLNK(st.st_mode):
        escalate = True
        findings.append("file is a symlink (torrents should never contain one)")
        return Verdict(relpath=relpath, size=0, risk=int(Risk.DANGER),
                       kind="symlink", name_risk=0, content_risk=0,
                       reasons=findings, action="quarantine", mode=0o777)

    if not stat.S_ISREG(st.st_mode):
        escalate = True
        findings.append("not a regular file (device, socket or fifo)")
        return Verdict(relpath=relpath, size=0, risk=int(Risk.DANGER),
                       kind="special", name_risk=0, content_risk=0,
                       reasons=findings, action="quarantine", mode=0o777)

    name_assessment: Assessment = signatures.classify_filename(relpath)
    findings.extend(name_assessment.reasons)

    size = st.st_size
    content_assessment = Assessment(risk=Risk.SAFE, kind=name_assessment.kind)
    if size > 0:
        head = _read_head(path, min(SNIFF_LIMIT, size))
        content_assessment = signatures.sniff(head)
        if content_assessment.risk >= Risk.CAUTION:
            findings.extend(content_assessment.reasons)
        # extension/content disagreement is itself a red flag
        ext = signatures.extension_of(relpath)
        content_kind = content_assessment.kind
        if (name_assessment.kind in ("media", "image", "text")
                and content_kind in ("executable", "script")):
            escalate = True
            findings.append(
                f"disguised file: named .{ext or 'no-ext'} but contains an "
                f"{content_kind} signature")

    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o6000:
        escalate = True
        findings.append("file has setuid/setgid bits set")

    ext = signatures.extension_of(relpath)
    if ext in signatures.ARCHIVE_EXTS or ext in ("docx", "xlsx", "pptx",
                                                 "docm", "xlsm", "pptm", "jar",
                                                 "apk", "epub"):
        if policy.deep_scan_archives:
            archive_hits = _archive_findings(path, policy)
            if archive_hits:
                escalate = True
                findings.extend(archive_hits)
    elif ext in ("pdf",) and size <= DEEP_LIMIT:
        body = _read_head(path, min(DEEP_LIMIT, size))
        for needle, label in ((b"/JavaScript", "PDF contains JavaScript"),
                              (b"/JS", "PDF references JavaScript"),
                              (b"/Launch", "PDF can launch an external program"),
                              (b"/OpenAction", "PDF runs an action on open"),
                              (b"/EmbeddedFile", "PDF embeds another file"),
                              (b"/RichMedia", "PDF embeds Flash/media")):
            if needle in body and label not in findings:
                escalate = True
                findings.append(label)

    risk = max(name_assessment.risk, content_assessment.risk)
    if escalate:
        risk = Risk.DANGER

    clam_note = ""
    if clamav_note is not None:
        clam_note = clamav_note
    elif clamscan and size > 0:
        clam_note = _clamav_scan(path, clamscan, policy.clamav_timeout,
                                 policy.clamav_max_file_mb)
    type_warning = False
    advisory = False
    if clam_note.startswith("infected"):
        signature = clam_note.split(":", 1)[-1].strip()
        if clamav_advisory(signature) and not escalate:
            advisory = True
            type_warning = (name_assessment.kind in ("executable", "script")
                            or content_assessment.kind in ("executable", "script"))
            findings.append(
                f"ClamAV advisory: {signature} — keygen/PUA/tool signature, "
                f"not confirmed malware; kept")
            if _definitions_allow_safe():
                risk = Risk.SAFE
            else:
                risk = Risk.CAUTION
                findings.append("ClamAV definitions have not been updated; "
                                "advisory result is not treated as safe")
        else:
            risk = Risk.DANGER
            escalate = True
            findings.append(f"ClamAV detected {signature}")
    elif clam_note.startswith("skipped"):
        findings.append("ClamAV did not inspect the content: "
                        + clam_note.removeprefix("skipped: ")
                        + " (size scan limit)")
    elif clam_note.startswith("clean") and not escalate:
        # A real content scan is the authority for malware.  Type-based and
        # "unknown extension" rules are advisory once ClamAV has looked at
        # the bytes; only structural findings (disguised file, setuid, archive
        # payloads, PDF actions, symlink) keep their danger rating.
        type_warning = (name_assessment.kind in ("executable", "script")
                        or content_assessment.kind in ("executable", "script"))
        if risk >= Risk.CAUTION:
            if type_warning:
                findings.append("executable/script type — ClamAV found no "
                                "malware; flagged as a type warning")
            else:
                findings.append("unrecognised extension — ClamAV found no "
                                "malware in the content")
        if _definitions_allow_safe():
            risk = Risk.SAFE
        else:
            risk = Risk.CAUTION
            findings.append("ClamAV definitions have not been updated; "
                            "clean result is not treated as safe")

    verdict = Verdict(
        relpath=relpath, size=size, risk=int(risk),
        kind=content_assessment.kind if content_assessment.kind != "unknown"
        else name_assessment.kind,
        name_risk=int(name_assessment.risk), content_risk=int(content_assessment.risk),
        reasons=findings, sha256=_sha256(path) if size <= HASH_LIMIT else "",
        clamav=clam_note, mode=mode, type_warning=type_warning,
        advisory=advisory,
    )
    return verdict


# --------------------------------------------------------------------------
# Policy application
# --------------------------------------------------------------------------

def quarantine_dir(root: str) -> str:
    path = os.path.join(root, QUARANTINE_DIRNAME)
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _unique_target(directory: str, relpath: str) -> str:
    base = relpath.replace("/", "__").replace("\\", "_")
    target = os.path.join(directory, base)
    stem, ext = os.path.splitext(target)
    n = 1
    while os.path.exists(target):
        target = f"{stem}-{n}{ext}"
        n += 1
    return target


def _sidecar(path: str, verdict: Verdict) -> None:
    try:
        with open(path + ".json", "w", encoding="utf-8") as fh:
            json.dump(verdict.to_dict(), fh, indent=2)
        os.chmod(path + ".json", 0o600)
    except OSError:
        pass


def _quarantine(root: str, verdict: Verdict, path: str) -> None:
    qdir = quarantine_dir(root)
    verdict.action = "quarantine"
    if os.path.islink(path):
        # Never chmod or follow a symlink: record where it pointed and drop it.
        try:
            target_of = os.readlink(path)
        except OSError:
            target_of = "<unreadable>"
        try:
            os.unlink(path)
        except OSError as exc:
            verdict.action = "error"
            verdict.reasons.append(f"could not remove symlink: {exc}")
            return
        verdict.reasons.append(f"symlink removed; it pointed at {target_of!r}")
        _sidecar(os.path.join(qdir, _unique_target(qdir, verdict.relpath)), verdict)
        return
    target = _unique_target(qdir, verdict.relpath)
    try:
        os.chmod(path, 0o600)          # make it movable/lockable
        shutil.move(path, target)
        os.chmod(target, 0o000)        # unreadable, unrunnable
    except OSError as exc:
        verdict.action = "error"
        verdict.reasons.append(f"quarantine failed: {exc}")
        return
    verdict.quarantined_to = target
    _sidecar(target, verdict)


def apply_policy(root: str, verdict: Verdict, path: str, policy: Policy) -> None:
    should_quarantine = (
        (verdict.risk >= int(Risk.DANGER) and policy.quarantine_danger)
        or (verdict.risk == int(Risk.CAUTION) and policy.quarantine_caution)
        or verdict.action == "error"
    )
    if should_quarantine and os.path.lexists(path):
        _quarantine(root, verdict, path)
        return
    if policy.strip_exec and os.path.exists(path) and not os.path.islink(path):
        try:
            mode = os.stat(path).st_mode & 0o777
            os.chmod(path, mode & ~0o111)
            verdict.mode = os.stat(path).st_mode & 0o777
        except OSError:
            pass


@dataclass(slots=True)
class QuarantineEntry:
    root: str
    name: str
    path: str
    relpath: str
    risk: int
    reasons: list[str]
    size: int
    has_file: bool
    clamav: str = ""
    type_warning: bool = False

    @property
    def risk_label(self) -> str:
        return {0: "safe", 1: "caution", 2: "danger"}.get(self.risk, "unknown")


def quarantine_roots(root: str, recursive: bool = False) -> list[str]:
    """Quarantine directories under root (the root one, or all of them)."""
    direct = os.path.join(root, QUARANTINE_DIRNAME)
    if not recursive:
        return [direct] if os.path.isdir(direct) else []
    found = []
    for dirpath, dirnames, _files in os.walk(root):
        if QUARANTINE_DIRNAME in dirnames:
            found.append(os.path.join(dirpath, QUARANTINE_DIRNAME))
            dirnames.remove(QUARANTINE_DIRNAME)
    return found


def list_quarantine(root: str, recursive: bool = False) -> list[QuarantineEntry]:
    entries: list[QuarantineEntry] = []
    for qdir in quarantine_roots(root, recursive=recursive):
        owner = os.path.dirname(qdir)
        try:
            names = sorted(os.listdir(qdir))
        except OSError:
            continue
        seen = set()
        for name in names:
            if name.endswith(".json"):
                continue
            path = os.path.join(qdir, name)
            sidecar = path + ".json"
            data = {}
            try:
                with open(sidecar, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                data = {}
            seen.add(name)
            entries.append(QuarantineEntry(
                root=owner, name=name, path=path,
                relpath=str(data.get("relpath") or name),
                risk=int(data.get("risk", 2)),
                reasons=list(data.get("reasons") or []),
                size=os.path.getsize(path) if os.path.isfile(path) else 0,
                has_file=os.path.isfile(path),
                clamav=str(data.get("clamav") or ""),
                type_warning=bool(data.get("type_warning", False)),
            ))
        for name in names:
            if name.endswith(".json") and name[:-5] not in seen:
                path = os.path.join(qdir, name[:-5])
                try:
                    with open(os.path.join(qdir, name), encoding="utf-8") as fh:
                        data = json.load(fh)
                except (OSError, ValueError):
                    data = {}
                entries.append(QuarantineEntry(
                    root=owner, name=name[:-5], path=path,
                    relpath=str(data.get("relpath") or name[:-5]),
                    risk=int(data.get("risk", 2)),
                    reasons=list(data.get("reasons") or []),
                    size=0, has_file=False,
                    clamav=str(data.get("clamav") or ""),
                    type_warning=bool(data.get("type_warning", False))))
    return entries


def restore_quarantine(root: str, name: str) -> tuple[bool, str]:
    """Move one quarantined file back, without execute permission."""
    if not name or os.path.basename(name) != name or name in (".", ".."):
        return False, "invalid quarantine name"
    qdir = os.path.join(root, QUARANTINE_DIRNAME)
    source = os.path.join(qdir, name)
    sidecar = source + ".json"
    if not os.path.isfile(source):
        return False, "no quarantined data for this entry"
    try:
        with open(sidecar, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False, "missing or unreadable quarantine metadata"
    relpath = str(data.get("relpath") or "").strip()
    if not relpath:
        return False, "quarantine metadata has no original path"
    dest = os.path.normpath(os.path.join(root, relpath))
    base = os.path.normpath(root) + os.sep
    if not dest.startswith(base):
        return False, "refusing to restore outside the download folder"
    if os.path.lexists(dest):
        return False, f"destination already exists: {relpath}"
    try:
        os.chmod(source, 0o600)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(source, dest)
        os.chmod(dest, 0o600)      # never restore execute bits
    except OSError as exc:
        return False, f"restore failed: {exc}"
    try:
        os.unlink(sidecar)
    except OSError:
        pass
    return True, relpath


def _looks_structural(reasons: list[str]) -> bool:
    markers = ("disguised", "symlink", "setuid", "setgid", "not a regular",
               "archive", "embedded", "PDF", "JavaScript", "can launch",
               "runs an action")
    text = " ".join(reasons).lower()
    return any(marker.lower() in text for marker in markers)


def restore_clean_quarantine(root: str, recursive: bool = False
                             ) -> tuple[int, list[str]]:
    """Restore quarantined files that ClamAV explicitly reported clean.

    Structural findings (disguise, symlinks, archive payloads, PDF actions)
    are not restored by this convenience action; they need a deliberate
    per-file restore.
    """
    restored = 0
    failures: list[str] = []
    for entry in list_quarantine(root, recursive=recursive):
        if entry.clamav != "clean" or not entry.has_file:
            continue
        if _looks_structural(entry.reasons):
            failures.append(f"{entry.relpath}: structural finding kept")
            continue
        ok, message = restore_quarantine(entry.root, entry.name)
        if ok:
            restored += 1
        else:
            failures.append(f"{entry.relpath}: {message}")
    return restored, failures


def delete_quarantine(root: str, name: str) -> tuple[bool, str]:
    if not name or os.path.basename(name) != name or name in (".", ".."):
        return False, "invalid quarantine name"
    qdir = os.path.join(root, QUARANTINE_DIRNAME)
    source = os.path.join(qdir, name)
    sidecar = source + ".json"
    removed = False
    try:
        if os.path.lexists(source):
            try:
                os.chmod(source, 0o600)
            except OSError:
                pass
            os.unlink(source)
            removed = True
        if os.path.lexists(sidecar):
            os.unlink(sidecar)
            removed = True
    except OSError as exc:
        return False, f"delete failed: {exc}"
    return (True, "deleted") if removed else (False, "nothing to delete")


SCAN_CACHE_FILE = "scan-cache.json"
SCAN_CACHE_VERSION = 3


def _cache_path(root: str) -> str:
    return os.path.join(root, REPORT_DIRNAME, SCAN_CACHE_FILE)


def _definitions_stamp() -> str:
    """Identify the current ClamAV database so a cache cannot survive an update."""
    try:
        from . import clamupdate
        status = clamupdate.load_status()
        return f"{status.get('last_success') or ''}|{status.get('date_text') or ''}"
    except Exception:                           # noqa: BLE001
        return ""


def _load_cache(root: str) -> dict:
    try:
        with open(_cache_path(root), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if data.get("__version__") != SCAN_CACHE_VERSION:
        return {}            # old heuristics: force a real re-scan
    if data.get("__stamp__") != _definitions_stamp():
        return {}            # new signatures: unchanged files must be rechecked
    data.pop("__version__", None)
    data.pop("__stamp__", None)
    return data


def _save_cache(root: str, cache: dict) -> None:
    try:
        rdir = os.path.join(root, REPORT_DIRNAME)
        os.makedirs(rdir, mode=0o700, exist_ok=True)
        path = _cache_path(root)
        tmp = path + ".tmp"
        payload = dict(cache)
        payload["__version__"] = SCAN_CACHE_VERSION
        payload["__stamp__"] = _definitions_stamp()
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        pass


EICAR_BYTES = (b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-"
               b"TEST-FILE!$H+H*")


def _write_eicar() -> str:
    import tempfile
    fd, path = tempfile.mkstemp(prefix="tg-eicar-", suffix=".com")
    with os.fdopen(fd, "wb") as fh:
        fh.write(EICAR_BYTES)
    os.chmod(path, 0o600)
    return path


def clamav_self_test(clamscan: str, timeout: float = 30.0) -> tuple[bool, str]:
    """Prove the engine + database detect a known test file (EICAR)."""
    path = _write_eicar()
    try:
        note = _clamav_scan(path, clamscan, timeout)
        return note.startswith("infected"), note
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _tally(report: ScanReport, verdict: Verdict) -> None:
    if verdict.type_warning:
        report.type_warnings += 1
    if verdict.advisory:
        report.advisories += 1
    if "chunked" in verdict.clamav:
        report.chunked_files += 1
    if verdict.clamav.startswith(("clean", "infected")):
        report.content_scanned += 1
    elif verdict.clamav.startswith("skipped"):
        report.not_scanned += 1


def scan_download(root: str, meta: MetaInfo | None = None, *,
                  policy: Policy | None = None,
                  progress=None, incremental: bool = False,
                  prescanned: dict[str, Verdict] | None = None,
                  only_files: list[str] | None = None) -> ScanReport:
    """Scan everything under `root`, apply the policy, write a JSON report.

    `only_files` limits the scan to those paths (used when the user selects a
    single file); `root` is then their parent so quarantine/report locations
    stay together.
    """
    policy = policy or Policy()
    report = ScanReport(root=root, torrent=meta.name if meta else "",
                        max_file_mb=policy.clamav_max_file_mb,
                        workers=policy.effective_workers())
    clamscan = policy.effective_clamav()
    report.clamav_used = bool(clamscan)
    eicar_path = _write_eicar() if clamscan else ""

    entries: list[tuple[str, str]] = []
    if only_files is not None:
        for path in only_files:
            if os.path.lexists(path):
                entries.append((os.path.abspath(path),
                                os.path.basename(path)))
    elif meta is not None:
        for f in meta.files:
            if f.length == 0 and not f.selected:
                continue
            path = f.local_path(root)
            if os.path.lexists(path):
                entries.append((path, f.relpath))
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".torrentguard")]
            for name in filenames:
                path = os.path.join(dirpath, name)
                entries.append((path, os.path.relpath(path, root)))

    cache = _load_cache(root) if incremental and only_files is None else {}
    skipped: dict[str, dict] = {}
    if incremental:
        for path, relpath in entries:
            info = cache.get(relpath)
            if not isinstance(info, dict):
                continue
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if (st.st_size == info.get("size")
                    and st.st_mtime_ns == info.get("mtime_ns")):
                skipped[path] = info

    if progress:
        total_bytes = 0
        for path, _rel in entries:
            try:
                total_bytes += os.path.getsize(path)
            except OSError:
                pass
        phase = (f"content scan: {len(entries)} file(s), "
                 f"{total_bytes / (1 << 30):.1f} GiB, "
                 f"{policy.effective_workers()} workers — large files take time")
        progress(0, len(entries), Verdict(
            relpath=phase, size=0, risk=0, kind="scan", name_risk=0,
            content_risk=0, reasons=[]))
    clam_notes: dict[str, str] = {}
    if clamscan:
        regular = [p for p, _ in entries if os.path.isfile(p)
                   and not os.path.islink(p) and p not in skipped]
        batch = regular + ([eicar_path] if eicar_path else [])
        if batch:
            clam_notes = clamav_scan_files(
                batch, clamscan, policy.clamav_timeout,
                max_file_mb=policy.clamav_max_file_mb,
                workers=policy.effective_workers())
        if eicar_path:
            note = clam_notes.pop(os.path.abspath(eicar_path), "")
            report.clamav_verified = note.startswith("infected")
            if not report.clamav_verified:
                report.errors.append(
                    "ClamAV self-test failed ("
                    + (note or "EICAR not detected")
                    + "); falling back to type rules only")
                clamscan = None
                clam_notes = {}
                report.clamav_used = False
            try:
                os.unlink(eicar_path)
            except OSError:
                pass
            eicar_path = ""
    new_cache: dict[str, dict] = {}
    total = len(entries)
    for index, (path, relpath) in enumerate(entries):
        if prescanned and relpath in prescanned:
            verdict = prescanned[relpath]
            report.prescanned += 1
            _tally(report, verdict)
            report.verdicts.append(verdict)
            if progress:
                progress(index + 1, total, verdict)
            continue
        if path in skipped:
            info = skipped[path]
            verdict = Verdict(
                relpath=relpath, size=int(info.get("size", 0)),
                risk=int(info.get("risk", 0)), kind=info.get("kind", "cached"),
                name_risk=0, content_risk=0,
                reasons=["unchanged since last scan (cached)"],
                mode=int(info.get("mode", 0)), cached=True,
                type_warning=bool(info.get("type_warning", False)),
                advisory=bool(info.get("advisory", False)),
                clamav=str(info.get("clamav") or ""))
            report.cached += 1
            if verdict.type_warning:
                report.type_warnings += 1
            try:
                st = os.lstat(path)
                new_cache[relpath] = {
                    "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                    "risk": verdict.risk, "kind": verdict.kind,
                    "mode": verdict.mode,
                    "type_warning": verdict.type_warning,
                    "advisory": verdict.advisory,
                    "clamav": verdict.clamav,
                }
            except OSError:
                pass
        else:
            note = clam_notes.get(os.path.abspath(path))
            verdict = scan_file(path, relpath, policy, clamscan=clamscan,
                                clamav_note=note)
            apply_policy(root, verdict, path, policy)
            try:
                st = os.lstat(path) if os.path.lexists(path) else None
                if st is not None and not os.path.islink(path):
                    new_cache[relpath] = {
                        "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                        "risk": verdict.risk, "kind": verdict.kind,
                        "mode": verdict.mode,
                        "type_warning": verdict.type_warning,
                        "advisory": verdict.advisory,
                        "clamav": verdict.clamav,
                    }
            except OSError:
                pass
        _tally(report, verdict)
        report.verdicts.append(verdict)
        if progress is not None:
            try:
                progress(index + 1, total, verdict)
            except Exception:
                pass

    # Files the live scanner quarantined are gone from `entries`, but their
    # verdicts still belong in the final report.  Otherwise a malware finding
    # during download would disappear from the end-of-job scan summary.
    if prescanned:
        seen_relpaths = {v.relpath for v in report.verdicts}
        for relpath, verdict in prescanned.items():
            if relpath in seen_relpaths:
                continue
            report.prescanned += 1
            _tally(report, verdict)
            report.verdicts.append(verdict)

    if eicar_path:
        try:
            os.unlink(eicar_path)
        except OSError:
            pass
    if only_files is None:
        _save_cache(root, new_cache)
    report.report_path = _write_report(root, report)
    return report


def _write_report(root: str, report: ScanReport) -> str:
    try:
        rdir = os.path.join(root, REPORT_DIRNAME)
        os.makedirs(rdir, mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(rdir, f"scan-{stamp}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(report.to_dict(), fh, indent=2)
        os.chmod(path, 0o600)
        return path
    except OSError:
        return ""
