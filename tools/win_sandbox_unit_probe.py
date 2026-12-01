"""Exercise torrentguard.win_sandbox on a native Windows runner."""
import os
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from torrentguard import win_sandbox  # noqa: E402


def main() -> int:
    print("available", win_sandbox.available())
    work = tempfile.mkdtemp(prefix="tg-winsandbox-")
    marker = os.path.join(work, "ok.txt")
    try:
        code = win_sandbox.run(
            ["C:\\Windows\\System32\\cmd.exe", "/c",
             f'echo module-ok > "{marker}"'],
            read_dirs=[], write_dirs=[work], read_files=[],
            cwd=work)
        print("exit", code)
        print("marker", os.path.isfile(marker),
              open(marker).read().strip() if os.path.isfile(marker) else "")
        return 0 if code == 0 and os.path.isfile(marker) else 1
    except Exception:
        traceback.print_exc()
        return 1


raise SystemExit(main())
