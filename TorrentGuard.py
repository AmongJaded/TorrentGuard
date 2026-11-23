#!/usr/bin/env python3
"""TorrentGuard GUI entry point."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard.gui import run, selftest  # noqa: E402

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    sys.exit(run(args))
