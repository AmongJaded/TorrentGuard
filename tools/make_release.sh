#!/usr/bin/env bash
# Build distributable TorrentGuard artifacts. No root; output goes to dist/.
#
#   tools/make_release.sh
#
# Produces:
#   dist/TorrentGuard-<version>-steamos.run          self-extracting installer
#   dist/TorrentGuard-<version>-steamos.tar.gz       same tree, manual install
#   dist/TorrentGuard-<version>-windows-source.zip   source installer + build kit
#
# For the tested portable .exe, use tools/make_windows_exe.sh on Linux with
# Wine or packaging/windows/build.ps1 on a Windows host. This script still
# produces the source/build kit.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VERSION="${TORRENTGUARD_VERSION:-$(python3 -c 'from torrentguard import __version__; print(__version__)')}"
DIST="$ROOT/dist"
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/tg-release-XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

APP="$STAGE/TorrentGuard"
mkdir -p "$APP" "$DIST"

copy_app() {
    local dest="$1"
    mkdir -p "$dest"
    for item in TorrentGuard.py TorrentGuardCLI.py torrentguard bin assets tools install.sh \
                TorrentGuard.desktop.in README.md LICENSE docs/VERIFIED.md; do
        cp -a "$ROOT/$item" "$dest/"
    done
    if [[ -d "$ROOT/vendor/clamav" ]]; then
        mkdir -p "$dest/vendor"
        cp -a "$ROOT/vendor/clamav" "$dest/vendor/"
    fi
    find "$dest" -name __pycache__ -type d -prune -exec rm -rf {} +
    find "$dest" -name '*.pyc' -delete
    printf '%s\n' "$VERSION" > "$dest/VERSION"
}

copy_app "$APP"

# ---- SteamOS tarball -------------------------------------------------------
TARBALL="$DIST/TorrentGuard-$VERSION-steamos.tar.gz"
tar -C "$STAGE" -czf "$TARBALL" TorrentGuard

# ---- SteamOS single-file self-extractor -----------------------------------
RUN="$DIST/TorrentGuard-$VERSION-steamos.run"
cat > "$RUN" <<'RUN_HEADER'
#!/usr/bin/env bash
# TorrentGuard SteamOS/Linux installer (no root, everything stays in $HOME).
#   ./TorrentGuard-<version>-steamos.run
#   ./TorrentGuard-<version>-steamos.run --uninstall
set -euo pipefail
SELF="$(readlink -f "${BASH_SOURCE[0]}")"
TARGET="${TORRENTGUARD_INSTALL_DIR:-$HOME/.local/opt/TorrentGuard}"

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    echo "Installs TorrentGuard into $TARGET and creates menu/desktop launchers."
    echo "  --uninstall   remove launchers (the application folder is left)"
    exit 0
fi

if [[ "${1:-}" == "--uninstall" ]]; then
    if [[ -x "$TARGET/install.sh" ]]; then
        exec "$TARGET/install.sh" --uninstall
    fi
    echo "No installed TorrentGuard found at $TARGET" >&2
    exit 1
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/tg-install-XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
PAYLOAD_LINE="$(awk '/^__TORRENTGUARD_PAYLOAD_BELOW__$/{print NR+1; exit}' "$SELF")"
if [[ -z "$PAYLOAD_LINE" ]]; then
    echo "Installer payload is missing." >&2
    exit 1
fi
tail -n +"$PAYLOAD_LINE" "$SELF" | tar -xz -C "$TMP"
mkdir -p "$(dirname "$TARGET")"
rm -rf "$TARGET"
mv "$TMP/TorrentGuard" "$TARGET"
"$TARGET/install.sh"
echo
echo "TorrentGuard $("$TARGET/bin/torrentguard" --version) installed at $TARGET"
exit 0
__TORRENTGUARD_PAYLOAD_BELOW__
RUN_HEADER
cat "$TARBALL" >> "$RUN"
chmod 755 "$RUN"

# ---- Windows source installer + build kit ---------------------------------
WIN="$STAGE/TorrentGuard-$VERSION-windows"
mkdir -p "$WIN/app" "$WIN/packaging/windows"
WAPP="$WIN/app"
for item in TorrentGuard.py TorrentGuardCLI.py torrentguard assets; do
    cp -a "$ROOT/$item" "$WAPP/"
done
find "$WAPP" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$WAPP" -name '*.pyc' -delete
for f in build.ps1 fetch-clamav.ps1 install.ps1 README-WINDOWS.md run-torrentguard.cmd TorrentGuard.iss WinPython64-3.14.10.0dot.exe; do
    [[ -e "$ROOT/packaging/windows/$f" ]] && cp -a "$ROOT/packaging/windows/$f" "$WIN/packaging/windows/"
done
cp -a "$ROOT/packaging/windows/install.ps1" "$WIN/"
cp -a "$ROOT/packaging/windows/run-torrentguard.cmd" "$WIN/"
cp -a "$ROOT/packaging/windows/README-WINDOWS.md" "$WIN/"
printf '%s\n' "$VERSION" > "$WIN/VERSION"
WINZIP="$DIST/TorrentGuard-$VERSION-windows-source.zip"
( cd "$STAGE" && zip -qr "$WINZIP" "TorrentGuard-$VERSION-windows" )

# ---- summary ---------------------------------------------------------------
echo "Built:"
ls -lh "$RUN" "$TARBALL" "$WINZIP" | awk '{print "  " $9 "  (" $5 ")"}'
echo "Checksums:"
( cd "$DIST" && sha256sum "TorrentGuard-$VERSION-steamos.run" \
  "TorrentGuard-$VERSION-steamos.tar.gz" \
  "TorrentGuard-$VERSION-windows-source.zip" )
