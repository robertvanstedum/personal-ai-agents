#!/bin/sh
# Install the morning record's gatherer on AWS staging (INIT-2026-0029 block 7). Run as root.
#
#   install_staging.sh --from DIR    copy the tools from DIR (a checkout or an extracted bundle), install the daily
#                                    systemd timer (05:30 America/Chicago) and gather one record now
#   install_staging.sh --remove      remove the schedule; records, status file and tools stay
#
# From the Mac: scripts/morning/push_to_staging.sh. It restarts and rebuilds nothing. The portal reads the record
# (minimoi_portal/guild_ui/morning_brief.py) from its mc-observations volume. Test hooks: MINIMOI_ETC, SYSTEMCTL,
# MINIMOI_MORNING_TOOLS, MINIMOI_MORNING_NO_RUN=1.
set -eu

etc="${MINIMOI_ETC:-/etc}"
systemctl_bin="${SYSTEMCTL:-systemctl}"
tools="${MINIMOI_MORNING_TOOLS:-/opt/minimoi-staging/morning-tools}"
units="$etc/systemd/system"
name=minimoi-morning-record
FILES="core/__init__.py core/jobs/__init__.py core/jobs/alert.py core/jobs/status.py core/morning/__init__.py
core/morning/record.py utils/__init__.py utils/credential_scrub.py scripts/watch/watch.py config/watch.json scripts/morning/gather.py
scripts/morning/in_flight.py"

case "${1:-}" in
  --remove)
    "$systemctl_bin" disable --now "$name.timer" >/dev/null 2>&1 || true
    rm -f "$units/$name.timer" "$units/$name.service"
    "$systemctl_bin" daemon-reload
    echo "removed $name"
    ;;
  --from)
    src="${2:-}"
    [ -n "$src" ] || { echo "usage: $0 --from DIR | --remove" >&2; exit 2; }
    for f in $FILES; do
      [ -f "$src/$f" ] || { echo "missing $src/$f" >&2; exit 1; }
    done
    for f in $FILES; do
      mkdir -p "$tools/$(dirname "$f")"
      cp "$src/$f" "$tools/$f.tmp" && mv "$tools/$f.tmp" "$tools/$f"
    done
    mkdir -p "$units"
    printf '[Unit]\nDescription=MiniMoi morning record (Dev)\nAfter=docker.service network-online.target\n[Service]\nType=oneshot\nUser=root\nTimeoutStartSec=600\nExecStart=/usr/bin/python3 -I -B %s/scripts/morning/gather.py\n' "$tools" > "$units/$name.service"
    printf '[Unit]\nDescription=MiniMoi morning record, daily 05:30 Chicago\n[Timer]\nOnCalendar=*-*-* 05:30:00 America/Chicago\nPersistent=true\n[Install]\nWantedBy=timers.target\n' > "$units/$name.timer"
    "$systemctl_bin" daemon-reload
    "$systemctl_bin" enable --now "$name.timer"
    [ "${MINIMOI_MORNING_NO_RUN:-}" = 1 ] || "$systemctl_bin" start "$name.service"
    echo "installed $name"
    ;;
  *) echo "usage: $0 --from DIR | --remove" >&2; exit 2 ;;
esac
