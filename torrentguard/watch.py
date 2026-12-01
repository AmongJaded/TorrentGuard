"""Watch a folder for new .torrent / .magnet files and queue downloads.

The watcher is itself a background job (see jobs.py).  It only looks at the
top level of the watched folder, waits for files to stop growing, validates
them, queues a detached download, then moves the source into
``.torrentguard-watched/`` so it is never picked up twice.
"""

from __future__ import annotations

import os
import shutil
import time

from . import runtime, jobs, metainfo

WATCHED_DIRNAME = ".torrentguard-watched"
SUFFIXES = (".torrent", ".magnet")


def pending_files(directory: str) -> list[str]:
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    found = []
    for name in names:
        path = os.path.join(directory, name)
        if not name.lower().endswith(SUFFIXES) or os.path.islink(path):
            continue
        if os.path.isfile(path):
            found.append(path)
    return found


def read_source(path: str) -> str | None:
    """Return the download argument for a .torrent/.magnet, or None."""
    if path.lower().endswith(".magnet"):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read(8192).strip()
        except OSError:
            return None
        if not text.lower().startswith("magnet:?"):
            return None
        try:
            metainfo.parse_magnet(text)
        except Exception:
            return None
        return text
    try:
        metainfo.read_torrent_file(path)
    except (OSError, metainfo.TorrentError):
        return None
    return os.path.abspath(path)


def _archive_target(source: str, directory: str) -> str:
    target_dir = os.path.join(directory, WATCHED_DIRNAME)
    os.makedirs(target_dir, mode=0o700, exist_ok=True)
    name = os.path.basename(source)
    target = os.path.join(target_dir, name)
    stem, ext = os.path.splitext(target)
    number = 1
    while os.path.exists(target):
        target = f"{stem}-{number}{ext}"
        number += 1
    return target


def archive(source: str, directory: str, *, copy: bool = False) -> str:
    target = _archive_target(source, directory)
    if copy:
        shutil.copy2(source, target)
    else:
        shutil.move(source, target)
    return target


def download_argv(source: str, download_dir: str) -> list[str]:
    return runtime.command("download", source,
            "-d", download_dir, "--yes", "--quiet")


def process_once(directory: str, download_dir: str, *,
                 spawn=jobs.spawn, log=print,
                 settled: dict | None = None) -> int:
    """Queue every ready file once; returns how many downloads were started."""
    settled = {} if settled is None else settled
    started = 0
    for path in pending_files(directory):
        try:
            stat = os.stat(path)
        except OSError:
            continue
        stamp = (stat.st_size, stat.st_mtime_ns)
        previous = settled.get(path)
        settled[path] = stamp
        if previous != stamp:
            # give the writing process one more interval to finish
            if stat.st_size > 0 and time.time() - stat.st_mtime < 2.0:
                continue
        source = read_source(path)
        if source is None:
            log(f"watcher: not a usable torrent/magnet yet: {path}")
            continue
        archived = ""
        if path.lower().endswith(".torrent"):
            # The detached download must not race the watcher moving its
            # source away.  Give the job a stable copy in the archive folder.
            try:
                archived = archive(path, directory, copy=True)
            except OSError as exc:
                log(f"watcher: could not archive {path}: {exc}")
                continue
            source = archived
        try:
            spawn(download_argv(source, download_dir), kind="download",
                  label=os.path.basename(path)[:60],
                  extra={"download_dir": download_dir, "source": source})
        except Exception as exc:                     # noqa: BLE001
            if archived:
                try:
                    os.unlink(archived)
                except OSError:
                    pass
            log(f"watcher: could not queue {path}: {exc}")
            continue
        if archived:
            try:
                os.unlink(path)
            except OSError:
                log(f"watcher: queued, but could not remove {path}")
        else:
            try:
                archive(path, directory)
            except OSError as exc:
                log(f"watcher: queued, but could not archive {path}: {exc}")
        settled.pop(path, None)
        started += 1
        log(f"watcher: queued {os.path.basename(path)}")
    return started


def watch(directory: str, download_dir: str, *, interval: float = 5.0,
          once: bool = False, spawn=jobs.spawn, log=print) -> int:
    settled: dict = {}
    total = 0
    while True:
        total += process_once(directory, download_dir, spawn=spawn,
                              log=log, settled=settled)
        if once:
            return total
        time.sleep(max(1.0, interval))
