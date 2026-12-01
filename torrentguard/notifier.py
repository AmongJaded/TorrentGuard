"""Actionable desktop notifications.

`notify-send --action ... --wait` keeps a process alive until the notification
is clicked or expires; this module is that process. It opens the download
folder (or report folder) when the notification body or its button is clicked.

The GUI has its own in-app banner as a fallback for desktops that do not show
notification actions.
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess


def _env() -> dict:
    env = dict(os.environ)
    uid = getattr(os, "getuid", lambda: 0)()
    if not env.get("DBUS_SESSION_BUS_ADDRESS"):
        bus = f"unix:path=/run/user/{uid}/bus"
        if os.path.exists(f"/run/user/{uid}/bus"):
            env["DBUS_SESSION_BUS_ADDRESS"] = bus
    if not env.get("DISPLAY"):
        env["DISPLAY"] = ":0"
        auths = sorted(glob.glob(f"/run/user/{uid}/xauth_*"))
        if auths:
            env.setdefault("XAUTHORITY", auths[-1])
    return env


def open_path(path: str, *, runner=None) -> bool:
    """Open a folder/file with the desktop opener; returns True if launched."""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.exists(path):
        return False
    if os.name == "nt":
        try:
            os.startfile(path)  # type: ignore[attr-defined]
            return True
        except OSError:
            return False
    runner = runner or subprocess.Popen
    for opener in ("xdg-open", "kioclient6", "kioclient"):
        exe = shutil.which(opener)
        if not exe:
            continue
        try:
            runner([exe, path], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, env=_env())
            return True
        except OSError:
            continue
    return False


def send(title: str, body: str, path: str = "", label: str = "") -> bool:
    exe = shutil.which("notify-send")
    if not exe:
        return False
    target = os.path.abspath(os.path.expanduser(path)) if path else ""
    if target and not os.path.exists(target):
        target = ""
    label = label or ("Open folder" if os.path.isdir(target) else "Open")
    argv = [exe, "--app-name=TorrentGuard", "-t", "12000"]
    icon = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "assets", "icon-64.png")
    if os.path.isfile(icon):
        argv.append("--icon=" + icon)
    argv.append(f"--action=default={label}")
    if target:
        argv += ["--wait"]
    argv += [str(title)[:120], str(body)[:400]]
    try:
        if not target:
            subprocess.run(argv, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5, check=False,
                           env=_env())
            return True
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True,
                                env=_env())
        action = (proc.stdout.readline() or "").strip()
        if action:
            open_path(target)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="torrentguard.notifier")
    parser.add_argument("--title", required=True)
    parser.add_argument("--body", default="")
    parser.add_argument("--path", default="")
    parser.add_argument("--label", default="")
    args = parser.parse_args(argv)
    return 0 if send(args.title, args.body, args.path, args.label) else 1


if __name__ == "__main__":
    raise SystemExit(main())
