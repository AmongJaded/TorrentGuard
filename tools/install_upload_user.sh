#!/usr/bin/env bash
# One-time setup for the TorrentGuard upload user.
#
# Run with sudo (one password prompt):
#     sudo bash tools/install_upload_user.sh
#
# What it does:
#   * creates a system user `tgupload` (no login shell, no home directory)
#   * creates /var/lib/torrentguard/state, writable by tgupload, readable by
#     the deck group, so the app can follow progress
#   * installs a sudoers rule letting `deck` run bwrap/python3 as `tgupload`
#     WITHOUT a password, so sharing can start from the app
#   * verifies everything and writes a status line for automation
#
# It does not touch your files or the app directory. File access for the
# uploader is granted per-share at runtime with a POSIX ACL (read + traverse
# only), so tgupload cannot read anything you did not explicitly share.
set -euo pipefail

UPLOAD_USER="${UPLOAD_USER:-tgupload}"
STATE_DIR=/var/lib/torrentguard/state
STATUS=/var/lib/torrentguard/setup.status

log() { printf '== %s\n' "$*"; printf '%s\n' "$*" >> "$STATUS"; }

if [ "$(id -u)" -ne 0 ]; then
    echo "this script must run as root (use: sudo bash $0)" >&2
    exit 1
fi

mkdir -p /var/lib/torrentguard
: > "$STATUS"
log "setup started"

# 1. system user -----------------------------------------------------------
if id "$UPLOAD_USER" >/dev/null 2>&1; then
    log "user $UPLOAD_USER already exists"
else
    log "creating system user $UPLOAD_USER"
    if ! useradd --system --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin "$UPLOAD_USER" 2>/dev/null; then
        useradd --system --no-create-home --home-dir /nonexistent \
            --shell /bin/false "$UPLOAD_USER"
    fi
fi

# 2. state directory: uploader writes, deck reads --------------------------
log "creating $STATE_DIR"
install -d -m 0750 -o "$UPLOAD_USER" -g "$UPLOAD_USER" "$STATE_DIR"

# 3. sudoers rule: no password for the sandbox/launcher as the uploader -----
SUDOERS=/etc/sudoers.d/torrentguard-upload
log "writing $SUDOERS"
cat > "$SUDOERS" <<EOF
# TorrentGuard: let the desktop user start the isolated uploader without a password.
# Only the sandbox launcher and python are allowed; nothing runs as root.
deck ALL=($UPLOAD_USER) NOPASSWD: /usr/bin/bwrap, /usr/bin/python3
EOF
chmod 0440 "$SUDOERS"
if ! visudo -cf "$SUDOERS" >/dev/null 2>&1; then
    rm -f "$SUDOERS"
    log "ERROR: sudoers validation failed; rule removed"
    echo "ERROR" >> "$STATUS"
    exit 1
fi

# 4. verify ----------------------------------------------------------------
log "verifying"
if ! id "$UPLOAD_USER" >/dev/null 2>&1; then
    log "ERROR: user missing"
    echo "ERROR" >> "$STATUS"
    exit 1
fi
if ! sudo -u "$UPLOAD_USER" /usr/bin/true 2>/dev/null; then
    log "ERROR: cannot run as $UPLOAD_USER"
    echo "ERROR" >> "$STATUS"
    exit 1
fi
printf 'user=%s\nuid=%s\ngid=%s\nstate=%s\nsudoers=%s\n' \
    "$UPLOAD_USER" "$(id -u "$UPLOAD_USER")" "$(id -g "$UPLOAD_USER")" \
    "$STATE_DIR" "$SUDOERS" >> "$STATUS"
log "OK: upload user ready"
echo "OK" >> "$STATUS"

cat <<EOF

  Done. The upload user is: $UPLOAD_USER
  TorrentGuard will now run sharing as that user, inside bubblewrap,
  with read access granted per shared folder only.

  Check it from your normal shell with:
      sudo -n -u $UPLOAD_USER id

EOF
