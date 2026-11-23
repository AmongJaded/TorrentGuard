"""Build `.torrent` files (used by the test-suite, and handy in its own right).

Writing a torrent is the mirror of parsing one: hash a concatenated byte
stream in `piece length` chunks, then wrap it in a dictionary.  Keeping this
in-tree means the hermetic tests can create real torrents without any
network access or third-party tool.
"""

from __future__ import annotations

import hashlib
import os
import time
from typing import Iterable

from . import bencode

__all__ = ["build_torrent", "build_from_directory"]


def _piece_hashes(data: bytes, piece_length: int) -> bytes:
    return b"".join(hashlib.sha1(data[i:i + piece_length]).digest()
                    for i in range(0, len(data), piece_length))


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
    blob = b"".join(content for _, content in entries)
    if not blob:
        raise ValueError("refusing to build an empty torrent")
    pieces = _piece_hashes(blob, piece_length)

    info: dict[bytes, object] = {
        b"name": name.encode("utf-8"),
        b"piece length": piece_length,
        b"pieces": pieces,
    }
    if private:
        info[b"private"] = 1
    if len(entries) == 1 and len(entries[0][0]) == 1:
        info[b"length"] = len(entries[0][1])
    else:
        info[b"files"] = [
            {b"length": len(content),
             b"path": [part.encode("utf-8") for part in parts]}
            for parts, content in entries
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


def build_from_directory(path: str, *, piece_length: int = 64 * 1024,
                         announce: str | None = None) -> bytes:
    path = os.path.abspath(path)
    base = os.path.basename(path.rstrip(os.sep))
    collected: list[tuple[list[str], bytes]] = []
    for root, dirs, names in os.walk(path):
        dirs.sort()
        for fname in sorted(names):
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, path).split(os.sep)
            with open(full, "rb") as fh:
                collected.append((rel, fh.read()))
    return build_torrent(base, collected, piece_length=piece_length,
                         announce=announce)
