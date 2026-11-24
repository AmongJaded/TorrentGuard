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
from typing import Iterable

from . import signatures
from .metainfo import MetaInfo
from .signatures import Assessment, Risk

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
    clamav_timeout: float = 120.0
    max_archive_entries: int = 5000
    max_zip_ratio: int = 250
    max_zip_uncompressed: int = 8 * 1024 * 1024 * 1024

    def effective_clamav(self) -> str | None:
        return self.clamav if self.clamav is not None else find_clamscan()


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

    def to_dict(self) -> dict:
        d = asdict(self)
        d["risk_label"] = {0: "safe", 1: "caution", 2: "danger"}[self.risk]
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
)


def find_clamscan() -> str | None:
    """Locate a usable clamscan binary (host, flatpak, or vendored copy).

    Set TORRENTGUARD_DISABLE_CLAMAV=1 to skip scanning entirely (tests, or a
    user who does not want the extra CPU time).
    """
    if os.environ.get("TORRENTGUARD_DISABLE_CLAMAV", "").lower() in ("1", "true", "yes"):
        return None
    for cand in _CLAM_CANDIDATES:
        if os.path.isabs(cand):
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        else:
            found = shutil.which(cand)
            if found:
                return found
    # a copy extracted by tools/install_clamav.sh (Arch package layout first)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in (("vendor", "clamav", "usr", "bin", "clamscan"),
                ("vendor", "clamav", "bin", "clamscan")):
        vendored = os.path.join(here, *rel)
        if os.path.isfile(vendored) and os.access(vendored, os.X_OK):
            return vendored
    return None


def vendored_root(clamscan_path: str) -> str | None:
    """Return vendor/clamav when the binary is our extracted copy."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    root = os.path.join(here, "vendor", "clamav")
    try:
        if os.path.commonpath([root, os.path.abspath(clamscan_path)]) == root:
            return root
    except ValueError:
        return None
    return None


def _clamav_command(clamscan: str) -> list[str]:
    cmd = [clamscan, "--no-summary", "--stdout", "--infected"]
    vendored = vendored_root(clamscan)
    env_db = None
    if vendored is not None:
        certs = os.path.join(vendored, "etc", "clamav", "certs")
        if os.path.isdir(certs):
            cmd.append("--cvdcertsdir=" + certs)
        env_db = os.path.join(vendored, "db")
    db = os.environ.get("TORRENTGUARD_CLAMDB") or env_db
    if db and os.path.isdir(db):
        cmd += ["--database", db]
    return cmd


def _clamav_env(clamscan: str) -> dict:
    env = dict(os.environ)
    vendored = vendored_root(clamscan)
    if vendored is not None:
        lib = os.path.join(vendored, "usr", "lib")
        env["LD_LIBRARY_PATH"] = lib + (
            ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    return env


def clamav_scan_paths(paths: list[str], clamscan: str, timeout: float,
                      chunk: int = 250) -> dict[str, str]:
    """Scan many files in as few ClamAV runs as possible.

    Loading a 100 MB signature database costs seconds, so batching matters:
    one `clamscan` call for the whole download instead of one per file.
    """
    results: dict[str, str] = {}
    for start in range(0, len(paths), chunk):
        batch = paths[start:start + chunk]
        cmd = _clamav_command(clamscan) + batch
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                                  env=_clamav_env(clamscan), check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        for line in out.splitlines():
            if "FOUND" not in line or ": " not in line:
                continue
            pathpart, _, sigpart = line.rpartition(": ")
            name = sigpart.replace("FOUND", "").strip()
            results[os.path.abspath(pathpart)] = f"infected: {name}"[:120]
        # With --infected, clean files print nothing at all; and a single
        # detection makes the exit code 1.  So "not listed" means clean
        # whenever the run itself succeeded (0 = clean, 1 = infected found).
        if proc.returncode in (0, 1):
            for path in batch:
                key = os.path.abspath(path)
                if key not in results:
                    results[key] = "clean"
    return results


def _clamav_scan(path: str, clamscan: str, timeout: float) -> str:
    """Return '', 'clean', or 'infected: <name>' for one file."""
    cmd = _clamav_command(clamscan) + [path]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              env=_clamav_env(clamscan), check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    for line in out.splitlines():
        if "FOUND" in line:
            name = line.rsplit(":", 1)[-1].replace("FOUND", "").strip()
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
        clam_note = _clamav_scan(path, clamscan, policy.clamav_timeout)
    type_warning = False
    if clam_note.startswith("infected"):
        risk = Risk.DANGER
        escalate = True
        findings.append(f"ClamAV detected {clam_note.split(':', 1)[-1].strip()}")
    elif clam_note == "clean" and not escalate:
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
        risk = Risk.SAFE

    verdict = Verdict(
        relpath=relpath, size=size, risk=int(risk),
        kind=content_assessment.kind if content_assessment.kind != "unknown"
        else name_assessment.kind,
        name_risk=int(name_assessment.risk), content_risk=int(content_assessment.risk),
        reasons=findings, sha256=_sha256(path) if size <= HASH_LIMIT else "",
        clamav=clam_note, mode=mode, type_warning=type_warning,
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
SCAN_CACHE_VERSION = 2


def _cache_path(root: str) -> str:
    return os.path.join(root, REPORT_DIRNAME, SCAN_CACHE_FILE)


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
    data.pop("__version__", None)
    return data


def _save_cache(root: str, cache: dict) -> None:
    try:
        rdir = os.path.join(root, REPORT_DIRNAME)
        os.makedirs(rdir, mode=0o700, exist_ok=True)
        path = _cache_path(root)
        tmp = path + ".tmp"
        payload = dict(cache)
        payload["__version__"] = SCAN_CACHE_VERSION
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


def scan_download(root: str, meta: MetaInfo | None = None, *,
                  policy: Policy | None = None,
                  progress=None, incremental: bool = False) -> ScanReport:
    """Scan everything under `root`, apply the policy, write a JSON report."""
    policy = policy or Policy()
    report = ScanReport(root=root, torrent=meta.name if meta else "")
    clamscan = policy.effective_clamav()
    report.clamav_used = bool(clamscan)
    eicar_path = _write_eicar() if clamscan else ""

    entries: list[tuple[str, str]] = []
    if meta is not None:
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

    cache = _load_cache(root) if incremental else {}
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

    clam_notes: dict[str, str] = {}
    if clamscan:
        regular = [p for p, _ in entries if os.path.isfile(p)
                   and not os.path.islink(p) and p not in skipped]
        batch = regular + ([eicar_path] if eicar_path else [])
        if batch:
            clam_notes = clamav_scan_paths(batch, clamscan,
                                           policy.clamav_timeout)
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
        if path in skipped:
            info = skipped[path]
            verdict = Verdict(
                relpath=relpath, size=int(info.get("size", 0)),
                risk=int(info.get("risk", 0)), kind=info.get("kind", "cached"),
                name_risk=0, content_risk=0,
                reasons=["unchanged since last scan (cached)"],
                mode=int(info.get("mode", 0)), cached=True,
                type_warning=bool(info.get("type_warning", False)))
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
                    }
            except OSError:
                pass
        if verdict.type_warning:
            report.type_warnings += 1
        report.verdicts.append(verdict)
        if progress is not None:
            try:
                progress(index + 1, total, verdict)
            except Exception:
                pass

    if eicar_path:
        try:
            os.unlink(eicar_path)
        except OSError:
            pass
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
