"""Run a process inside bubblewrap with a minimal view of the filesystem.

The seeder only needs: the share directory (read-only), the application code
(read-only), the Python runtime and DNS configuration. Everything else --
`$HOME`, other projects, documents, keys -- is left out of the sandbox, so even
a bug (or a malicious peer exploiting a parser) cannot read or modify it.

`--unshare-all` gives a private user/pid/ipc/uts/cgroup namespace; networking
is re-shared because sharing a torrent obviously needs it. Access to the host
filesystem is by explicit read-only bind only.
"""

from __future__ import annotations

import os
import shutil

SANDBOX_SHARE = "/share"

__all__ = ["bwrap_available", "build_bwrap_argv", "describe", "SANDBOX_SHARE"]


def bwrap_available() -> bool:
    return shutil.which("bwrap") is not None


def build_bwrap_argv(share_dir: str, repo_dir: str, inner_argv: list[str], *,
                     rw_dir: str | None = None,
                     ro_files: list[str] | None = None,
                     extra_env: dict[str, str] | None = None) -> list[str]:
    """Build the bubblewrap command line for a read-only shared folder.

    The share is exposed at a fixed path (`SANDBOX_SHARE`) because a bind mount
    under `/home` or `/tmp` would be shadowed by the private tmpfs mounts below.
    An optional `rw_dir` (e.g. the app's state folder) is bound read-write so
    the sandboxed process can publish status; no other writable path exists.
    """
    if not os.path.isdir(share_dir):
        raise ValueError(f"share directory does not exist: {share_dir}")
    if not os.path.isdir(repo_dir):
        raise ValueError(f"application directory does not exist: {repo_dir}")
    argv = [
        shutil.which("bwrap") or "bwrap",
        "--die-with-parent",
        "--new-session",
        "--cap-drop", "ALL",
        "--unshare-all",
        "--share-net",
        # runtime
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64",
        "--proc", "/proc",
        "--dev", "/dev",
        # the network stack needs resolver configuration
        "--ro-bind", "/etc/resolv.conf", "/etc/resolv.conf",
        "--ro-bind", "/etc/hosts", "/etc/hosts",
        "--ro-bind", "/etc/nsswitch.conf", "/etc/nsswitch.conf",
    ]
    for optional in ("/etc/gai.conf", "/etc/passwd", "/etc/group",
                     "/etc/ssl/certs", "/usr/share/zoneinfo"):
        if os.path.exists(optional):
            argv += ["--ro-bind", optional, optional]
    argv += [
        # everything else is a private empty tmpfs ...
        "--tmpfs", "/tmp",
        "--tmpfs", "/home",
        "--tmpfs", "/root",
        "--tmpfs", "/var",
        "--tmpfs", "/run",
        # ... then the only user data visible: shared folder read-only,
        "--ro-bind", os.path.abspath(share_dir), SANDBOX_SHARE,
        # application code, read-only,
        "--ro-bind", os.path.abspath(repo_dir), "/opt/torrentguard",
    ]
    for path in ro_files or []:
        argv += ["--ro-bind", os.path.abspath(path), os.path.abspath(path)]
    if rw_dir:
        argv += ["--bind", os.path.abspath(rw_dir), os.path.abspath(rw_dir)]
    argv += [
        "--clearenv",
        "--setenv", "PATH", "/usr/bin:/usr/sbin:/bin",
        "--setenv", "PYTHONPATH", "/opt/torrentguard",
        "--setenv", "HOME", "/tmp",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "TG_SANDBOXED", "1",
    ]
    for key, value in (extra_env or {}).items():
        argv += ["--setenv", key, value]
    return argv + list(inner_argv)


def describe(share_dir: str, repo_dir: str) -> dict:
    return {
        "sandbox": "bubblewrap",
        "available": bwrap_available(),
        "visible": {
            "read_only": [f"{os.path.abspath(share_dir)} -> {SANDBOX_SHARE}",
                          f"{os.path.abspath(repo_dir)} -> /opt/torrentguard",
                          "/usr", "/etc/resolv.conf", "/etc/hosts"],
            "private_empty": ["/home", "/root", "/tmp", "/var", "/run"],
            "network": "shared",
        },
    }
