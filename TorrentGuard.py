#!/usr/bin/env python3
"""TorrentGuard GUI and packaged-helper entry point."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard.gui import run, selftest  # noqa: E402

if __name__ == "__main__":
    if "--tg-cli" in sys.argv:
        from torrentguard.cli import main
        index = sys.argv.index("--tg-cli")
        sys.exit(main(sys.argv[index + 1:]))
    if "--tg-notify" in sys.argv:
        from torrentguard.notifier import main
        index = sys.argv.index("--tg-notify")
        sys.exit(main(sys.argv[index + 1:]))
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    sys.exit(run(args))
