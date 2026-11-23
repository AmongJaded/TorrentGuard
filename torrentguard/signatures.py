"""File-type signatures and risk classification.

The whole point of TorrentGuard is that the *bytes* decide, not the name.
A file called `holiday-photo.jpg` that starts with `MZ` is a Windows
executable, and a file called `movie.mkv` that starts with `#!/bin/sh` is a
script.  Two independent checks run:

  * `classify_filename()` -- name-only, used for the pre-flight report before
    anything is downloaded (so you can refuse a torrent full of `.exe`).
  * `sniff()`             -- magic-number check on the first bytes on disk,
    used after download (so a mislabelled file is still caught).

Risk levels are ordered so callers can use `>=`:

    SAFE    -- media, text, images: nothing executes from opening it
    CAUTION -- documents/archives that *can* carry exploits or hidden payloads
    DANGER  -- things that execute, install, or auto-run
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from enum import IntEnum

__all__ = [
    "Risk",
    "Kind",
    "Assessment",
    "classify_filename",
    "sniff",
    "extension_of",
    "is_executable_bits",
]


class Risk(IntEnum):
    SAFE = 0
    CAUTION = 1
    DANGER = 2

    @property
    def label(self) -> str:
        return {0: "safe", 1: "caution", 2: "danger"}[int(self)]


class Kind:
    """Coarse content family, for reporting and deep scanning."""

    MEDIA = "media"
    IMAGE = "image"
    TEXT = "text"
    DOCUMENT = "document"
    ARCHIVE = "archive"
    DISKIMAGE = "diskimage"
    EXECUTABLE = "executable"
    SCRIPT = "script"
    INSTALLER = "installer"
    FONT = "font"
    DATABASE = "database"
    UNKNOWN = "unknown"


@dataclass(slots=True)
class Assessment:
    risk: Risk = Risk.SAFE
    kind: str = Kind.UNKNOWN
    reasons: list[str] = field(default_factory=list)

    def worse(self, other: "Assessment") -> "Assessment":
        if other.risk > self.risk:
            return other
        return self


# --------------------------------------------------------------------------
# Extension tables
# --------------------------------------------------------------------------

DANGER_EXTS = {
    # Windows executables / loaders
    "exe", "com", "pif", "scr", "cpl", "msc", "msi", "msp", "mst", "gadget",
    "dll", "sys", "drv", "ocx", "cpl", "efi", "xll", "xla", "xlam",
    # shortcuts / registry / autorun
    "lnk", "url", "reg", "inf", "job", "scf", "application", "appref-ms",
    # scripts
    "bat", "cmd", "ps1", "psm1", "psd1", "ps1xml", "vbs", "vbe", "js", "jse",
    "wsf", "wsh", "wsc", "hta", "htc", "sh", "bash", "zsh", "csh", "ksh",
    "command", "tool", "workflow", "term", "py", "pyw", "pl", "rb", "lua",
    "jar", "class", "pyc", "pyd", "so",
    # mobile / packages
    "apk", "dex", "iphoneos", "ipa", "xap", "crx", "deb", "rpm", "pkg",
    "dmg", "flatpak", "snap", "appimage",
    # misc auto-open
    "msix", "msixbundle", "appx", "appxbundle", "chm", "hlp",
}

CAUTION_EXTS = {
    # archives that can contain anything
    "zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "tbz2", "xz", "txz",
    "zst", "cab", "arj", "lzh", "ace", "iso", "img", "vhd", "vhdx", "vmdk",
    "qcow2", "wim", "swm", "dmg", "bin", "cue", "nrg", "mdf",
    # documents that can carry macros / exploits / links
    "docm", "dotm", "xlsm", "xltm", "pptm", "potm", "ppam", "sldm",
    "doc", "dot", "xls", "xlt", "ppt", "pot", "rtf", "pdf", "html", "htm",
    "xhtml", "svg", "xml", "xsl", "xslt", "eml", "msg", "oft",
    "odt", "ods", "odp", "odg", "epub", "mobi", "azw3", "fb2",
    "swf", "flv", "m3u", "m3u8", "pls", "desktop",
}

SAFE_EXTS = {
    # video
    "mp4", "m4v", "mkv", "webm", "avi", "mov", "mpg", "mpeg", "ts", "m2ts",
    "vob", "wmv", "flv", "3gp", "ogv",
    # audio
    "mp3", "flac", "ogg", "opus", "m4a", "aac", "wav", "wma", "ape", "aiff",
    "alac", "mid", "midi",
    # images
    "jpg", "jpeg", "png", "gif", "webp", "bmp", "tif", "tiff", "heic", "avif",
    "ico", "psd", "xcf",
    # text / subtitles
    "txt", "md", "nfo", "srt", "ass", "ssa", "sub", "idx", "vtt", "log",
    "csv", "json", "yaml", "yml", "toml", "ini", "cfg",
    # fonts
    "ttf", "otf", "woff", "woff2",
    # ebooks that are actually text/img
    "cbr", "cbz",
}

# Extension groups used by the deep (post-download) scanner.
ARCHIVE_EXTS = {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "tbz2", "xz",
                "txz", "zst", "cab", "arj", "lzh", "ace"}
MEDIA_EXTS = set(SAFE_EXTS) | {"flv", "iso", "img"}

# Strongly suspicious: an executable extension hidden behind a benign one.
BENIGN_LOOKING = {"jpg", "jpeg", "png", "gif", "mp4", "mkv", "avi", "mp3",
                  "pdf", "doc", "docx", "xls", "xlsx", "txt", "zip", "rar",
                  "jpg", "png", "webp", "mov", "wav", "flac", "iso", "img"}

# Unicode characters used to disguise a real extension.
BIDI_TRICKS = {
    0x202A, 0x202B, 0x202C, 0x202D, 0x202E,  # LRE RLE PDF LRO RLO
    0x2066, 0x2067, 0x2068, 0x2069,          # LRI RLI FSI PDI
    0x200E, 0x200F,                          # LRM RLM
    0x061C,                                  # ALM
}
ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0xFEFF, 0x2060, 0x00AD}

# Windows reserved device names (a file named "CON" or "NUL.txt" is trouble).
WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def extension_of(name: str) -> str:
    """Last extension, lowercased, without the dot ('' when there is none)."""
    base = name.rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    ext = base.rsplit(".", 1)[1].strip().lower()
    if not ext or not all(c.isalnum() or c in "-_+" for c in ext):
        return ""
    return ext


def _name_is_suspicious(name: str) -> list[str]:
    """Name-level heuristics that apply regardless of extension."""
    reasons: list[str] = []
    for ch in name:
        cp = ord(ch)
        if cp in BIDI_TRICKS:
            reasons.append("contains a right-to-left override (hides the real extension)")
            break
    for ch in name:
        if ord(ch) in ZERO_WIDTH:
            reasons.append("contains zero-width characters (hides the real extension)")
            break
    lower = name.lower()
    stem = lower.rsplit(".", 1)[0]
    if "/" in name:
        reasons.append("name contains a path separator")
    if lower != lower.strip() or name != name.strip():
        reasons.append("name has leading/trailing whitespace")
    if stem in WINDOWS_RESERVED or lower in WINDOWS_RESERVED:
        reasons.append("uses a reserved Windows device name")
    if name.endswith((" ", ".")):
        reasons.append("name ends with a dot or space (Windows strips it)")
    if name.startswith("-"):
        reasons.append("name starts with '-' (can be read as a command-line flag)")
    if len(name) > 200:
        reasons.append("very long file name")
    if "  " in name and lower.endswith((".exe", ".scr")):
        reasons.append("executable padded with spaces")
    return reasons


def classify_filename(name: str) -> Assessment:
    """Risk assessment using the file name only (no content)."""
    reasons: list[str] = []
    base = name.rsplit("/", 1)[-1]
    ext = extension_of(base)
    reasons.extend(_name_is_suspicious(base))

    risk = Risk.SAFE
    kind = Kind.UNKNOWN

    # double extension: "invoice.pdf.exe", "movie.mp4.scr"
    parts = base.lower().split(".")
    if len(parts) >= 3:
        inner, outer = parts[-2], parts[-1]
        if outer in DANGER_EXTS and inner in BENIGN_LOOKING:
            risk = Risk.DANGER
            reasons.append(f"double extension: looks like .{inner} but is .{outer}")
        if outer in ARCHIVE_EXTS and inner in BENIGN_LOOKING:
            if risk < Risk.CAUTION:
                risk = Risk.CAUTION
            reasons.append(f"archive named like a .{inner} file")

    if ext in DANGER_EXTS:
        risk = Risk.DANGER
        kind = Kind.SCRIPT if ext in {
            "bat", "cmd", "ps1", "psm1", "psd1", "vbs", "vbe", "js", "jse",
            "wsf", "wsh", "wsc", "hta", "htc", "sh", "bash", "zsh", "csh",
            "ksh", "py", "pyw", "pl", "rb", "lua", "command", "tool",
        } else (Kind.INSTALLER if ext in {"msi", "msp", "msix", "appx", "deb",
                                          "rpm", "pkg", "dmg"} else Kind.EXECUTABLE)
        reasons.append(f".{ext} files execute or auto-run on open")
    elif ext in CAUTION_EXTS:
        if risk < Risk.CAUTION:
            risk = Risk.CAUTION
        kind = Kind.ARCHIVE if ext in ARCHIVE_EXTS else (
            Kind.DISKIMAGE if ext in {"iso", "img", "vhd", "vhdx", "vmdk",
                                      "qcow2", "wim", "swm", "nrg", "mdf",
                                      "bin", "cue", "dmg"} else Kind.DOCUMENT)
        if kind == Kind.DISKIMAGE:
            reasons.append(f".{ext} disk image can contain anything, including autorun")
        elif kind == Kind.ARCHIVE:
            reasons.append(f".{ext} archive can hide anything inside")
        else:
            reasons.append(f".{ext} documents can carry macros, scripts or links")
    elif ext in SAFE_EXTS:
        kind = (Kind.MEDIA if ext in {"mp4", "m4v", "mkv", "webm", "avi", "mov",
                                      "mpg", "mpeg", "ts", "m2ts", "vob", "wmv",
                                      "flv", "3gp", "ogv", "mp3", "flac", "ogg",
                                      "opus", "m4a", "aac", "wav", "wma", "ape",
                                      "aiff", "alac", "mid", "midi"}
                else Kind.IMAGE if ext in {"jpg", "jpeg", "png", "gif", "webp",
                                           "bmp", "tif", "tiff", "heic", "avif",
                                           "ico", "psd", "xcf"}
                else Kind.FONT if ext in {"ttf", "otf", "woff", "woff2"}
                else Kind.TEXT)
    else:
        kind = Kind.UNKNOWN
        # An unrecognised or missing extension means the type cannot be
        # decided from the name alone: warn rather than pretend it is safe.
        if risk < Risk.CAUTION:
            risk = Risk.CAUTION
        if not ext:
            reasons.append("no file extension (type unknown until scanned)")
        else:
            reasons.append(f"unrecognised extension .{ext} (type unknown until scanned)")

    # Dotfile that is executable / a device path could be dropped into $HOME.
    if base.startswith(".") and ext in DANGER_EXTS:
        risk = Risk.DANGER
        reasons.append("hidden executable file")

    return Assessment(risk=risk, kind=kind, reasons=reasons)


# --------------------------------------------------------------------------
# Magic-number sniffing
# --------------------------------------------------------------------------

# (offset, signature, human name, kind, risk)
MAGIC: tuple[tuple[int, bytes, str, str, Risk], ...] = (
    (0, b"MZ", "Windows executable (MZ/PE)", Kind.EXECUTABLE, Risk.DANGER),
    (0, b"\x7fELF", "ELF executable", Kind.EXECUTABLE, Risk.DANGER),
    (0, b"\xfe\xed\xfa\xce", "Mach-O executable", Kind.EXECUTABLE, Risk.DANGER),
    (0, b"\xfe\xed\xfa\xcf", "Mach-O executable (64-bit)", Kind.EXECUTABLE, Risk.DANGER),
    (0, b"\xcf\xfa\xed\xfe", "Mach-O executable (64-bit LE)", Kind.EXECUTABLE, Risk.DANGER),
    (0, b"\xca\xfe\xba\xbe", "Java class / Mach-O fat binary", Kind.EXECUTABLE, Risk.DANGER),
    (0, b"\x00asm", "WebAssembly module", Kind.EXECUTABLE, Risk.CAUTION),
    (0, b"dex\n", "Android DEX bytecode", Kind.EXECUTABLE, Risk.DANGER),
    (0, b"PK\x03\x04", "ZIP archive (may be .jar/.apk/.exe/.docx)", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"PK\x05\x06", "empty ZIP archive", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"Rar!\x1a\x07", "RAR archive", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"7z\xbc\xaf\x27\x1c", "7-Zip archive", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"\x1f\x8b", "gzip archive", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"BZh", "bzip2 archive", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"\xfd7zXZ\x00", "xz archive", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"\x28\xb5\x2f\xfd", "zstd archive", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"MSCF", "Microsoft Cabinet (CAB)", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "OLE2 compound file (.doc/.xls/.msi)",
     Kind.DOCUMENT, Risk.CAUTION),
    (0, b"%PDF-", "PDF document", Kind.DOCUMENT, Risk.CAUTION),
    (0, b"{\\rtf", "RTF document", Kind.DOCUMENT, Risk.CAUTION),
    (0, b"{\\*", "RTF document", Kind.DOCUMENT, Risk.CAUTION),
    (0, b"MSWIM\x00", "Windows imaging format (WIM)", Kind.ARCHIVE, Risk.CAUTION),
    (0, b"SQLite format 3\x00", "SQLite database", Kind.DATABASE, Risk.SAFE),
    (0, b"fLaC", "FLAC audio", Kind.MEDIA, Risk.SAFE),
    (0, b"OggS", "Ogg audio/video", Kind.MEDIA, Risk.SAFE),
    (0, b"ID3", "MP3 audio", Kind.MEDIA, Risk.SAFE),
    (0, b"\x1a\x45\xdf\xa3", "Matroska/WebM video", Kind.MEDIA, Risk.SAFE),
    (0, b"\x89PNG\r\n\x1a\n", "PNG image", Kind.IMAGE, Risk.SAFE),
    (0, b"\xff\xd8\xff", "JPEG image", Kind.IMAGE, Risk.SAFE),
    (0, b"GIF87a", "GIF image", Kind.IMAGE, Risk.SAFE),
    (0, b"GIF89a", "GIF image", Kind.IMAGE, Risk.SAFE),
    (0, b"BM", "BMP image", Kind.IMAGE, Risk.SAFE),
    (0, b"II*\x00", "TIFF image", Kind.IMAGE, Risk.SAFE),
    (0, b"MM\x00*", "TIFF image", Kind.IMAGE, Risk.SAFE),
    (0, b"wOFF", "WOFF font", Kind.FONT, Risk.SAFE),
    (0, b"wOF2", "WOFF2 font", Kind.FONT, Risk.SAFE),
    (0, b"OTTO", "OpenType font", Kind.FONT, Risk.SAFE),
    (0, b"\x00\x01\x00\x00", "TrueType font", Kind.FONT, Risk.SAFE),
    (4, b"ftyp", "ISO base media (MP4/MOV/M4A)", Kind.MEDIA, Risk.SAFE),
    (8, b"AVI ", "AVI video", Kind.MEDIA, Risk.SAFE),
    (8, b"WAVE", "WAV audio", Kind.MEDIA, Risk.SAFE),
    (8, b"WEBP", "WebP image", Kind.IMAGE, Risk.SAFE),
    (0x8001, b"CD001", "ISO 9660 disk image", Kind.DISKIMAGE, Risk.CAUTION),
    (0, b"#!", "shell script", Kind.SCRIPT, Risk.DANGER),
    (0, b"\x4c\x00\x00\x00\x01\x14\x02\x00", "Windows shortcut (LNK)", Kind.EXECUTABLE,
     Risk.DANGER),
    (0, b"regf", "Windows registry hive", Kind.EXECUTABLE, Risk.DANGER),
)

# Needles that may appear anywhere in the first chunk.
CONTAINS_MAGIC: tuple[tuple[bytes, str, str, Risk], ...] = (
    (b"<script", "HTML page with embedded script", Kind.DOCUMENT, Risk.CAUTION),
    (b"<SCRIPT", "HTML page with embedded script", Kind.DOCUMENT, Risk.CAUTION),
    (b"vbaProject.bin", "Office document with VBA macros", Kind.DOCUMENT, Risk.DANGER),
    (b"AutoOpen", "Office document with auto-run macro", Kind.DOCUMENT, Risk.DANGER),
    (b"Auto_Open", "Office document with auto-run macro", Kind.DOCUMENT, Risk.DANGER),
    (b"Workbook_Open", "Office document with auto-run macro", Kind.DOCUMENT, Risk.DANGER),
    (b"Document_Open", "Office document with auto-run macro", Kind.DOCUMENT, Risk.DANGER),
    (b"/Launch", "PDF with a /Launch action (runs a program)", Kind.DOCUMENT, Risk.DANGER),
    (b"/JavaScript", "PDF with embedded JavaScript", Kind.DOCUMENT, Risk.DANGER),
    (b"/JS", "PDF with embedded JavaScript", Kind.DOCUMENT, Risk.CAUTION),
    (b"/OpenAction", "PDF with an automatic action", Kind.DOCUMENT, Risk.CAUTION),
    (b"powershell", "PowerShell command text", Kind.SCRIPT, Risk.CAUTION),
    (b"Invoke-Expression", "PowerShell download-and-run pattern", Kind.SCRIPT, Risk.DANGER),
    (b"WScript.Shell", "Windows Script Host automation", Kind.SCRIPT, Risk.CAUTION),
    (b"cmd.exe /c", "command shell invocation", Kind.SCRIPT, Risk.CAUTION),
    (b"curl | sh", "pipe-to-shell install pattern", Kind.SCRIPT, Risk.DANGER),
    (b"wget -O-", "download-and-run pattern", Kind.SCRIPT, Risk.CAUTION),
)

SNIFF_BYTES = 0x9000  # 36 KiB: enough for ISO CD001 at 0x8001


def sniff(head: bytes) -> Assessment:
    """Classify from raw bytes. Returns the *worst* matching signature."""
    best = Assessment(risk=Risk.SAFE, kind=Kind.UNKNOWN, reasons=[])
    for offset, sig, human, kind, risk in MAGIC:
        if head[offset:offset + len(sig)] == sig:
            if risk >= best.risk:
                if risk > best.risk:
                    best = Assessment(risk=risk, kind=kind, reasons=[])
                best.kind = kind
                best.reasons.append(f"content matches: {human}")
    for needle, human, kind, risk in CONTAINS_MAGIC:
        if needle in head:
            if risk >= best.risk:
                if risk > best.risk:
                    best = Assessment(risk=risk, kind=kind, reasons=[])
                if risk > Risk.SAFE:
                    best.kind = kind
                best.reasons.append(f"content contains: {human}")
    return best


def is_executable_bits(st_mode: int) -> bool:
    return bool(st_mode & 0o111)


# Normalise confusable characters when reporting, so a Cyrillic 'а' in
# "pаyment.exe" is visible to the user instead of looking like a plain 'a'.
def confusable_note(name: str) -> str | None:
    for ch in name:
        if ord(ch) > 127 and unicodedata.category(ch).startswith("L"):
            try:
                name.encode("ascii")
            except UnicodeEncodeError:
                return f"non-ASCII letters in name ({ch!r}) can impersonate a known file"
    return None
