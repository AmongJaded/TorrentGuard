#!/usr/bin/env bash
# Install a self-contained ClamAV next to TorrentGuard - no root required.
#
# TorrentGuard uses this automatically when vendor/clamav exists, so you get
# real signature scanning in addition to the built-in type firewall.
#
#   ./tools/install_clamav.sh            install engine + signatures
#   ./tools/install_clamav.sh --refresh  update signatures only
#   ./tools/install_clamav.sh --remove   delete the vendored copy
#
# How it works: the official ClamAV package for this architecture is
# downloaded from the distribution's package mirror, unpacked into
# vendor/clamav, and the signature databases are fetched straight from
# database.clamav.net.  Nothing is installed system-wide and nothing needs
# root.  ~330 MB of disk (mostly the signature database).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENDOR="$ROOT/vendor/clamav"
DB="$VENDOR/db"
ARCH="$(uname -m)"

say() { printf '  %s\n' "$*"; }
die() { printf '  error: %s\n' "$*" >&2; exit 1; }

fetch_db() {
  mkdir -p "$DB"
  local failed=0
  for f in main daily bytecode; do
    say "signatures: $f.cvd"
    if ! curl -fsSL -A "ClamAV/1.5.4" --retry 2 -o "$DB/$f.cvd.part" \
         "https://database.clamav.net/$f.cvd"; then
      say "  could not download $f.cvd"
      failed=1
      rm -f "$DB/$f.cvd.part"
      continue
    fi
    mv "$DB/$f.cvd.part" "$DB/$f.cvd"
  done
  [[ $failed -eq 0 ]] || die "signature download incomplete"
  say "signatures in $DB"
}

if [[ "${1:-}" == "--remove" ]]; then
  rm -rf "$VENDOR"
  say "removed $VENDOR"
  exit 0
fi

if [[ "${1:-}" == "--refresh" ]]; then
  [[ -x "$VENDOR/usr/bin/clamscan" ]] || die "ClamAV is not installed yet"
  fetch_db
  LD_LIBRARY_PATH="$VENDOR/usr/lib" "$VENDOR/usr/bin/clamscan" \
    --database "$DB" --version
  exit 0
fi

command -v curl >/dev/null || die "curl is required"
command -v tar >/dev/null || die "tar is required"

case "$ARCH" in
  x86_64)  pkgarch="x86_64" ;;
  aarch64|arm64) pkgarch="aarch64" ;;
  *) die "unsupported architecture: $ARCH" ;;
esac

mkdir -p "$VENDOR" "$ROOT/vendor/pkgs"
PKDIR="$ROOT/vendor/pkgs"

fetch_pkg() {
  # $1 = repo, $2 = package name
  local repo="$1" name="$2" file url
  url="https://archlinux.org/packages/$repo/$pkgarch/$name/json/"
  file="$(curl -fsSL "$url" | python3 -c \
    "import json,sys; print(json.load(sys.stdin).get('filename',''))" 2>/dev/null || true)"
  if [[ -z "$file" ]]; then
    return 1
  fi
  say "package: $file"
  curl -fsSL --retry 2 -o "$PKDIR/$file" \
    "https://archlinux.org/packages/$repo/$pkgarch/$name/download/" \
    || return 1
  tar --zstd -xf "$PKDIR/$file" -C "$VENDOR"
  return 0
}

say "installing ClamAV into $VENDOR"
if ! fetch_pkg extra clamav; then
  die "could not download the ClamAV package (no network or mirror moved).
       You can also point TorrentGuard at any clamscan with:
         export TORRENTGUARD_CLAMDB=/path/to/db
       or pass --clamav /path/to/clamscan"
fi
# optional compression library (ClamAV works without it for most files)
fetch_pkg extra libmspack >/dev/null 2>&1 || true

if [[ ! -x "$VENDOR/usr/bin/clamscan" ]]; then
  die "unpacking did not produce usr/bin/clamscan"
fi

# check that the binary can actually run on this system
if ! LD_LIBRARY_PATH="$VENDOR/usr/lib" "$VENDOR/usr/bin/clamscan" --version 2>/dev/null; then
  missing=$(LD_LIBRARY_PATH="$VENDOR/usr/lib" ldd "$VENDOR/usr/bin/clamscan" 2>/dev/null \
            | awk '/not found/ {print $1}' | tr '\n' ' ')
  die "clamscan cannot start (missing libraries: ${missing:-unknown})"
fi

fetch_db

say "testing the engine"
TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT
# EICAR test file: harmless, every AV must flag it
printf 'X5O!P%%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*' \
  > "$TMPD/eicar.txt"
if LD_LIBRARY_PATH="$VENDOR/usr/lib" "$VENDOR/usr/bin/clamscan" \
     --database "$DB" --no-summary "$TMPD/eicar.txt" | grep -q FOUND; then
  say "engine works: the EICAR test file was detected"
else
  say "warning: clamscan ran but did not flag the EICAR test file"
fi

echo
say "done. TorrentGuard will detect this engine automatically:"
say "  python3 -m torrentguard doctor   # should now show 'ClamAV engine OK'"
say "update signatures later with: $0 --refresh"
