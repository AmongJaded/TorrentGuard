#!/usr/bin/env bash
# Cross-build the Windows TorrentGuard.exe on Linux using Wine + WinPython.
#
# Requirements: wine, 7z, curl, unzip.  The result is a portable folder with
# TorrentGuard.exe (PyInstaller), its _internal runtime, and the official
# Windows ClamAV runtime.  A Windows build machine can use
# packaging/windows/build.ps1 instead.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${TORRENTGUARD_VERSION:-$(python3 -c 'from torrentguard import __version__; print(__version__)')}"
WINE="${TORRENTGUARD_WINE:-$(command -v wine || true)}"
if [[ -z "$WINE" ]]; then
    echo "set TORRENTGUARD_WINE to a wine binary (portable Wine works)" >&2
    exit 1
fi
WINPREFIX="${TORRENTGUARD_WINEPREFIX:-${WINEPREFIX:-$HOME/.cache/torrentguard-wine/prefix}}"
export WINEPREFIX="$WINPREFIX" WINEDEBUG="${WINEDEBUG:--all}"
CACHE="$ROOT/packaging/windows/winpython-build"
if [[ ! -f "$CACHE/python/python.exe" ]]; then
    rm -rf "$CACHE"
    mkdir -p "$CACHE"
    installer="$ROOT/packaging/windows/WinPython64-3.14.10.0dot.exe"
    [[ -f "$installer" ]] || {
        echo "missing $installer (the normal portable build fetches it)" >&2
        exit 1
    }
    tmp="$(mktemp -d "${TMPDIR:-/tmp}/tg-winpy-XXXXXX")"
    trap 'rm -rf "$tmp"' EXIT
    ( cd "$tmp" && 7z x -y "$installer" >/dev/null )
    cp -a "$tmp"/WPy64-*/. "$CACHE"/
fi
PY="$CACHE/python/python.exe"
if ! "$WINE" "$PY" -c "import PyInstaller" >/dev/null 2>&1; then
    "$WINE" "$PY" -m pip install --disable-pip-version-check --no-input pyinstaller
fi

"$ROOT/tools/install_clamav_windows.sh" >/dev/null
CLAM="$ROOT/packaging/windows/clamav-win"

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/tg-win-exe-XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
APP="$STAGE/app"
mkdir -p "$APP"
cp -a "$ROOT/TorrentGuard.py" "$ROOT/TorrentGuardCLI.py" "$ROOT/torrentguard" "$ROOT/assets" \
      "$ROOT/README.md" "$ROOT/LICENSE" "$APP/"
find "$APP" -name __pycache__ -type d -prune -exec rm -rf {} + || true
find "$APP" -name '*.pyc' -delete || true

( cd "$APP" && "$WINE" "$PY" -m PyInstaller --noconfirm --clean \
    --windowed --name TorrentGuard --distpath dist-gui --workpath build-gui \
    --add-data 'assets;assets' TorrentGuard.py >/tmp/tg-win-pyi.log 2>&1 ) || {
    tail -40 /tmp/tg-win-pyi.log >&2
    exit 1
}
( cd "$APP" && "$WINE" "$PY" -m PyInstaller --noconfirm --clean \
    --console --name tgcli --distpath dist-cli --workpath build-cli \
    --add-data 'assets;assets' TorrentGuardCLI.py >/tmp/tg-win-pyi-cli.log 2>&1 ) || {
    tail -40 /tmp/tg-win-pyi-cli.log >&2
    exit 1
}
GUI_DIST="$APP/dist-gui/TorrentGuard"
CLI_DIST="$APP/dist-cli/tgcli"
OUT="$STAGE/TorrentGuard"
mkdir -p "$OUT"
cp -a "$GUI_DIST/." "$OUT/"
cp "$CLI_DIST/tgcli.exe" "$OUT/tgcli.exe"
cp "$ROOT/LICENSE" "$OUT/LICENSE"
rm -rf "$OUT/app" "$OUT/build" "$OUT/dist"
mkdir -p "$OUT/_internal/vendor"
cp -a "$CLAM" "$OUT/_internal/vendor/clamav-win"
cat > "$OUT/run-torrentguard.cmd" <<'RUN'
@echo off
start "" "%~dp0TorrentGuard.exe" %*
RUN
cat > "$OUT/README-WINDOWS.txt" <<'TXT'
TorrentGuard portable for Windows
=================================
Double-click TorrentGuard.exe.

Bundled: Python 3.14 + Tk and the official Windows ClamAV engine/database.
Windows support:
- GUI, torrent parsing, download engine, safe mode, resume, detached jobs
- type/structure scanning and full ClamAV content scanning with freshclam
- VPN interface detection/binding (same fail-closed guard as Linux)
- sharing runs as the current user; there is no bubblewrap/AppContainer
  boundary on Windows (the Linux build keeps that boundary)
- pause/resume uses the Windows native process suspend/resume calls
- console commands: tgcli.exe info/scan/download/seed/...; GUI: TorrentGuard.exe

This build is self-contained. Settings and download state go under
%USERPROFILE%\.local\state\torrentguard.
TXT

mkdir -p "$ROOT/dist"
ZIP="$ROOT/dist/TorrentGuard-$VERSION-windows-portable.zip"
rm -f "$ZIP"
( cd "$STAGE" && zip -qr "$ZIP" TorrentGuard )
ls -lh "$ZIP"
( cd "$ROOT/dist" && sha256sum "$(basename "$ZIP")" )

# Smoke-test the generated executable through the same Wine prefix.
DISPLAY="${DISPLAY:-:0}" "$WINE" "$OUT/TorrentGuard.exe" --selftest

ISCC="${TORRENTGUARD_ISCC:-}"
if [[ -n "$ISCC" ]]; then
    rm -rf "$ROOT/dist/TorrentGuard"
    cp -a "$OUT" "$ROOT/dist/TorrentGuard"
    ROOT_WIN="Z:$(printf '%s' "$ROOT" | sed 's|/|\\|g')"
    DISPLAY="${DISPLAY:-:0}" "$WINE" "$ISCC" \
        "$ROOT_WIN\\packaging\\windows\\TorrentGuard.iss"
    ls -lh "$ROOT/dist/TorrentGuard-$VERSION-windows-setup.exe"
fi
