#!/bin/bash
# Install Tier 1 (local) and Tier 2 (S3) backup cron jobs on EC2, and remove the retired Tier 3 (Dropbox) line.
# Idempotent — safe to re-run.
# Run via SSM after deploying backup_local.sh and backup_s3.sh to EC2.

set -euo pipefail

SCRIPTS_DIR="/opt/minimoi/scripts"
LOG_DIR="/opt/minimoi/logs"

mkdir -p "$SCRIPTS_DIR" "$LOG_DIR"
chmod +x "$SCRIPTS_DIR/backup_local.sh" "$SCRIPTS_DIR/backup_s3.sh"

LOCAL_CRON="0 2 * * * $SCRIPTS_DIR/backup_local.sh >> $LOG_DIR/backup.log 2>&1"
S3_CRON="0 3 * * * $SCRIPTS_DIR/backup_s3.sh >> $LOG_DIR/backup_s3.log 2>&1"

CURRENT=$(crontab -l 2>/dev/null || true)
# The weekly Dropbox copy is retired: rclone is not on the host, so every recorded run failed.
CURRENT=$(grep -vF "backup_dropbox.sh" <<< "$CURRENT" || true)

install_if_missing() {
    local line="$1"
    local label="$2"
    if echo "$CURRENT" | grep -qF "$label"; then
        echo "Already installed: $label"
    else
        CURRENT=$(printf '%s\n%s' "$CURRENT" "$line")
        echo "Installed: $line"
    fi
}

install_if_missing "$LOCAL_CRON" "backup_local.sh"
install_if_missing "$S3_CRON" "backup_s3.sh"

echo "$CURRENT" | crontab -

echo ""
echo "Current crontab:"
crontab -l
