"""How to start a TorrentGuard helper process from this installation.

Normal source/SteamOS installs use ``python -m torrentguard``.  An AppImage
sets ``TORRENTGUARD_SELF`` so detached jobs re-enter the AppImage instead of
the extracted read-only mount.  Other packaged builds can set the same
variable when they need a custom entry point.
"""

from __future__ import annotations

import os
import sys


def command(*args: str, notifier: bool = False) -> list[str]:
    entry = "--tg-notify" if notifier else "--tg-cli"
    appimage = os.environ.get("TORRENTGUARD_SELF")
    if appimage:
        return [appimage, entry, *args]
    if getattr(sys, "frozen", False):
        # PyInstaller's sys.executable is TorrentGuard.exe; `-m torrentguard`
        # would be interpreted by the exe itself, not by Python.
        return [sys.executable, entry, *args]
    module = "torrentguard.notifier" if notifier else "torrentguard"
    return [sys.executable, "-m", module, *args]
