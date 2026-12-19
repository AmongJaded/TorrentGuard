"""Where downloads go, and what to do when the chosen folder vanishes.

The configured path is still created when it is simply absent.  A path that
cannot be made usable (a dangling symlink to an unplugged disk, a file, a
read-only mount) falls back to the OS user Downloads folder, never deleting
the original entry so the chosen location can work again later.
"""

from __future__ import annotations

import os
import tempfile


def default_downloads_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Downloads")


DEFAULT_DIR = os.path.join(default_downloads_dir(), "TorrentGuard")


def _ensure_dir(folder: str) -> str:
    """Create folder and prove it is writable; return an error or empty."""
    try:
        os.makedirs(folder, exist_ok=True)
        if not os.path.isdir(folder):
            raise NotADirectoryError(f"not a directory: {folder}")
        fd, probe = tempfile.mkstemp(prefix=".torrentguard-write-", dir=folder)
        try:
            os.write(fd, b"x")
        finally:
            os.close(fd)
            try:
                os.unlink(probe)
            except OSError:
                pass
    except OSError as exc:
        return str(exc)
    return ""


def resolve_download_dir(requested: str | os.PathLike[str] | None, *,
                         fallback: str | os.PathLike[str] | None = None
                         ) -> tuple[str, str]:
    """Return (folder, notice), falling back to Downloads when necessary."""
    folder = os.path.abspath(os.path.expanduser(
        os.fspath(requested) if requested else DEFAULT_DIR))
    problem = _ensure_dir(folder)
    if not problem:
        return folder, ""
    fallback_dir = os.path.abspath(os.path.expanduser(
        os.fspath(fallback) if fallback else default_downloads_dir()))
    if os.path.normcase(fallback_dir) == os.path.normcase(folder):
        raise OSError(f"download folder unavailable: {folder} ({problem})")
    fallback_problem = _ensure_dir(fallback_dir)
    if fallback_problem:
        raise OSError(
            f"download folder unavailable: {folder} ({problem}); fallback "
            f"{fallback_dir} is also unavailable ({fallback_problem})")
    return fallback_dir, (f"download folder unavailable: {folder} ({problem}); "
                          f"using {fallback_dir}")
