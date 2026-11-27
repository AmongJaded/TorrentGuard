"""Desktop notifications, best effort (silently does nothing without a bus)."""

from __future__ import annotations

import os
import shutil
import subprocess

from . import runtime
import sys

__all__ = ["notify"]


def notify(title: str, body: str = "", *, path: str = "",
           label: str = "") -> bool:
    """Notify; when path is given the notification has an Open action."""
    if os.environ.get("TG_NO_NOTIFY"):
        return False
    exe = shutil.which("notify-send")
    if not exe:
        return False
    if path:
        # A helper stays alive while notify-send waits for the user to click.
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ)
        env["PYTHONPATH"] = root + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        try:
            subprocess.Popen(
                runtime.command(
                    "--title", str(title)[:120], "--body", str(body)[:400],
                    "--path", os.path.abspath(os.path.expanduser(path)),
                    "--label", label, notifier=True),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, start_new_session=True, env=env)
            return True
        except (OSError, subprocess.SubprocessError):
            return False
    icon = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "assets", "icon-64.png")
    argv = [exe, "--app-name=TorrentGuard", "-t", "8000"]
    if os.path.isfile(icon):
        argv.append("--icon=" + icon)
    argv += [str(title)[:120], str(body)[:400]]
    try:
        subprocess.run(argv,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=False)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
