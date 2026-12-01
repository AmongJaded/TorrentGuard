"""Disk layout for a torrent: preallocate, write verified pieces, recheck.

Every write path here is deliberately paranoid:

  * `O_NOFOLLOW` on open -- a torrent cannot make us write through a symlink
    that points at `~/.ssh/authorized_keys`
  * files are created 0o600 -- no execute bit, ever (the guard's first rule)
  * directories 0o700
  * a piece is only written after its SHA-1 matched the torrent's piece hash
  * writes happen at explicit offsets (`pwrite`), so a short read/write cannot
    shift data between files

Piece numbers are the only thing that maps data to files, and the mapping is
computed from validated metadata, not from anything on the wire.
"""

from __future__ import annotations

import bisect
import errno
import hashlib
import os
import time
from dataclasses import dataclass

from .metainfo import FileEntry, MetaInfo

STATE_DIRNAME = ".torrentguard-state"

__all__ = ["Storage", "StorageError", "PieceSpan", "load_state", "save_state",
           "clear_state", "selection_signature"]


class StorageError(RuntimeError):
    pass


@dataclass(slots=True)
class PieceSpan:
    file_index: int
    file_offset: int     # offset inside that file
    length: int          # bytes of this piece that live in that file


class Storage:
    def __init__(self, meta: MetaInfo, download_dir: str, *,
                 selection: list[bool] | None = None,
                 read_only: bool = False) -> None:
        self.meta = meta
        self.download_dir = os.path.abspath(download_dir)
        self.read_only = read_only
        self.selection = list(selection) if selection is not None else [
            f.selected for f in meta.files]
        if len(self.selection) != len(meta.files):
            raise StorageError("selection length does not match file count")
        self._fds: dict[int, int] = {}
        self._piece_spans: list[list[PieceSpan]] = self._build_map()
        self._wanted: list[bool] = [
            any(self.selection[s.file_index] for s in spans) if spans else False
            for spans in self._piece_spans]
        self.bytes_written = 0

    # -- mapping ---------------------------------------------------------
    def _build_map(self) -> list[list[PieceSpan]]:
        meta = self.meta
        file_starts = [f.offset for f in meta.files]
        spans: list[list[PieceSpan]] = []
        for index in range(meta.piece_count):
            start = index * meta.piece_length
            end = start + meta.piece_size(index)
            piece_spans: list[PieceSpan] = []
            pos = start
            while pos < end:
                fidx = bisect.bisect_right(file_starts, pos) - 1
                if fidx < 0 or fidx >= len(meta.files):
                    raise StorageError("piece map ran past the file list")
                entry = meta.files[fidx]
                within = pos - entry.offset
                take = min(end - pos, entry.length - within)
                if take <= 0:
                    # zero-length file or exhausted: move to the next file
                    fidx += 1
                    if fidx >= len(meta.files):
                        raise StorageError("inconsistent file lengths")
                    pos = meta.files[fidx].offset
                    continue
                piece_spans.append(PieceSpan(fidx, within, take))
                pos += take
            spans.append(piece_spans)
        return spans

    def piece_spans(self, index: int) -> list[PieceSpan]:
        return self._piece_spans[index]

    def piece_wanted(self, index: int) -> bool:
        return self._wanted[index]

    def piece_fully_selected(self, index: int) -> bool:
        """True when every span of the piece belongs to a selected file.

        A piece that overlaps an unselected file cannot be re-hashed from disk:
        the skipped bytes were deliberately never written.  Callers that
        report verification results must not call such a piece corrupt.
        """
        return all(self.selection[span.file_index]
                   for span in self._piece_spans[index])

    def wanted_pieces(self) -> list[int]:
        return [i for i, w in enumerate(self._wanted) if w]

    def wanted_bytes(self) -> int:
        total = 0
        for index in self.wanted_pieces():
            for span in self._piece_spans[index]:
                if self.selection[span.file_index]:
                    total += span.length
        return total

    def selected_bytes(self, indices: set[int]) -> int:
        """Bytes of selected files covered by the given verified pieces.

        A piece may straddle a selected and an unselected file, so counting a
        whole piece overstates progress whenever safe mode skips a neighbour.
        """
        total = 0
        for index in indices:
            for span in self._piece_spans[index]:
                if self.selection[span.file_index]:
                    total += span.length
        return total

    # -- filesystem ------------------------------------------------------
    def path_for(self, entry: FileEntry) -> str:
        return entry.local_path(self.download_dir)

    def prepare(self) -> None:
        """Create directories and preallocate every selected file."""
        if self.read_only:
            for index, entry in enumerate(self.meta.files):
                if not self.selection[index]:
                    continue
                path = self.path_for(entry)
                if not os.path.isfile(path):
                    raise StorageError(f"missing shared file: {path}")
            return
        os.makedirs(self.download_dir, exist_ok=True, mode=0o700)
        for idx, entry in enumerate(self.meta.files):
            if not self.selection[idx]:
                continue
            path = self.path_for(entry)
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True, mode=0o700)
            fd = self._open_file(idx, path, entry.length)
            if entry.length == 0:
                continue
            size = os.fstat(fd).st_size
            if size != entry.length:
                try:
                    os.ftruncate(fd, entry.length)
                except OSError as exc:
                    raise StorageError(f"cannot size {path}: {exc}") from None

    def _open_file(self, idx: int, path: str, length: int) -> int:
        if idx in self._fds:
            return self._fds[idx]
        if os.path.islink(path):
            raise StorageError(f"refusing to follow a symlink: {path}")
        if self.read_only:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
            try:
                fd = os.open(path, flags)
            except OSError as exc:
                raise StorageError(f"cannot open {path}: {exc}") from None
            self._fds[idx] = fd
            return fd
        flags = (os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
        try:
            fd = os.open(path, flags, 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise StorageError(
                    f"refusing to write through a symlink: {path}") from None
            raise StorageError(f"cannot open {path}: {exc}") from None
        try:
            os.fchmod(fd, 0o600)
        except (OSError, AttributeError):
            # Some platforms (notably Windows) lack fchmod; os.open already
            # requested mode 0600 where the platform honours it.
            pass
        self._fds[idx] = fd
        return fd

    def write_piece(self, index: int, data: bytes) -> int:
        """Write a *verified* piece. Returns bytes actually written."""
        if self.read_only:
            raise StorageError("storage is read-only")
        if len(data) != self.meta.piece_size(index):
            raise StorageError("piece size mismatch on write")
        written = 0
        pos = 0
        for span in self._piece_spans[index]:
            chunk = data[pos:pos + span.length]
            pos += span.length
            if not self.selection[span.file_index]:
                continue                     # safe mode: never touch the disk
            entry = self.meta.files[span.file_index]
            fd = self._open_file(span.file_index, self.path_for(entry), entry.length)
            self._pwrite_all(fd, chunk, span.file_offset)
            written += span.length
        self.bytes_written += written
        return written

    @staticmethod
    def _pwrite_all(fd: int, data: bytes, offset: int) -> None:
        view = memoryview(data)
        pos = 0
        pwrite = getattr(os, "pwrite", None)
        if pwrite is None:
            # Windows has no positional write.  The engine uses one fd per file
            # and writes from one task, so seek-then-write is safe here.
            try:
                os.lseek(fd, offset, os.SEEK_SET)
            except OSError as exc:
                raise StorageError(f"disk seek failed: {exc}") from None
            while pos < len(view):
                try:
                    n = os.write(fd, view[pos:])
                except OSError as exc:
                    raise StorageError(f"disk write failed: {exc}") from None
                if n <= 0:
                    raise StorageError("disk write returned zero bytes")
                pos += n
            return
        while pos < len(view):
            try:
                n = pwrite(fd, view[pos:], offset + pos)
            except OSError as exc:
                raise StorageError(f"disk write failed: {exc}") from None
            if n <= 0:
                raise StorageError("disk write returned zero bytes")
            pos += n

    @staticmethod
    def _read_at(fd: int, view: memoryview, offset: int) -> int:
        """Read into `view` at an absolute file offset; returns bytes read."""
        preadv = getattr(os, "preadv", None)
        if preadv is not None:
            return preadv(fd, [view], offset)
        try:
            os.lseek(fd, offset, os.SEEK_SET)
        except OSError:
            return 0
        have = 0
        while have < len(view):
            try:
                chunk = os.read(fd, len(view) - have)
            except OSError:
                break
            if not chunk:
                break
            view[have:have + len(chunk)] = chunk
            have += len(chunk)
        return have

    def read_piece(self, index: int) -> bytes | None:
        """Read a piece back from disk (used by recheck). Unwritten spans are
        zero-filled, which is what an incomplete piece looks like."""
        out = bytearray(self.meta.piece_size(index))
        pos = 0
        for span in self._piece_spans[index]:
            entry = self.meta.files[span.file_index]
            have = 0
            if self.selection[span.file_index]:
                fd = self._fds.get(span.file_index)
                if fd is None:
                    path = self.path_for(entry)
                    if os.path.exists(path):
                        fd = self._open_file(span.file_index, path, entry.length)
                if fd is not None:
                    try:
                        have = self._read_at(
                            fd, memoryview(out)[pos:pos + span.length],
                            span.file_offset)
                    except OSError:
                        have = 0
            if have < span.length:
                # Short read: the piece cannot be valid; signal that.
                return None
            pos += span.length
        return bytes(out)

    def verify_piece(self, index: int) -> bool:
        data = self.read_piece(index)
        if data is None:
            return False
        return hashlib.sha1(data).digest() == self.meta.piece_hash(index)

    def recheck(self, candidates: list[int] | None = None,
                progress=None) -> set[int]:
        """Hash pieces already on disk; returns the ones that verify."""
        verified: set[int] = set()
        indices = self.wanted_pieces() if candidates is None else [
            i for i in candidates if self._wanted[i]]
        for n, index in enumerate(indices):
            if self.verify_piece(index):
                verified.add(index)
            if progress and n % 64 == 0:
                progress(n, len(indices))
        return verified

    def close(self) -> None:
        for fd in self._fds.values():
            try:
                os.close(fd)
            except OSError:
                pass
        self._fds.clear()

    def remove_partial(self) -> None:
        """Delete files we created (used when a torrent is rejected/cancelled)."""
        self.close()
        for idx, entry in enumerate(self.meta.files):
            if not self.selection[idx]:
                continue
            path = self.path_for(entry)
            try:
                if os.path.isfile(path) and not os.path.islink(path):
                    os.unlink(path)
            except OSError:
                pass


# --------------------------------------------------------------------------
# Resume state
# --------------------------------------------------------------------------

def selection_signature(selection: list[bool]) -> str:
    return "".join("1" if s else "0" for s in selection)


def _state_dir(download_dir: str) -> str:
    path = os.path.join(download_dir, STATE_DIRNAME)
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def state_path(download_dir: str, info_hash_hex: str) -> str:
    return os.path.join(_state_dir(download_dir), f"{info_hash_hex}.json")


def save_state(download_dir: str, meta: MetaInfo, verified: set[int],
               selection: list[bool]) -> None:
    """Persist which pieces are already verified, for resuming later."""
    import json
    payload = {
        "info_hash": meta.info_hash_hex,
        "name": meta.name,
        "piece_length": meta.piece_length,
        "piece_count": meta.piece_count,
        "selection": selection_signature(selection),
        "verified": sorted(verified),
        "files": [{"path": "/".join(f.path), "length": f.length}
                  for f in meta.files],
        "updated": time.time(),
    }
    path = state_path(download_dir, meta.info_hash_hex)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        pass


def load_state(download_dir: str, meta: MetaInfo,
               selection: list[bool]) -> set[int]:
    """Return the verified pieces from a previous run, if they still apply."""
    import json
    path = state_path(download_dir, meta.info_hash_hex)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    if data.get("info_hash") != meta.info_hash_hex:
        return set()
    if data.get("piece_length") != meta.piece_length:
        return set()
    if data.get("piece_count") != meta.piece_count:
        return set()
    if data.get("selection") != selection_signature(selection):
        return set()
    verified = data.get("verified")
    if not isinstance(verified, list) or not verified:
        return set()
    # the files on disk must still be the size we expect
    for index, entry in enumerate(meta.files):
        if not selection[index]:
            continue
        path_on_disk = entry.local_path(download_dir)
        try:
            size = os.stat(path_on_disk).st_size
        except OSError:
            return set()
        if size != entry.length:
            return set()
    out: set[int] = set()
    for item in verified:
        if isinstance(item, int) and 0 <= item < meta.piece_count:
            out.add(item)
    return out


def clear_state(download_dir: str, meta: MetaInfo) -> None:
    try:
        os.unlink(state_path(download_dir, meta.info_hash_hex))
    except OSError:
        pass
