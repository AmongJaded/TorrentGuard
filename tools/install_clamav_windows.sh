#!/usr/bin/env bash
# Fetch the official Windows ClamAV runtime and database for the portable build.
#
# Linux cross-builds use this cache; a Windows build machine can instead run
# packaging/windows/build.ps1 with the same vendor directory.  ClamAV's own
# license is copied next to the binaries.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${CLAMAV_WIN_VERSION:-1.5.5}"
CACHE="${TORRENTGUARD_WIN_CLAMAV_CACHE:-$ROOT/packaging/windows/clamav-win}"
ZIP="$ROOT/packaging/windows/clamav-$VERSION.win.x64.zip"
URL="https://github.com/Cisco-Talos/clamav/releases/download/clamav-$VERSION/clamav-$VERSION.win.x64.zip"

mkdir -p "$(dirname "$ZIP")"
if [[ ! -d "$CACHE" ]]; then
    if [[ ! -f "$ZIP" ]]; then
        echo "downloading ClamAV $VERSION for Windows ..." >&2
        curl -L --fail --retry 3 -o "$ZIP.part" "$URL"
        mv "$ZIP.part" "$ZIP"
    fi
    TMP="$(mktemp -d "${TMPDIR:-/tmp}/tg-win-clamav-XXXXXX")"
    trap 'rm -rf "$TMP"' EXIT
    ( cd "$TMP" && unzip -q "$ZIP" )
    src="$TMP/clamav-$VERSION.win.x64"
    mkdir -p "$CACHE"
    cp "$src/clamscan.exe" "$src/freshclam.exe" "$CACHE/"
    cp "$src"/*.dll "$CACHE/"
    cp -a "$src/certs" "$CACHE/"
    cp "$src/COPYING.txt" "$CACHE/" 2>/dev/null || true
    cp -a "$src/COPYING" "$CACHE/" 2>/dev/null || true
    if [[ -d "$ROOT/vendor/clamav/db" ]]; then
        mkdir -p "$CACHE/db"
        cp "$ROOT/vendor/clamav/db"/*.cvd "$CACHE/db/"
    fi
fi

if [[ ! -x "$CACHE/clamscan.exe" ]]; then
    echo "ClamAV Windows runtime missing: $CACHE/clamscan.exe" >&2
    exit 1
fi
if [[ ! -d "$CACHE/db" || -z "$(ls -A "$CACHE/db" 2>/dev/null)" ]]; then
    echo "note: no initial ClamAV database in $CACHE/db; freshclam will fetch it on first scan" >&2
fi
printf '%s\n' "$CACHE"
