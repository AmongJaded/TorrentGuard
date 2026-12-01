"""Build `.torrent` files (used by the test-suite, and handy in its own right).

Writing a torrent is the mirror of parsing one: hash a concatenated byte
stream in `piece length` chunks, then wrap it in a dictionary.  Keeping this
in-tree means the hermetic tests can create real torrents without any
network access or third-party tool.

Files are hashed as a stream, never read whole into memory.  Building a
torrent for a 100 GB folder therefore uses one small read buffer and the piece
table, not 100 GB of RAM.
"""

from __future__ import annotations

import hashlib
import os
import time
from typing import Iterable, Iterator

from . import bencode

__all__ = ["build_torrent", "build_from_directory", "build_from_file"]

_READ_BLOCK = 1024 * 1024


def _file_chunks(path: str) -> Iterator[bytes]:
    with open(path, "rb") as fh:
        while True:
            block = fh.read(_READ_BLOCK)
            if not block:
                return
            yield block


def _piece_hashes(chunks: Iterable[bytes], piece_length: int) -> bytes:
    """SHA-1 hashes of the piece stream, without joining the input."""
    if piece_length <= 0:
        raise ValueError("piece length must be positive")
    piece = bytearray()
    out: list[bytes] = []
    for data in chunks:
        pos = 0
        while pos < len(data):
            take = min(piece_length - len(piece), len(data) - pos)
            piece += data[pos:pos + take]
            pos += take
            if len(piece) == piece_length:
                out.append(hashlib.sha1(piece).digest())
                piece.clear()
    if piece:
        out.append(hashlib.sha1(piece).digest())
    return b"".join(out)


def _assemble(
    name: str,
    entries: list[tuple[list[str], int]],
    pieces: bytes,
    *,
    piece_length: int,
    announce: str | None,
    announce_list: list[list[str]] | None,
    private: bool,
    created_by: str,
    comment: str,
) -> bytes:
    info: dict[bytes, object] = {
        b"name": name.encode("utf-8"),
        b"piece length": piece_length,
        b"pieces": pieces,
    }
    if private:
        info[b"private"] = 1
    if len(entries) == 1 and len(entries[0][0]) == 1:
        info[b"length"] = entries[0][1]
    else:
        info[b"files"] = [
            {b"length": length,
             b"path": [part.encode("utf-8") for part in parts]}
            for parts, length in entries
        ]

    meta: dict[bytes, object] = {b"info": info}
    if announce:
        meta[b"announce"] = announce.encode("utf-8")
    if announce_list:
        meta[b"announce-list"] = [[u.encode("utf-8") for u in tier]
                                  for tier in announce_list]
    meta[b"created by"] = created_by.encode("utf-8")
    meta[b"creation date"] = int(time.time())
    if comment:
        meta[b"comment"] = comment.encode("utf-8")
    return bencode.encode(meta)


def build_torrent(
    name: str,
    files: Iterable[tuple[list[str], bytes]],
    *,
    piece_length: int = 16 * 1024,
    announce: str | None = None,
    announce_list: list[list[str]] | None = None,
    private: bool = False,
    created_by: str = "TorrentGuard",
    comment: str = "",
) -> bytes:
    """Return bencoded torrent bytes.

    `files` is an iterable of (path components, content).  For a single file
    pass one entry; the torrent then uses the v1 single-file layout.
    """
    entries = list(files)
    if not entries:
        raise ValueError("need at least one file")
    sizes = [(parts, len(content)) for parts, content in entries]
    pieces = _piece_hashes((content for _, content in entries), piece_length)
    if not pieces:
        raise ValueError("refusing to build an empty torrent")
    return _assemble(name, sizes, pieces, piece_length=piece_length,
                     announce=announce, announce_list=announce_list,
                     private=private, created_by=created_by, comment=comment)


def build_from_file(path: str, *, piece_length: int = 16 * 1024,
                    announce: str | None = None) -> bytes:
    """Build a single-file torrent while streaming the source file."""
    path = os.path.abspath(path)
    name = os.path.basename(path)
    size = os.path.getsize(path)
    pieces = _piece_hashes(_file_chunks(path), piece_length)
    if not pieces:
        raise ValueError("refusing to build an empty torrent")
    if os.path.getsize(path) != size:
        raise ValueError(f"file changed while it was being hashed: {path}")
    return _assemble(name, [([name], size)], pieces,
                     piece_length=piece_length, announce=announce,
                     announce_list=None, private=False,
                     created_by="TorrentGuard", comment="")


def build_from_directory(path: str, *, piece_length: int = 64 * 1024,
                         announce: str | None = None) -> bytes:
    """Build a multi-file torrent without loading the folder into memory."""
    path = os.path.abspath(path)
    base = os.path.basename(path.rstrip(os.sep))
    collected: list[tuple[list[str], str, int]] = []
    for root, dirs, names in os.walk(path):
        dirs.sort()
        for fname in sorted(names):
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, path).split(os.sep)
            collected.append((rel, full, os.path.getsize(full)))

    def chunks() -> Iterator[bytes]:
        for _rel, full, _size in collected:
            yield from _file_chunks(full)

    pieces = _piece_hashes(chunks(), piece_length)
    if not pieces:
        raise ValueError("refusing to build an empty torrent")
    for _rel, full, size in collected:
        if os.path.getsize(full) != size:
            raise ValueError(f"file changed while it was being hashed: {full}")
    entries = [(rel, size) for rel, _full, size in collected]
    return _assemble(base, entries, pieces, piece_length=piece_length,
                     announce=announce, announce_list=None, private=False,
                     created_by="TorrentGuard", comment="")
