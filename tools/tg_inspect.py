#!/usr/bin/env python3
"""Offline .torrent inspector: what is in this file, and how risky is each part?

Reads a .torrent (or a magnet link's hash is NOT accepted — no network here),
never downloads anything and never writes to the network. Output is JSON so it
can be consumed by a tool or a human.

    python3 tg_inspect.py --torrent /path/file.torrent
    python3 tg_inspect.py --torrent /path/file.torrent --pretty

Exit codes: 0 ok, 1 unreadable/invalid torrent, 2 parsed but something is
rated DANGER (so a caller can gate on it).
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from torrentguard import metainfo  # noqa: E402
from torrentguard.signatures import Risk  # noqa: E402


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TiB"


def inspect(path: str) -> dict:
    meta = metainfo.read_torrent_file(path)
    summary = meta.risk_summary()
    files = []
    for entry in meta.files:
        files.append({
            "path": entry.relpath,
            "size": entry.length,
            "size_human": human(entry.length),
            "risk": entry.risk.label,
            "kind": entry.assessment.kind if entry.assessment else "unknown",
            "selected_by_safe_mode": entry.selected,
            "reasons": list(entry.assessment.reasons) if entry.assessment else [],
        })
    return {
        "torrent": os.path.basename(path),
        "name": meta.name,
        "info_hash": meta.info_hash_hex,
        "total_size": meta.total_length,
        "total_size_human": human(meta.total_length),
        "piece_length": meta.piece_length,
        "piece_count": meta.piece_count,
        "file_count": len(meta.files),
        "trackers": meta.trackers,
        "private": meta.private,
        "comment": meta.comment[:300],
        "created_by": meta.created_by,
        "overall_risk": summary["overall"],
        "risk_counts": summary["counts"],
        "dangerous_files": summary["dangerous"],
        "caution_files": summary["caution"],
        "hidden_executables_blocked": sum(
            1 for f in meta.files if f.risk == Risk.DANGER),
        "warnings": meta.warnings,
        "files": files,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--torrent", required=True, help="path to a .torrent file")
    parser.add_argument("--pretty", action="store_true",
                        help="indent the JSON output")
    args = parser.parse_args(argv)
    try:
        report = inspect(args.torrent)
    except (metainfo.TorrentError, OSError) as exc:
        json.dump({"error": str(exc)}, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 1
    json.dump(report, sys.stdout, indent=2 if args.pretty else None,
              ensure_ascii=False)
    sys.stdout.write("\n")
    return 2 if report["dangerous_files"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
