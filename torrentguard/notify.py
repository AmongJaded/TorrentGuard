"""Desktop notifications, best effort (silently does nothing without a bus)."""

from __future__ import annotations

import os
import shutil
import subprocess

__all__ = ["notify"]


def notify(title: str, body: str = "") -> bool:
    if os.environ.get("TG_NO_NOTIFY"):
        return False
    exe = shutil.which("notify-send")
    if not exe:
        return False
    try:
        subprocess.run([exe, "--app-name=TorrentGuard", "-t", "8000",
                        str(title)[:120], str(body)[:400]],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=False)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
