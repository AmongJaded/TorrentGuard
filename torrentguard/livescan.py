"""Scan finished files while the torrent is still downloading.

A separate daemon thread watches completed files (all pieces verified) and
runs them through ClamAV in small batches.  Verdicts are applied immediately
and handed to the final scan report, so the big end-of-download scan only has
to inspect leftovers.  Downloading is never blocked by a scan.
"""

from __future__ import annotations

import os
import queue
import threading
import time

from . import guard
from .metainfo import FileEntry, MetaInfo


def file_is_complete(meta: MetaInfo, entry: FileEntry, have: set[int]) -> bool:
    if not entry.selected or entry.length <= 0:
        return False
    first = entry.offset // meta.piece_length
    last = (entry.offset + entry.length - 1) // meta.piece_length
    return all(index in have for index in range(first, last + 1))


def completed_files(meta: MetaInfo, have: set[int], already: set[str]):
    for entry in meta.files:
        if entry.relpath in already:
            continue
        if file_is_complete(meta, entry, have):
            already.add(entry.relpath)
            yield entry


class LiveScanner:
    """Background per-file scanner used by the download command."""

    def __init__(self, root: str, policy: guard.Policy, *,
                 log=None) -> None:
        self.root = root
        self.policy = policy
        self.log = log or (lambda _message: None)
        self.verdicts: dict[str, guard.Verdict] = {}
        self.errors: list[str] = []
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self.clamscan = policy.effective_clamav()
        self.clam_ok = False

    def start(self) -> "LiveScanner":
        self._thread = threading.Thread(target=self._run, name="tg-livescan",
                                        daemon=True)
        self._thread.start()
        return self

    def add(self, entry: FileEntry) -> None:
        self._queue.put(entry)

    def finish(self) -> dict[str, guard.Verdict]:
        if self._thread is None:
            return self.verdicts
        self._queue.put(None)
        self._thread.join()
        return self.verdicts

    # -- worker ----------------------------------------------------------
    def _run(self) -> None:
        if self.clamscan:
            ok, detail = guard.clamav_self_test(self.clamscan, 30)
            self.clam_ok = ok
            if not ok:
                self.errors.append(f"ClamAV self-test failed: {detail}")
                self.log("live scan: ClamAV self-test failed; type rules only")
        while True:
            try:
                entry = self._queue.get()
            except Exception:
                break
            if entry is None:
                break
            batch = [entry]
            stop = False
            deadline = time.monotonic() + 2.0
            while len(batch) < 32:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    break
                try:
                    nxt = self._queue.get(timeout=wait)
                except queue.Empty:
                    break
                if nxt is None:
                    stop = True
                    break
                batch.append(nxt)
            self._scan_batch(batch)
            if stop:
                break

    def _scan_batch(self, entries: list[FileEntry]) -> None:
        paths: list[str] = []
        chosen: list[tuple[FileEntry, str]] = []
        for entry in entries:
            path = entry.local_path(self.root)
            if entry.relpath in self.verdicts or not os.path.isfile(path):
                continue
            chosen.append((entry, path))
            paths.append(path)
        if not chosen:
            return
        notes: dict[str, str] = {}
        if self.clam_ok and self.clamscan:
            notes = guard.clamav_scan_files(
                paths, self.clamscan, 0, max_file_mb=0,
                workers=self.policy.effective_workers())
        for entry, path in chosen:
            try:
                if self.clam_ok:
                    note = notes.get(os.path.abspath(path),
                                     "skipped: no ClamAV result")
                else:
                    note = ""       # do not scan again per file
                verdict = guard.scan_file(path, entry.relpath, self.policy,
                                          clamav_note=note)
                guard.apply_policy(self.root, verdict, path, self.policy)
                self.verdicts[entry.relpath] = verdict
                self.log(f"live scan: {entry.relpath} — "
                         f"{verdict.risk_label}")
            except Exception as exc:                  # noqa: BLE001
                self.errors.append(f"{entry.relpath}: {exc}")
                self.log(f"live scan failed for {entry.relpath}: {exc}")
