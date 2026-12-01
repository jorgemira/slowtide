#!/bin/sh
# Encrypts the newest local backup with age and uploads it with rclone. Only the PUBLIC key lives on this machine,
# so whoever holds the SD card or the cloud account cannot read old backups.
set -eu
umask 007
: "${SLOWTIDE_DATA_DIR:?}" "${SLOWTIDE_AGE_RECIPIENT:?}"
remote="${SLOWTIDE_REMOTE:-slowtide:slowtide-backups}"

latest=$(find "$SLOWTIDE_DATA_DIR/backups" -name 'slowtide-*.sqlite3.gz' | sort | tail -n 1)
[ -n "$latest" ] || { echo "no local backup to upload" >&2; exit 1; }
if [ -n "$(find "$latest" -mmin +1560)" ]; then
    echo "the newest local backup is older than 26 hours" >&2
    exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
name="$(basename "$latest").age"
age -r "$SLOWTIDE_AGE_RECIPIENT" -o "$work/$name" "$latest"
rclone copy "$work" "$remote" --retries 5 --low-level-retries 10
# Compares checksums, so a truncated upload is an error rather than a surprise.
rclone check "$work" "$remote" --one-way
date +%s > "$SLOWTIDE_DATA_DIR/offsite-last-ok.tmp"
chmod 640 "$SLOWTIDE_DATA_DIR/offsite-last-ok.tmp"
mv "$SLOWTIDE_DATA_DIR/offsite-last-ok.tmp" "$SLOWTIDE_DATA_DIR/offsite-last-ok"

# Prune only after a verified upload, and always keep the newest 60.
rclone lsf "$remote" --files-only --include 'slowtide-*.sqlite3.gz.age' | sort -r | tail -n +61 |
    while IFS= read -r old; do rclone deletefile "$remote/$old"; done
