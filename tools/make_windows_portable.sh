#!/usr/bin/env bash
# Build a portable Windows folder using WinPython (Python + Tk bundled).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${TORRENTGUARD_VERSION:-$(python3 -c 'from torrentguard import __version__; print(__version__)')}"
DIST="$ROOT/dist"; CACHE="$ROOT/packaging/windows/WinPython64-3.14.10.0dot.exe"
if [[ ! -f "$CACHE" ]]; then
    mkdir -p "$(dirname "$CACHE")"
    curl -L --fail --retry 3 -o "$CACHE" \
      https://github.com/winpython/winpython/releases/download/2026-04/WinPython64-3.14.10.0dot.exe
fi
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/tg-win-XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/TorrentGuard"
WPY="$STAGE/wpy"; mkdir -p "$WPY"; (cd "$WPY" && 7z x -y "$CACHE" >/dev/null)
mv "$WPY"/WPy64-* "$STAGE/TorrentGuard/python"
mkdir -p "$STAGE/TorrentGuard/app"
cp -a "$ROOT/TorrentGuard.py" "$ROOT/torrentguard" "$ROOT/assets" \
      "$ROOT/README.md" "$ROOT/LICENSE" "$STAGE/TorrentGuard/app/"
find "$STAGE/TorrentGuard/app" -name __pycache__ -type d -prune -exec rm -rf {} + || true
find "$STAGE/TorrentGuard/app" -name '*.pyc' -delete || true
cat > "$STAGE/TorrentGuard/run-torrentguard.cmd" <<'RUN'
@echo off
setlocal
"%~dp0python\python\python.exe" "%~dp0app\TorrentGuard.py" %*
RUN
cat > "$STAGE/TorrentGuard/README-WINDOWS.txt" <<'TXT'
TorrentGuard portable for Windows
=================================
Double-click run-torrentguard.cmd (or create a shortcut to it).

Bundled: Python 3.14 + Tk. Your downloads and settings go under
%USERPROFILE%\.local\state\torrentguard and %USERPROFILE%\Downloads\TorrentGuard.

Windows support status:
- download engine, torrent parsing, GUI, type/structure scanning: ported and
  exercised under Wine
- ClamAV content scanning: no Windows ClamAV binary is bundled; install
  ClamAV for Windows separately or use the type rules
- VPN binding, bubblewrap sandbox, non-root upload user, and the Linux
  listening-socket audit are Linux-only and are disabled on Windows
- detached paused/stopped jobs use Windows process groups; sharing is not
  available on this build

This is not a feature-identical replacement for the SteamOS build.
TXT
mkdir -p "$DIST"
OUT="$DIST/TorrentGuard-$VERSION-windows-portable.zip"
( cd "$STAGE" && zip -qr "$OUT" "TorrentGuard" )
ls -lh "$OUT"
( cd "$DIST" && sha256sum "$(basename "$OUT")" )
