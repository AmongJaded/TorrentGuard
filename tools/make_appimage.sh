#!/usr/bin/env bash
# Build a self-contained x86_64 AppImage using the host Python/Tk + vendored ClamAV.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${TORRENTGUARD_VERSION:-$(python3 -c 'from torrentguard import __version__; print(__version__)')}"
DIST="$ROOT/dist"; STAGE="$(mktemp -d "${TMPDIR:-/tmp}/tg-appimage-XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
APPDIR="$STAGE/TorrentGuard.AppDir"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib" "$APPDIR/opt/torrentguard"
cp -a "$ROOT/TorrentGuard.py" "$ROOT/torrentguard" "$ROOT/assets" \
      "$ROOT/bin" "$ROOT/tools" "$ROOT/install.sh" "$ROOT/README.md" \
      "$ROOT/LICENSE" "$ROOT/docs" "$APPDIR/opt/torrentguard/"
if [[ -d "$ROOT/vendor/clamav" ]]; then
    mkdir -p "$APPDIR/opt/torrentguard/vendor"
    cp -a "$ROOT/vendor/clamav" "$APPDIR/opt/torrentguard/vendor/"
fi
find "$APPDIR/opt/torrentguard" -name __pycache__ -type d -prune -exec rm -rf {} + || true
find "$APPDIR/opt/torrentguard" -name '*.pyc' -delete || true
# Bundle the host Python, stdlib and Tk so the image does not depend on the
# target distro's Python version. The host and SteamOS share the same glibc.
cp -L /usr/bin/python3.14 "$APPDIR/usr/bin/python3"
cp -L /usr/lib/libpython3.14.so.1.0 "$APPDIR/usr/lib/"
cp -L /usr/lib/libtk8.6.so "$APPDIR/usr/lib/"
cp -L /usr/lib/libtcl8.6.so "$APPDIR/usr/lib/"
cp -a /usr/lib/python3.14 "$APPDIR/usr/lib/"
cp -a /usr/lib/tcl8.6 /usr/lib/tk8.6 "$APPDIR/usr/lib/"
cat > "$APPDIR/AppRun" <<'RUN'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
export PYTHONHOME="$HERE/usr"
export LD_LIBRARY_PATH="$HERE/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export TCL_LIBRARY="$HERE/usr/lib/tcl8.6"
export TK_LIBRARY="$HERE/usr/lib/tk8.6"
if [ -n "${APPIMAGE:-}" ]; then export TORRENTGUARD_SELF="$APPIMAGE"; fi
exec "$HERE/usr/bin/python3" "$HERE/opt/torrentguard/TorrentGuard.py" "$@"
RUN
chmod 755 "$APPDIR/AppRun"
mkdir -p "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp "$ROOT/packaging/appimage/TorrentGuard.desktop" "$APPDIR/TorrentGuard.desktop"
cp "$ROOT/assets/icon-256.png" "$APPDIR/TorrentGuard.png"
cp "$ROOT/assets/icon-256.png" "$APPDIR/.DirIcon"
cp "$ROOT/packaging/appimage/TorrentGuard.desktop" "$APPDIR/usr/share/applications/"
cp "$ROOT/assets/icon-256.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/torrentguard.png"
chmod 755 "$APPDIR/usr/bin/python3"
# Runtime is cached under packaging/appimage; it is not installed system-wide.
RT="$ROOT/packaging/appimage/runtime-x86_64"
if [[ ! -x "$RT" ]]; then
    curl -L --fail --retry 3 -o "$RT" \
      https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64
    chmod +x "$RT"
fi
mksquashfs "$APPDIR" "$STAGE/payload.squashfs" -noappend -comp gzip -quiet
mkdir -p "$DIST"
OUT="$DIST/TorrentGuard-$VERSION-x86_64.AppImage"
cat "$RT" "$STAGE/payload.squashfs" > "$OUT"
chmod 755 "$OUT"
(cd "$DIST" && sha256sum "$(basename "$OUT")")
