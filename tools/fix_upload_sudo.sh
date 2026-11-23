#!/usr/bin/env bash
# Fix the sudoers ordering for the TorrentGuard upload user.
#
# SteamOS ships a broad `(ALL) ALL` rule that comes after /etc/sudoers.d, and
# sudoers uses the LAST matching rule.  Appending our NOPASSWD rule at the very
# end of /etc/sudoers makes it win.
#
#     sudo bash tools/fix_upload_sudo.sh
set -euo pipefail

UPLOAD_USER="${UPLOAD_USER:-tgupload}"
STATUS=/var/lib/torrentguard/setup.status
SUDOERS_FILE=/etc/sudoers.d/zz-torrentguard-upload

if [ "$(id -u)" -ne 0 ]; then
    echo "run me with sudo: sudo bash $0" >&2
    exit 1
fi

log() { printf '== %s\n' "$*"; printf '%s\n' "$*" >> "$STATUS"; }

log "fixing upload-user sudoers ordering"

# keep the drop-in file, renamed so it sorts last among includes
if [ -f /etc/sudoers.d/torrentguard-upload ]; then
    mv -f /etc/sudoers.d/torrentguard-upload "$SUDOERS_FILE"
fi
cat > "$SUDOERS_FILE" <<EOF
# TorrentGuard isolated uploader (see tools/install_upload_user.sh)
deck ALL=($UPLOAD_USER) NOPASSWD: /usr/bin/bwrap, /usr/bin/python3
EOF
chmod 0440 "$SUDOERS_FILE"

# the authoritative rule: last line of /etc/sudoers
if ! grep -q "torrentguard-upload-final" /etc/sudoers; then
    cp -a /etc/sudoers /etc/sudoers.torrentguard-backup
    cat >> /etc/sudoers <<EOF

# torrentguard-upload-final (must stay last: sudoers uses the last match)
deck ALL=($UPLOAD_USER) NOPASSWD: /usr/bin/bwrap, /usr/bin/python3
EOF
fi

if ! visudo -cf /etc/sudoers >/dev/null 2>&1; then
    log "ERROR: /etc/sudoers failed validation; restoring backup"
    cp -a /etc/sudoers.torrentguard-backup /etc/sudoers
    echo "ERROR" >> "$STATUS"
    exit 1
fi
if ! visudo -cf "$SUDOERS_FILE" >/dev/null 2>&1; then
    log "ERROR: drop-in failed validation"
    echo "ERROR" >> "$STATUS"
    exit 1
fi

# let the desktop user read seed progress written by the uploader
if [ -d /var/lib/torrentguard/state ]; then
    chgrp deck /var/lib/torrentguard/state 2>/dev/null || true
    chmod 0750 /var/lib/torrentguard/state 2>/dev/null || true
fi

log "verifying as user deck"
if runuser -u deck -- sudo -n -u "$UPLOAD_USER" /usr/bin/python3 \
        -c 'import os,sys;print("uid=%d" % os.getuid());sys.exit(0)' \
        > /tmp/torrentguard-upload-check.txt 2>&1; then
    log "OK: deck can run python as $UPLOAD_USER without a password"
    echo "OK" >> "$STATUS"
    cat /tmp/torrentguard-upload-check.txt
    echo
    echo "  Upload user ready. You can close this window."
else
    log "ERROR: verification failed"
    cat /tmp/torrentguard-upload-check.txt >> "$STATUS" || true
    echo "ERROR" >> "$STATUS"
    cat /tmp/torrentguard-upload-check.txt >&2 || true
    exit 1
fi
