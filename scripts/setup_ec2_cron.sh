#!/bin/bash
# Install minimoi cron jobs on EC2. Run after initial deploy or a schedule change.
# Requires both run scripts under /opt/minimoi/scripts. This header is the runbook; the release runs it as ec2-user.
#
# Guarantees: one active line per managed job (older lines of the same job, daily or other, are replaced);
# every other line kept byte for byte; one write, or none when nothing changes, so it is safe to re-run.
# Refuses: if the current table cannot be read, it stops with exit 1 and writes nothing. Only crontab's own
# "no crontab for <user>" answer counts as an empty table. To recover, find out why `crontab -l` fails for that
# user, then run this again.
# Not assumed: an active line that names a managed script but does not run it (or runs it in a way this script
# does not recognise) is kept and reported as a NOTICE for a person to check.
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

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# An unreadable table looks like an empty one unless the reason is checked, and writing then deletes other jobs.
if LC_ALL=C crontab -l > "$WORK/current" 2> "$WORK/error"; then
  :
elif [ ! -s "$WORK/current" ] && [ "$(grep -c . "$WORK/error")" = 1 ] \
    && grep -qE '^(crontab: )?no crontab for [^ ]+$' "$WORK/error"; then
  echo "No crontab yet for this user — starting a new one."
else
  echo "ERROR: could not read the current crontab; nothing was changed." >&2
  cat "$WORK/error" >&2
  exit 1
fi

# The new line takes the place of the job's first old one: a setting such as CRON_TZ applies to the lines below it.
LC_ALL=C awk -v curator="$CURATOR_CRON" -v intelligence="$INTELLIGENCE_CRON" '
  function base(word) { gsub(/["\047]/, "", word); sub(/^.*\//, "", word); return word }
  # The managed script this line runs, directly or through a launcher such as flock or bash; "" when it runs none.
  function job(line,   count, words, i, name, launcher) {
    if (line ~ /^[ \t]*(#|$)/ || line ~ /^[ \t]*[A-Za-z_][A-Za-z_0-9]*[ \t]*=/) return ""
    if (!sub(/^[ \t]*@[a-z]+[ \t]+/, "", line)) {
      sub(/^[ \t]+/, "", line)
      for (i = 1; i <= 5; i++) sub(/^[^ \t]+[ \t]+/, "", line)
    }
    sub(/^cd[ \t]+[^ \t]+[ \t]*&&[ \t]*/, "", line)
    count = split(line, words, /[ \t]+/)
    for (i = 1; i <= count; i++) {
      name = base(words[i])
      if (name in wanted) return name
      if (name ~ /^(env|nice|ionice|flock|timeout|nohup|bash|sh)$/) launcher = name
      else if (launcher == "flock" && words[i] ~ /^\//) launcher = "flock-locked"
      else if (words[i] !~ /^(-.*|[0-9]+[smhd]?|[A-Za-z_][A-Za-z_0-9]*=.*)$/) return ""
    }
    return ""
  }
  BEGIN {
    order[1] = "run_curator_cron_ec2.sh"; wanted[order[1]] = curator
    order[2] = "run_intelligence_cron_ec2.sh"; wanted[order[2]] = intelligence
  }
  {
    name = job($0)
    if (name == "") {
      print
      if ($0 !~ /^[ \t]*#/ && (index($0, order[1]) || index($0, order[2])))
        print "NOTICE: kept, check by hand: " $0 > "/dev/stderr"
    } else if (!(name in placed)) { print wanted[name]; placed[name] = 1 }
  }
  END { for (i = 1; i <= 2; i++) if (!(order[i] in placed)) print wanted[order[i]] }
' "$WORK/current" > "$WORK/new"

if cmp -s "$WORK/current" "$WORK/new"; then
  echo "Managed cron jobs already installed — no change."
else
  crontab - < "$WORK/new"
  echo "Installed the managed cron jobs."
fi

echo ""
echo "Current crontab:"
crontab -l
