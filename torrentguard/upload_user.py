"""Run the uploader as a separate Unix user (root-free app side).

The system user is created once by `tools/install_upload_user.sh` (it needs
root).  Everything after that works without privilege:

  * detect the user and whether `sudo -n -u USER` actually works,
  * grant the uploader **read-only** access to exactly the shared folder, the
    .torrent file and the app code, using POSIX ACLs (`u:USER:rX`, plus `x` on
    parent directories so it can traverse but not list them),
  * launch the seeder as that user inside bubblewrap, so two independent
    boundaries apply: a different UID *and* a mount namespace that hides the
    rest of the filesystem.

If the user is missing (or sudo is not allowed), callers fall back to the
plain bubblewrap sandbox, which is what a normal user can do on their own.
"""

from __future__ import annotations

import os
try:
    import pwd
except ImportError:            # Windows has no pwd module
    pwd = None
import shutil
import subprocess
import time

__all__ = [
    "DEFAULT_USER",
    "user_exists",
    "detect",
    "prepare_acl",
    "run_as_prefix",
    "state_dir",
    "status_path",
]

DEFAULT_USER = "tgupload"
STATE_DIR = "/var/lib/torrentguard/state"
_CHECK_TTL = 30.0
_check_cache: dict[str, tuple[float, dict]] = {}


def user_exists(user: str = DEFAULT_USER) -> dict | None:
    if pwd is None:
        return None
    try:
        entry = pwd.getpwnam(user)
    except KeyError:
        return None
    return {"user": entry.pw_name, "uid": entry.pw_uid, "gid": entry.pw_gid,
            "home": entry.pw_dir}


def state_dir() -> str:
    return STATE_DIR


def status_path(tag: str = "seed") -> str:
    """A status-file path readable by the desktop user and writable by the
    uploader: the shared state dir when the separate user exists, else the
    desktop user's own state dir."""
    name = f"{tag}-{int(time.time())}-{os.getpid()}.json"
    if detect()["available"]:
        # the seeder runs as the upload user, so it can write here even though
        # the desktop user cannot; only require that the directory exists
        if os.path.isdir(STATE_DIR):
            return os.path.join(STATE_DIR, name)
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            return os.path.join(STATE_DIR, name)
        except OSError:
            pass
    base = os.path.join(os.path.expanduser("~"), ".local", "state", "torrentguard")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, name)


def detect(user: str = DEFAULT_USER) -> dict:
    """Is the separate uploader usable? Cached for a few seconds."""
    now = time.monotonic()
    cached = _check_cache.get(user)
    if cached and now - cached[0] < _CHECK_TTL:
        return dict(cached[1])
    result = {"available": False, "user": user, "reason": "", "uid": None}
    entry = user_exists(user)
    if entry is None:
        result["reason"] = (f"user {user} does not exist "
                            f"(run tools/install_upload_user.sh with sudo)")
    elif not shutil.which("sudo"):
        result["reason"] = "sudo is not installed"
    else:
        try:
            probe = subprocess.run(
                ["sudo", "-n", "-u", user, "/usr/bin/python3", "-c",
                 "import os;print(os.getuid())"],
                capture_output=True, text=True, timeout=8)
        except (OSError, subprocess.SubprocessError) as exc:
            result["reason"] = f"cannot probe sudo: {exc}"
        else:
            if probe.returncode == 0 and probe.stdout.strip().isdigit():
                result["available"] = True
                result["uid"] = int(probe.stdout.strip())
            else:
                result["reason"] = ("sudo is not allowed non-interactively "
                                    "(run tools/fix_upload_sudo.sh with sudo)")
    _check_cache[user] = (now, dict(result))
    return result


def run_as_prefix(user: str = DEFAULT_USER) -> list[str]:
    return ["sudo", "-n", "-u", user, "--"]


def _parents(path: str) -> list[str]:
    out = []
    current = os.path.dirname(os.path.abspath(path))
    while current and current != "/":
        out.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return out


def prepare_acl(paths: list[str], user: str = DEFAULT_USER) -> tuple[bool, str]:
    """Grant the uploader read/traverse on `paths` only (no copy, no chmod).

    Directories get `rX` recursively (X = execute only where already set, i.e.
    directories).  Parent directories of every path get `x` only, so the
    uploader can reach it but cannot list the tree.
    """
    setfacl = shutil.which("setfacl")
    if not setfacl:
        return False, "setfacl is not installed (acl package missing)"
    spec_owner = f"u:{user}:x"
    for path in paths:
        if not os.path.exists(path):
            return False, f"does not exist: {path}"
        for parent in _parents(path):
            try:
                subprocess.run([setfacl, "-m", spec_owner, parent],
                               capture_output=True, timeout=15, check=False)
            except (OSError, subprocess.SubprocessError):
                pass          # traversing an already-executable dir is fine
        spec = f"u:{user}:rX" if os.path.isdir(path) else f"u:{user}:r"
        flag = "-R" if os.path.isdir(path) else "-m"
        args = [setfacl, flag, "-m", spec, path] if flag == "-R" else [
            setfacl, "-m", spec, path]
        try:
            proc = subprocess.run(args, capture_output=True, text=True,
                                  timeout=600)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"setfacl failed on {path}: {exc}"
        if proc.returncode != 0:
            return False, (f"setfacl failed on {path}: "
                           f"{(proc.stderr or proc.stdout).strip()[:200]}")
    return True, ""
