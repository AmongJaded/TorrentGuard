#!/usr/bin/env python3
"""TorrentGuard console entry point for the packaged Windows build."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard.cli import main  # noqa: E402


def run(argv: list[str]) -> int:
    if "--tg-cli" in argv:
        argv = argv[argv.index("--tg-cli") + 1:]
    elif "--tg-notify" in argv:
        from torrentguard.notifier import main as notify_main
        return notify_main(argv[argv.index("--tg-notify") + 1:])
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
