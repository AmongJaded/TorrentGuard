"""Torrent metadata parsing that treats the file as hostile input.

Everything a `.torrent` file (or a magnet link) says is attacker-controlled:
paths, names, sizes, tracker URLs, piece counts.  A careless client lets
`../../.ssh/authorized_keys` be written, or writes `CON`, or hashes 30 GB of
files the user never agreed to.  This module:

  * parses with the strict bencode decoder
  * sanitises every path component (no `..`, no absolute paths, no control
    characters, no bidi/zero-width tricks, no reserved device names)
  * guarantees the final path stays inside the download directory
  * rejects duplicate paths and inconsistent piece accounting
  * attaches a risk assessment to every file *before* anything is downloaded
  * only accepts http/https/udp trackers

Nothing here touches the network or the filesystem.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urlparse

from . import bencode, signatures
from .signatures import Assessment, Risk

__all__ = [
    "TorrentError",
    "FileEntry",
    "MetaInfo",
    "MagnetInfo",
    "MAX_PIECE_LENGTH",
    "MIN_PIECE_LENGTH",
    "sanitize_component",
    "sanitize_path",
    "safe_name",
    "parse_magnet",
    "looks_like_magnet",
    "to_torrent_bytes",
    "torrent_from_info",
]

MIN_PIECE_LENGTH = 16 * 1024
MAX_PIECE_LENGTH = 64 * 1024 * 1024
MAX_FILES = 50_000
MAX_PATH_DEPTH = 32
MAX_TRACKER_URL = 2048
MAX_TRACKERS = 32
MAX_NAME_BYTES = 200

_SCHEME_RE = re.compile(r"^(https?|udp)://", re.IGNORECASE)
# Characters that never belong in a file name we create.
_BAD_CHARS = set('/\\<>:"|?*')
_BIDI = {0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
         0x2066, 0x2067, 0x2068, 0x2069, 0x200E, 0x200F, 0x061C}
_ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0xFEFF, 0x2060, 0x00AD}
_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


class TorrentError(ValueError):
    """Raised when torrent metadata is invalid or unsafe."""


def _text(raw: bytes) -> str:
    """Decode a metadata string, preferring UTF-8."""
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def sanitize_component(raw: str, *, fallback: str = "unnamed") -> str:
    """Make one path component safe to create on this filesystem.

    Raises TorrentError only for inputs that cannot be salvaged at all.
    """
    if not isinstance(raw, str):
        raise TorrentError("path component is not text")
    out: list[str] = []
    for ch in raw:
        cp = ord(ch)
        if cp in _BIDI or cp in _ZERO_WIDTH:
            continue                      # invisible extension-hiding tricks
        if cp == 0:
            raise TorrentError("path component contains a NUL byte")
        if cp < 0x20 or cp == 0x7F:
            continue                      # control characters
        if ch in _BAD_CHARS or ch == "\\":
            out.append("_")               # never let a component be a path
        else:
            out.append(ch)
    name = "".join(out).strip()
    name = name.strip(" .") if name in (".", "..") else name
    if name in ("", ".", ".."):
        raise TorrentError("empty or relative path component")
    if name.endswith((".", " ")):
        name = name.rstrip(". ")
    if not name:
        raise TorrentError("path component is empty after sanitising")
    stem = name.split(".", 1)[0].lower()
    if stem in _RESERVED or name.lower() in _RESERVED:
        name = f"_{name}"                 # Windows device names
    if name.startswith("-"):
        name = f"_{name}"                 # never looks like a CLI flag
    if len(name.encode("utf-8")) > MAX_NAME_BYTES:
        ext = ""
        if "." in name:
            ext = "." + name.rsplit(".", 1)[1][:16]
        keep = MAX_NAME_BYTES - len(ext.encode("utf-8"))
        name = name.encode("utf-8")[:keep].decode("utf-8", "ignore") + ext
    if not name:
        name = fallback
    return name


def safe_name(raw: str, *, fallback: str) -> str:
    """Best-effort name for optional metadata fields (never raises)."""
    try:
        return sanitize_component(raw, fallback=fallback)
    except TorrentError:
        return fallback


def sanitize_path(parts: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Return a safe relative path from attacker-supplied components."""
    if not parts:
        raise TorrentError("empty path")
    if len(parts) > MAX_PATH_DEPTH:
        raise TorrentError(f"path deeper than {MAX_PATH_DEPTH} components")
    clean: list[str] = []
    for part in parts:
        if part in (".", ".."):
            raise TorrentError("path contains a relative traversal component")
        if part == "":
            raise TorrentError("path contains an empty component")
        clean.append(sanitize_component(part))
    total = sum(len(c.encode("utf-8")) + 1 for c in clean)
    if total > 3800:
        raise TorrentError("path is too long")
    return tuple(clean)


def _join(base: str, parts: tuple[str, ...]) -> str:
    path = os.path.join(base, *parts)
    real_base = os.path.realpath(base)
    real_path = os.path.realpath(path)
    if real_path != real_base and not real_path.startswith(real_base + os.sep):
        raise TorrentError("path escapes the download directory")
    return path


@dataclass(slots=True)
class FileEntry:
    """One file inside a torrent."""

    index: int
    path: tuple[str, ...]
    length: int
    offset: int                      # byte offset in the concatenated stream
    assessment: Assessment | None = None
    selected: bool = True

    @property
    def relpath(self) -> str:
        return "/".join(self.path)

    @property
    def risk(self) -> Risk:
        return self.assessment.risk if self.assessment else Risk.SAFE

    def local_path(self, download_dir: str) -> str:
        return _join(download_dir, self.path)


@dataclass(slots=True)
class MetaInfo:
    info_hash: bytes
    name: str
    piece_length: int
    pieces: list[bytes]
    files: list[FileEntry]
    trackers: list[str] = field(default_factory=list)
    private: bool = False
    comment: str = ""
    created_by: str = ""
    creation_date: int = 0
    source_uri: str = ""
    warnings: list[str] = field(default_factory=list)
    # Exact bencoded `info` value from the source.  Needed because the info
    # hash is SHA-1(raw bytes), not SHA-1(canonical re-encoding); keeping it
    # also lets a magnet-resolved torrent be saved and shared unchanged.
    info_bytes: bytes = b""

    # -- basics ---------------------------------------------------------
    @property
    def info_hash_hex(self) -> str:
        return self.info_hash.hex()

    @property
    def total_length(self) -> int:
        return sum(f.length for f in self.files)

    @property
    def piece_count(self) -> int:
        return len(self.pieces)

    @property
    def is_single_file(self) -> bool:
        return len(self.files) == 1 and self.files[0].path == (self.name,)

    def piece_size(self, index: int) -> int:
        if index < 0 or index >= len(self.pieces):
            raise TorrentError("piece index out of range")
        if index == len(self.pieces) - 1:
            rem = self.total_length - self.piece_length * (len(self.pieces) - 1)
            if rem > 0:
                return rem
        return self.piece_length

    def piece_hash(self, index: int) -> bytes:
        return self.pieces[index]

    # -- risk summary ---------------------------------------------------
    def risk_summary(self) -> dict[str, object]:
        counts = {Risk.SAFE.label: 0, Risk.CAUTION.label: 0, Risk.DANGER.label: 0}
        dangerous: list[FileEntry] = []
        caution: list[FileEntry] = []
        for f in self.files:
            counts[f.risk.label] += 1
            if f.risk == Risk.DANGER:
                dangerous.append(f)
            elif f.risk == Risk.CAUTION:
                caution.append(f)
        longest = max((len(f.relpath) for f in self.files), default=48)
        longest = max(48, min(longest, 72))
        lines = []
        for f in sorted(self.files, key=lambda x: -x.risk)[:80]:
            badge = {Risk.SAFE: "  ok  ", Risk.CAUTION: " warn ",
                     Risk.DANGER: "BLOCK "}[f.risk]
            lines.append(f"{badge} {f.relpath[:longest]:<{longest}} {_human(f.length):>9}")
        return {
            "counts": counts,
            "dangerous": [f.relpath for f in dangerous],
            "caution": [f.relpath for f in caution],
            "lines": lines,
            "overall": "danger" if dangerous else ("caution" if caution else "safe"),
        }

    def describe(self) -> str:
        s = self.risk_summary()
        head = [
            f"name        : {self.name}",
            f"info hash   : {self.info_hash_hex}",
            f"size        : {_human(self.total_length)} in {len(self.files)} file(s)",
            f"pieces      : {self.piece_count} x {_human(self.piece_length)}",
            f"trackers    : {len(self.trackers)}",
            f"risk        : {s['overall']} "
            f"(danger={s['counts']['danger']}, caution={s['counts']['caution']}, "
            f"safe={s['counts']['safe']})",
            f"private     : {'yes' if self.private else 'no'}",
            f"created by  : {self.created_by or '-'}",
        ]
        if self.comment:
            head.append(f"comment     : {self.comment[:200]}")
        for w in self.warnings:
            head.append(f"WARNING     : {w}")
        return "\n".join(head) + "\n\n" + "\n".join(s["lines"])


def _human(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n} B"


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

def _require_bytes(d: dict, key: bytes, what: str) -> bytes:
    val = d.get(key)
    if not isinstance(val, (bytes, bytearray)):
        raise TorrentError(f"{what} is missing or not text")
    return bytes(val)


def _tracker_list(meta: dict) -> list[str]:
    found: list[str] = []
    raw_single = meta.get(b"announce")
    if isinstance(raw_single, (bytes, bytearray)):
        found.append(_text(bytes(raw_single)))
    tiers = meta.get(b"announce-list")
    if isinstance(tiers, list):
        for tier in tiers:
            if not isinstance(tier, list):
                continue
            for url in tier:
                if isinstance(url, (bytes, bytearray)):
                    found.append(_text(bytes(url)))
                    if len(found) >= MAX_TRACKERS * 4:
                        break
            if len(found) >= MAX_TRACKERS * 4:
                break
    clean: list[str] = []
    for url in found:
        url = url.strip().replace("\r", "").replace("\n", "").replace("\x00", "")
        if not url or len(url) > MAX_TRACKER_URL:
            continue
        if not _SCHEME_RE.match(url):
            continue
        if url not in clean:
            clean.append(url)
            if len(clean) >= MAX_TRACKERS:
                break
    return clean


def parse_torrent(data: bytes, *, source_uri: str = "") -> MetaInfo:
    """Parse raw `.torrent` bytes into a validated MetaInfo."""
    if len(data) > bencode.MAX_BYTES:
        raise TorrentError("torrent file is unreasonably large")
    try:
        meta, spans = bencode.decode_with_spans(data)
    except bencode.BencodeError as exc:
        raise TorrentError(f"not a valid torrent file: {exc}") from None
    if not isinstance(meta, dict):
        raise TorrentError("torrent file does not contain a dictionary")
    info = meta.get(b"info")
    if not isinstance(info, dict):
        raise TorrentError("torrent file has no info dictionary")
    info_span = spans.get(b"info")
    if info_span is None:
        raise TorrentError("torrent has no raw info dictionary")
    info_bytes = data[info_span[0]:info_span[1]]

    warnings: list[str] = []
    # The v1 info hash covers the exact bytes in the file.  BEP 3 wants sorted
    # keys, but the wire format does not enforce it, so use the raw slice
    # rather than a canonical re-encoding that could name a different torrent.
    info_hash = hashlib.sha1(info_bytes).digest()

    name_raw = info.get(b"name.utf-8")
    if not isinstance(name_raw, (bytes, bytearray)) or not name_raw:
        name_raw = _require_bytes(info, b"name", "torrent name")
    name = safe_name(_text(bytes(name_raw)), fallback="torrent")

    piece_length = info.get(b"piece length")
    if not isinstance(piece_length, int):
        raise TorrentError("torrent has no piece length")
    if not MIN_PIECE_LENGTH <= piece_length <= MAX_PIECE_LENGTH:
        raise TorrentError(f"implausible piece length {piece_length}")
    if piece_length & (piece_length - 1):
        warnings.append("piece length is not a power of two (unusual but accepted)")

    pieces_blob = _require_bytes(info, b"pieces", "piece table")
    if len(pieces_blob) % 20:
        raise TorrentError("piece table is not a multiple of 20 bytes")
    pieces = [pieces_blob[i:i + 20] for i in range(0, len(pieces_blob), 20)]
    if not pieces:
        raise TorrentError("torrent has an empty piece table")

    # ---- file list ----------------------------------------------------
    files: list[FileEntry] = []
    if b"files" in info:
        raw_files = info[b"files"]
        if not isinstance(raw_files, list) or not raw_files:
            raise TorrentError("torrent has an empty file list")
        if len(raw_files) > MAX_FILES:
            raise TorrentError(f"torrent has more than {MAX_FILES} files")
        if not pieces:
            raise TorrentError("torrent has no pieces")
        seen: set[tuple[str, ...]] = set()
        offset = 0
        for idx, entry in enumerate(raw_files):
            if not isinstance(entry, dict):
                raise TorrentError("file entry is not a dictionary")
            length = entry.get(b"length")
            if not isinstance(length, int) or length < 0:
                raise TorrentError("file entry has a bad length")
            raw_path = entry.get(b"path.utf-8")
            if not isinstance(raw_path, list):
                raw_path = entry.get(b"path")
            if not isinstance(raw_path, list) or not raw_path:
                raise TorrentError("file entry has no path")
            parts = []
            for part in raw_path:
                if not isinstance(part, (bytes, bytearray)):
                    raise TorrentError("file path component is not text")
                parts.append(_text(bytes(part)))
            safe = sanitize_path(parts)
            if safe in seen:
                raise TorrentError("torrent contains duplicate file paths")
            seen.add(safe)
            entry_path = (name, *safe)
            files.append(FileEntry(index=idx, path=entry_path, length=length,
                                   offset=offset))
            offset += length
        total = offset
    else:
        length = info.get(b"length")
        if not isinstance(length, int) or length < 0:
            raise TorrentError("torrent has neither a length nor a file list")
        files.append(FileEntry(index=0, path=(name,), length=length, offset=0))
        total = length

    expected = (total + piece_length - 1) // piece_length if total else 0
    if total == 0:
        raise TorrentError("torrent contains no data")
    if expected != len(pieces):
        raise TorrentError(
            f"piece table does not match file sizes ({len(pieces)} pieces for "
            f"{total} bytes at {piece_length}/piece, expected {expected})")

    # ---- risk assessment before download ------------------------------
    for f in files:
        f.assessment = signatures.classify_filename(f.path[-1])
        if f.risk == Risk.DANGER:
            f.selected = False           # opt-in, never silent
    for f in files:
        if f.risk == Risk.DANGER:
            warnings.append(f"torrent contains executable/script: {f.relpath}")
    if len(files) > 5 and total / max(len(files), 1) < 4096:
        warnings.append("torrent is mostly tiny files (unusual)")

    private = info.get(b"private")
    return MetaInfo(
        info_hash=info_hash,
        name=name,
        piece_length=piece_length,
        pieces=pieces,
        files=files,
        trackers=_tracker_list(meta),
        private=bool(private) if isinstance(private, int) else False,
        comment=_text(meta.get(b"comment", b""))[:300] if isinstance(
            meta.get(b"comment", b""), (bytes, bytearray)) else "",
        created_by=_text(meta.get(b"created by", b""))[:120] if isinstance(
            meta.get(b"created by", b""), (bytes, bytearray)) else "",
        creation_date=meta.get(b"creation date", 0)
        if isinstance(meta.get(b"creation date", 0), int) else 0,
        source_uri=source_uri,
        warnings=warnings,
        info_bytes=info_bytes,
    )


def read_torrent_file(path: str) -> MetaInfo:
    if not os.path.isfile(path):
        raise TorrentError(f"no such file: {path}")
    size = os.path.getsize(path)
    if size > 32 * 1024 * 1024:
        raise TorrentError("torrent file is too large to be genuine")
    with open(path, "rb") as fh:
        data = fh.read(32 * 1024 * 1024 + 1)
    return parse_torrent(data, source_uri=path)


@dataclass(slots=True)
class MagnetInfo:
    info_hash: bytes
    name: str = ""
    trackers: list[str] = field(default_factory=list)

    @property
    def info_hash_hex(self) -> str:
        return self.info_hash.hex()

    def to_magnet(self) -> str:
        from urllib.parse import quote
        parts = [f"xt=urn:btih:{self.info_hash_hex}"]
        if self.name:
            parts.append("dn=" + quote(self.name))
        for tr in self.trackers:
            parts.append("tr=" + quote(tr, safe=""))
        return "magnet:?" + "&".join(parts)


def looks_like_magnet(text: str) -> bool:
    return text.strip().lower().startswith("magnet:?")


def parse_magnet(uri: str) -> MagnetInfo:
    """Parse a magnet URI's info hash, display name and trackers."""
    uri = uri.strip()
    if not looks_like_magnet(uri):
        raise TorrentError("not a magnet link")
    if len(uri) > 8192:
        raise TorrentError("magnet link is unreasonably long")
    parsed = urlparse(uri)
    params = parse_qs(parsed.query, keep_blank_values=False)
    xts = params.get("xt", [])
    raw_hash = None
    for xt in xts:
        low = xt.lower()
        if low.startswith("urn:btih:"):
            raw_hash = xt[9:]
            break
    if raw_hash is None:
        raise TorrentError("magnet link has no BitTorrent info hash (xt=urn:btih)")
    raw_hash = raw_hash.strip()
    try:
        if len(raw_hash) == 40:
            info_hash = bytes.fromhex(raw_hash)
        elif len(raw_hash) == 32:
            info_hash = base64.b32decode(raw_hash.upper())
        else:
            raise TorrentError("magnet info hash has the wrong length")
    except (ValueError, binascii.Error):
        raise TorrentError("magnet info hash is not valid hex/base32") from None
    if len(info_hash) != 20:
        raise TorrentError("magnet info hash is not 20 bytes")
    name = safe_name(unquote(params.get("dn", [""])[0]), fallback="magnet")
    trackers: list[str] = []
    for tr in params.get("tr", []):
        tr = tr.strip()
        if _SCHEME_RE.match(tr) and len(tr) <= MAX_TRACKER_URL and tr not in trackers:
            trackers.append(tr)
            if len(trackers) >= MAX_TRACKERS:
                break
    return MagnetInfo(info_hash=info_hash, name=name, trackers=trackers)


def torrent_from_info(info_bytes: bytes, trackers: list[str]) -> bytes:
    """Wrap raw, already-bencoded info bytes in a canonical .torrent dict.

    The info value is inserted byte-for-byte: re-encoding it would change its
    SHA-1 whenever the source used a non-canonical key order.
    """
    items: list[tuple[bytes, bytes]] = [(b"info", info_bytes)]
    if trackers:
        items.append((b"announce", bencode.encode(trackers[0])))
        items.append((b"announce-list",
                      bencode.encode([[t] for t in trackers])))
    items.sort(key=lambda pair: pair[0])
    body = b"".join(str(len(key)).encode("ascii") + b":" + key + value
                    for key, value in items)
    return b"d" + body + b"e"


def to_torrent_bytes(meta: MetaInfo) -> bytes:
    """Rebuild a `.torrent` file from a resolved MetaInfo.

    Needed to share a torrent that came from a magnet link: the seeder (and
    any other BitTorrent client) needs a real .torrent file on disk.
    """
    raw_info = meta.info_bytes
    if raw_info and hashlib.sha1(raw_info).digest() == meta.info_hash:
        return torrent_from_info(raw_info, meta.trackers)
    info: dict[bytes, object] = {
        b"name": meta.name.encode("utf-8"),
        b"piece length": meta.piece_length,
        b"pieces": b"".join(meta.pieces),
    }
    if meta.is_single_file:
        info[b"length"] = meta.files[0].length
    else:
        info[b"files"] = [
            {b"length": f.length,
             b"path": [part.encode("utf-8") for part in f.path[1:]]}
            for f in meta.files
        ]
    if meta.private:
        info[b"private"] = 1
    return torrent_from_info(bencode.encode(info), meta.trackers)


def verify_self(meta: MetaInfo) -> list[str]:
    """Consistency checks that do not need the network. Returns warnings."""
    problems: list[str] = []
    if meta.total_length != sum(f.length for f in meta.files):
        problems.append("file lengths do not add up")
    if meta.piece_size(meta.piece_count - 1) <= 0:
        problems.append("last piece has no size")
    for f in meta.files:
        if f.offset + f.length > meta.total_length:
            problems.append(f"file overruns torrent size: {f.relpath}")
    return problems


# Hash helper used by the engine for the v2/v1 hybrid case.
def base32_info_hash(info_hash: bytes) -> str:
    return base64.b32encode(info_hash).decode("ascii").rstrip("=")


def sha1(data: bytes) -> bytes:
    return hashlib.sha1(data).digest()
