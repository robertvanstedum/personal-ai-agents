#!/bin/bash
# Install minimoi cron jobs on EC2. Run after initial deploy or a schedule change.
# Idempotent — safe to re-run. Requires both run scripts under /opt/minimoi/scripts.
#
# Usage (from Mac):
#   scp scripts/run_curator_cron_ec2.sh scripts/run_intelligence_cron_ec2.sh \
#       scripts/setup_ec2_cron.sh ec2-user@<EC2_IP>:/opt/minimoi/scripts/
#   ssh ec2-user@<EC2_IP> "bash /opt/minimoi/scripts/setup_ec2_cron.sh"

set -euo pipefail

SCRIPTS_DIR="/opt/minimoi/scripts"
LOG_DIR="/opt/minimoi/logs"

# Ensure directories exist
mkdir -p "$SCRIPTS_DIR" "$LOG_DIR"

# Ensure cron scripts are executable
chmod +x \
  "$SCRIPTS_DIR/run_curator_cron_ec2.sh" \
  "$SCRIPTS_DIR/run_intelligence_cron_ec2.sh"

# Weekly, on Sundays (#600: the owner reads the briefing weekly, so six of seven paid scoring runs are saved).
# To restore the daily run, change the last field of both lines from 0 to * and run this script again.
# Curator starts on the hour. AI Observations checks fifteen minutes later and
# waits for the next hour if that day's briefing is still running.
CURATOR_CRON="0 * * * 0 $SCRIPTS_DIR/run_curator_cron_ec2.sh >> $LOG_DIR/curator_cron.log 2>&1"
INTELLIGENCE_CRON="15 * * * 0 $SCRIPTS_DIR/run_intelligence_cron_ec2.sh >> $LOG_DIR/intelligence_cron.log 2>&1"

install_if_missing() {
  local match="$1"
  local line="$2"
  local current
  # Read the table once: a pipe into grep -q can end early and, under pipefail, read as "not found".
  current="$(crontab -l 2>/dev/null || true)"
  if grep -qxF "$line" <<<"$current"; then
    echo "$match already installed — no change."
  elif grep -qF "$match" <<<"$current"; then
    # Same job, another schedule: replace that line only, so a schedule change here reaches a host that has the old one.
    { grep -vF "$match" <<<"$current" || true; echo "$line"; } | crontab -
    echo "Replaced: $line"
  elif [ -n "$current" ]; then
    { echo "$current"; echo "$line"; } | crontab -
    echo "Installed: $line"
  else
    echo "$line" | crontab -
    echo "Installed: $line"
  fi
}

install_if_missing "run_curator_cron_ec2.sh" "$CURATOR_CRON"
install_if_missing "run_intelligence_cron_ec2.sh" "$INTELLIGENCE_CRON"

echo ""
echo "Current crontab:"
crontab -l
