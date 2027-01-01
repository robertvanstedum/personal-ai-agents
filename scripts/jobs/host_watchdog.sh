#!/bin/sh
# The scheduled-jobs watchdog on a Linux host (FF-19, #537): production (ec2) or AWS staging (dev).
#
#   host_watchdog.sh ec2|dev watch     judge this host's jobs, write health-<host>.json (hourly)
#   host_watchdog.sh ec2|dev daily     the daily check for MC (scripts/jobs/daily_health.py; ec2 only sends Telegram)
#
# Installed by scripts/jobs/install_host_watchdog.sh, which the deploy runs (ec2: host_script_parity.py install-cron;
# dev: the lead's deploy step). Runs as root from the tools folder the deploy fills, with the host's own python3 and the
# standard library only. Status files and reports carry job ids, fixed codes and times, never content.
#
# Where the status lives:
#   ec2  /opt/minimoi/jobs (vault-apply, the exports, the refresh) and, for MC's GitHub feed, jobs/ inside the portal's
#        mc-observations volume (found from the running portal's mounts, so a renamed volume still resolves).
#   dev  /opt/minimoi-staging/data/jobs, and the same volume inside Dev's portal.
# Reports for MC go to health/ inside that volume (the portal reads /app/runtime/mc-observations/health).
set -eu

host="${1:-}"; mode="${2:-watch}"
case "$host" in
  ec2) tools=/opt/minimoi/jobs-tools; jobs=/opt/minimoi/jobs; logs=/opt/minimoi/logs ;;
  dev) tools=/opt/minimoi-staging/jobs-tools; jobs=/opt/minimoi-staging/data/jobs; logs=/opt/minimoi-staging/logs ;;
  *) echo "usage: $0 ec2|dev watch|daily" >&2; exit 2 ;;
esac

volume_source() {      # $1: a folder in the portal; the host folder mounted there, if any
  docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$1\"}}{{.Source}}{{end}}{{end}}" minimoi-portal 2>/dev/null || true
}

obs="$(volume_source /app/runtime/mc-observations)"
# A folder mounted over the volume's health/ hides the reports written there from the portal. Staging's portal had one from
# 31 December 2026, 07:42 UTC: the Cube read a day-old report and said there was no backup. Such a folder gets a copy.
over="$(volume_source /app/runtime/mc-observations/health)"
report() {
  rc=0; /usr/bin/python3 -I -B "$1" || rc=$?
  if [ -n "$over" ] && [ "$over" != "${MINIMOI_JOBS_HEALTH_DIR:-}" ] && [ -d "$over" ]; then
    for f in "$MINIMOI_JOBS_HEALTH_DIR"/health-*.json; do
      [ -f "$f" ] || continue
      cp -p "$f" "$over/.${f##*/}.new" && mv -f "$over/.${f##*/}.new" "$over/${f##*/}" || rc=1
    done
  fi
  exit "$rc"
}
export MINIMOI_JOBS_HOST="$host" MINIMOI_JOBS_ROOT="$jobs" MINIMOI_JOBS_REGISTRY="$tools/config/scheduled_jobs.json"
# Production's hourly watchdog sends red items and their recoveries within the hour (WS3 C0.2, 28 Nov 2026: the
# meaning seed was red for two nights and nobody was told). MINIMOI_JOBS_ALERT_EC2=off in the cron file turns it back
# off. Dev judges without sending: its token would be production's. The daily check still sends yellow-for-a-day items
# and repeats open problems daily.
if [ "$host" = ec2 ]; then
  export MINIMOI_JOBS_ALERT="${MINIMOI_JOBS_ALERT_EC2:-on}"
else
  export MINIMOI_JOBS_ALERT=off
fi
if [ -n "$obs" ]; then
  export MINIMOI_JOBS_ROOT_MC_OBSERVATIONS="$obs/jobs" MINIMOI_JOBS_HEALTH_DIR="$obs/health"
  # The Apprentice reads these reports as an ordinary user through a read-only mount of this volume (issue 953).
  # Production's volume was closed at the top to all but root, so it read no report at all and its daily note was
  # refused for 46 days (found 29 December 2026). Others may pass through the top and read health/ only; the
  # folders beside it keep their own permissions.
  chmod o+x "$obs" 2>/dev/null || true
  [ -d "$obs/health" ] && chmod o+rx "$obs/health" 2>/dev/null || true
else
  export MINIMOI_JOBS_HEALTH_DIR="$jobs/health"    # portal down: still judged; MC sees a stale report, which is itself reported
fi
# Every host's report goes to the Vault bucket's health/<host>/ prefix; production pulls the others' (FF-19 follow-up).
# Production only reads (its own report is already where MC is); Dev only writes.
export AWS_DEFAULT_REGION=us-east-1
vault="${MINIMOI_JOBS_HEALTH_DEST:-s3://minimoi-backups/vault}"
if [ "$host" = ec2 ]; then
  export MINIMOI_TELEGRAM_SSM_PARAM=/minimoi/production/telegram_bot_token TELEGRAM_CHAT_ID=8379221702
  # The one ops bot (WS3 C0.5): used once Robert stores its token here; until then the current bot sends.
  export MINIMOI_OPS_TELEGRAM_SSM_PARAM=/minimoi/production/ops_telegram_bot_token
  export MINIMOI_JOBS_HEALTH_PULL="$vault"
else
  export MINIMOI_JOBS_HEALTH_PUSH="$vault"
  # Staging's delivery record (scripts/staging/record_delivery.py) goes to production inside the same report (issue 952).
  export MINIMOI_JOBS_DELIVERY=/opt/minimoi-staging/release-status/staging-delivery.json
fi
# The outer dead-man's switch (WS3 C0.4): each run pings the check URL Robert stores at <prefix><job id>
# (jobs-watchdog-<host>, jobs-daily-health[-dev]). Nothing stored: no ping. Deleting the parameter stops it.
if [ "$host" = ec2 ]; then
  export MINIMOI_DEADMAN_SSM_PREFIX=/minimoi/production/deadman_url_
else
  export MINIMOI_DEADMAN_SSM_PREFIX=/minimoi/staging/deadman_url_
fi
mkdir -p "$logs"
case "$mode" in
  watch)
    # production: the Mac's and Dev's latest reports first, so MC's answer covers every host
    [ "$host" = ec2 ] && /usr/bin/python3 -I -B "$tools/scripts/jobs/pull_health.py" || true
    # the two-layer health checks (28 Nov 2026): liveness probes every hour (config/services.json), and on production the
    # weekly functional check, which runs only when due (Mondays from 16:00 UTC). Both write status files the watchdog
    # judges next; neither can stop the watchdog from running.
    if [ "$host" = ec2 ]; then
      /usr/bin/python3 -I -B "$tools/scripts/jobs/service_probes.py" || true
      timeout 1800 /usr/bin/python3 -I -B "$tools/scripts/jobs/functional_weekly.py" || true
    fi
    report "$tools/scripts/jobs/watchdog.py" ;;
  daily)
    # Dev reports for Dev's MC only; Telegram stays production's (its token is production's)
    [ "$host" = ec2 ] || export MINIMOI_JOBS_NOTIFY=off
    [ "$host" = ec2 ] && /usr/bin/python3 -I -B "$tools/scripts/jobs/pull_health.py" || true
    report "$tools/scripts/jobs/daily_health.py" ;;
  *) echo "usage: $0 ec2|dev watch|daily" >&2; exit 2 ;;
esac
