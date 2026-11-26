#!/usr/bin/env bash
# TorrentGuard installer - no root needed, everything stays in your home.
#
#   ./install.sh            install launchers for this user
#   ./install.sh --uninstall  remove them again
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ID="torrentguard"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
BIN_DIR="$HOME/.local/bin"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"

say() { printf '  %s\n' "$*"; }

uninstall() {
  rm -f "$APPS_DIR/TorrentGuard.desktop" \
        "$HOME/Desktop/TorrentGuard.desktop" \
        "$BIN_DIR/torrentguard" "$BIN_DIR/torrentguard-gui" \
        "$ICON_DIR/torrentguard.png"
  command -v update-desktop-database >/dev/null && \
    update-desktop-database "$APPS_DIR" 2>/dev/null || true
  say "removed launchers (the application folder itself was left alone)"
  say "delete $ROOT yourself if you want it gone"
}

if [[ "${1:-}" == "--uninstall" ]]; then
  uninstall
  exit 0
fi

cd "$ROOT"
say "installing TorrentGuard from $ROOT"

# 1. sanity check -----------------------------------------------------------
if ! command -v python3 >/dev/null; then
  echo "python3 is required" >&2
  exit 1
fi
PY_OK=$(python3 - <<'PY'
import sys
print("yes" if sys.version_info >= (3, 11) else "no")
PY
)
if [[ "$PY_OK" != "yes" ]]; then
  echo "python 3.11 or newer is required" >&2
  exit 1
fi

if [[ ! -f "$ROOT/assets/torrentguard.png" ]]; then
  python3 "$ROOT/tools/make_icon.py" >/dev/null
fi

# 2. make sure the code actually imports and the CLI answers ------------------
if ! PYTHONPATH="$ROOT" python3 -P -m torrentguard doctor >/dev/null 2>&1; then
  echo "the CLI failed its self check; run 'python3 -m torrentguard doctor'" >&2
  exit 1
fi

# 3. desktop entries ---------------------------------------------------------
mkdir -p "$APPS_DIR" "$BIN_DIR" "$ICON_DIR"
sed "s|@ROOT@|$ROOT|g" "$ROOT/TorrentGuard.desktop.in" > "$APPS_DIR/TorrentGuard.desktop"
chmod 644 "$APPS_DIR/TorrentGuard.desktop"
cp -f "$ROOT/assets/torrentguard.png" "$ICON_DIR/torrentguard.png"

# 4. command line wrappers ---------------------------------------------------
ln -sf "$ROOT/bin/torrentguard" "$BIN_DIR/torrentguard"
ln -sf "$ROOT/bin/torrentguard-gui" "$BIN_DIR/torrentguard-gui"

# 5. optional desktop shortcut ----------------------------------------------
if [[ -d "$HOME/Desktop" ]]; then
  sed "s|@ROOT@|$ROOT|g" "$ROOT/TorrentGuard.desktop.in" > "$HOME/Desktop/TorrentGuard.desktop"
  chmod +x "$HOME/Desktop/TorrentGuard.desktop"
  # KDE wants desktop files to be trusted before it will launch them
  command -v gio >/dev/null && gio set "$HOME/Desktop/TorrentGuard.desktop" \
    metadata::trusted true 2>/dev/null || true
fi

command -v update-desktop-database >/dev/null && \
  update-desktop-database "$APPS_DIR" 2>/dev/null || true

say "done"
echo
echo "  start the app :  torrentguard-gui        (or the TorrentGuard menu entry)"
echo "  or double-click: $APPS_DIR/TorrentGuard.desktop"
echo "  command line   :  torrentguard --help"
echo "  check the setup:  torrentguard doctor"
echo
echo "  downloads land in ~/Downloads/TorrentGuard by default."
echo "  Nothing listens on a port and nothing is ever uploaded."
