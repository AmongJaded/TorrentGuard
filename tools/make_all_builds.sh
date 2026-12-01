#!/usr/bin/env bash
# Build every locally producible artifact. The Windows source/portable kit is
# tested under Wine; the Linux artifacts are tested locally.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
"$ROOT/tools/make_release.sh"
"$ROOT/tools/make_appimage.sh"
"$ROOT/tools/make_flatpak.sh"
if [[ -n "${TORRENTGUARD_WINE:-}" ]]; then
    "$ROOT/tools/make_windows_exe.sh"
else
    "$ROOT/tools/make_windows_portable.sh"
fi
echo "All builds written to $ROOT/dist"
