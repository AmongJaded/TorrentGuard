#!/usr/bin/env bash
# Build a user-installable Flatpak bundle. Uses the GNOME runtime's Python ABI
# and bundles the host Python/Tk + vendored ClamAV, because the runtime has no
# tkinter module.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${TORRENTGUARD_VERSION:-$(python3 -c 'from torrentguard import __version__; print(__version__)')}"
DIST="$ROOT/dist"; STAGE="$(mktemp -d "${TMPDIR:-/tmp}/tg-flatpak-XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
APP="$STAGE/app"; REPO="$STAGE/repo"
mkdir -p "$APP/files/bin" "$APP/files/opt/torrentguard" "$APP/files/usr/lib" \
         "$APP/files/share/applications" "$APP/files/share/icons/hicolor/256x256/apps"
cp -a "$ROOT/TorrentGuard.py" "$ROOT/torrentguard" "$ROOT/assets" "$ROOT/bin" \
      "$ROOT/tools" "$ROOT/install.sh" "$ROOT/README.md" "$ROOT/LICENSE" \
      "$ROOT/docs" "$APP/files/opt/torrentguard/"
if [[ -d "$ROOT/vendor/clamav" ]]; then
    mkdir -p "$APP/files/opt/torrentguard/vendor"
    cp -a "$ROOT/vendor/clamav" "$APP/files/opt/torrentguard/vendor/"
fi
find "$APP/files/opt/torrentguard" -name __pycache__ -type d -prune -exec rm -rf {} + || true
find "$APP/files/opt/torrentguard" -name '*.pyc' -delete || true
# Same host Python/Tk bundle as the AppImage. The GNOME runtime is glibc-newer.
cp -L /usr/bin/python3.14 "$APP/files/usr/bin-python3"
cp -L /usr/lib/libpython3.14.so.1.0 "$APP/files/usr/lib/"
cp -L /usr/lib/libtk8.6.so "$APP/files/usr/lib/"
cp -L /usr/lib/libtcl8.6.so "$APP/files/usr/lib/"
cp -a /usr/lib/python3.14 "$APP/files/usr/lib/"
cp -a /usr/lib/tcl8.6 /usr/lib/tk8.6 "$APP/files/usr/lib/"
# ClamAV's vendored engine still needs its distro shared libraries inside the
# Flatpak sandbox. Copy the closure (except glibc) into the vendor lib dir.
for binary in "$APP/files/opt/torrentguard/vendor/clamav/usr/bin/clamscan"               "$APP/files/opt/torrentguard/vendor/clamav/usr/bin/freshclam"; do
    [[ -x "$binary" ]] || continue
    LD_LIBRARY_PATH="$APP/files/opt/torrentguard/vendor/clamav/usr/lib" \
      ldd "$binary" 2>/dev/null | awk '$2 == "=>" {print $3}' | \
      while read -r lib; do
          [[ -f "$lib" ]] || continue
          [[ "$(dirname "$lib")" == "$APP/files/opt/torrentguard/vendor/clamav/usr/lib" ]] && continue
          case "$(basename "$lib")" in
              libc.so.*|libm.so.*|libpthread.so.*|libdl.so.*|librt.so.*|ld-linux*) continue ;;
          esac
          cp -Lf "$lib" "$APP/files/opt/torrentguard/vendor/clamav/usr/lib/"
      done
done
mkdir -p "$APP/files/usr/bin"
mv "$APP/files/usr/bin-python3" "$APP/files/usr/bin/python3"
chmod 755 "$APP/files/usr/bin/python3"
cat > "$APP/files/bin/torrentguard" <<'RUN'
#!/bin/sh
export PYTHONHOME=/app/usr
export PYTHONPATH=/app/opt/torrentguard
export LD_LIBRARY_PATH=/app/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
export TCL_LIBRARY=/app/usr/lib/tcl8.6
export TK_LIBRARY=/app/usr/lib/tk8.6
exec /app/usr/bin/python3 /app/opt/torrentguard/TorrentGuard.py "$@"
RUN
chmod 755 "$APP/files/bin/torrentguard"
cp "$ROOT/packaging/appimage/TorrentGuard.desktop" \
   "$APP/files/share/applications/org.torrentguard.TorrentGuard.desktop"
sed -i 's/^Exec=.*/Exec=torrentguard/' \
   "$APP/files/share/applications/org.torrentguard.TorrentGuard.desktop"
cp "$ROOT/assets/icon-256.png" \
   "$APP/files/share/icons/hicolor/256x256/apps/org.torrentguard.TorrentGuard.png"
cat > "$APP/metadata" <<'META'
[Application]
name=org.torrentguard.TorrentGuard
runtime=org.gnome.Platform/x86_64/51
sdk=org.gnome.Platform/x86_64/51
command=torrentguard
META
flatpak build-finish "$APP" --command=torrentguard --share=network \
  --filesystem=home --socket=x11 --socket=wayland --device=dri \
  --talk-name=org.freedesktop.Notifications >/dev/null
flatpak build-export "$REPO" "$APP" stable >/dev/null
mkdir -p "$DIST"
OUT="$DIST/TorrentGuard-$VERSION-x86_64.flatpak"
flatpak build-bundle "$REPO" "$OUT" org.torrentguard.TorrentGuard stable >/dev/null
(cd "$DIST" && sha256sum "$(basename "$OUT")")
