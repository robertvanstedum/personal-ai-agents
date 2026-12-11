#!/bin/sh
# Install the morning record's gatherer on AWS staging (INIT-2026-0029 block 7). Run as root.
#
#   install_staging.sh --from DIR    copy the tools from DIR (a checkout or an extracted bundle), install the daily
#                                    systemd timer (05:30 America/Chicago) and gather one record now
#   install_staging.sh --remove      remove the schedule; records, status file and tools stay
#
# From the Mac: scripts/morning/push_to_staging.sh. It restarts and rebuilds nothing. The portal reads the record
# (minimoi_portal/guild_ui/morning_brief.py) from its mc-observations volume. It also installs a path unit: when the
# portal leaves morning/rerun.request in that volume (the owner asked Master Craftsman for a new record), the same
# gather runs; nothing in the file chooses what runs. Test hooks: MINIMOI_ETC, SYSTEMCTL, MINIMOI_MORNING_TOOLS,
# MINIMOI_MORNING_VOLUME, MINIMOI_MORNING_NO_RUN=1.
set -eu

etc="${MINIMOI_ETC:-/etc}"
systemctl_bin="${SYSTEMCTL:-systemctl}"
tools="${MINIMOI_MORNING_TOOLS:-/opt/minimoi-staging/morning-tools}"
units="$etc/systemd/system"
name=minimoi-morning-record
# the host folder behind the portal's mc-observations volume, or empty when it cannot be seen from here
volume="${MINIMOI_MORNING_VOLUME:-$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/runtime/mc-observations"}}{{.Source}}{{end}}{{end}}' minimoi-portal 2>/dev/null || true)}"
[ -n "$volume" ] && [ -d "$volume" ] || volume=""
FILES="core/__init__.py core/jobs/__init__.py core/jobs/alert.py core/jobs/status.py core/morning/__init__.py
core/morning/record.py utils/__init__.py utils/credential_scrub.py scripts/watch/watch.py config/watch.json scripts/morning/gather.py
scripts/morning/in_flight.py"

case "${1:-}" in
  --remove)
    "$systemctl_bin" disable --now "$name.timer" >/dev/null 2>&1 || true
    "$systemctl_bin" disable --now "$name.path" >/dev/null 2>&1 || true
    rm -f "$units/$name.timer" "$units/$name.service" "$units/$name.path"
    [ -z "$volume" ] || rm -f "$volume/morning/rerun.watched" "$volume/morning/rerun.request"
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
    # the request is taken before the gather starts, so one that arrives during a run starts another after it
    [ -z "$volume" ] || printf 'ExecStartPre=-/bin/rm -f %s/morning/rerun.request\n' "$volume" >> "$units/$name.service"
    printf '[Unit]\nDescription=MiniMoi morning record, daily 05:30 Chicago\n[Timer]\nOnCalendar=*-*-* 05:30:00 America/Chicago\nPersistent=true\n[Install]\nWantedBy=timers.target\n' > "$units/$name.timer"
    "$systemctl_bin" daemon-reload
    "$systemctl_bin" enable --now "$name.timer"
    if [ -n "$volume" ]; then
      mkdir -p "$volume/morning"
      printf '[Unit]\nDescription=MiniMoi morning record, on request\n[Path]\nPathExists=%s/morning/rerun.request\n[Install]\nWantedBy=paths.target\n' "$volume" > "$units/$name.path"
      "$systemctl_bin" daemon-reload
      "$systemctl_bin" enable --now "$name.path"
      : > "$volume/morning/rerun.watched"
      echo "requests for a new record are watched"
    else
      echo "the portal's mc-observations volume was not found: requests for a new record are not watched"
    fi
    [ "${MINIMOI_MORNING_NO_RUN:-}" = 1 ] || "$systemctl_bin" start "$name.service"
    echo "installed $name"
    ;;
  *) echo "usage: $0 --from DIR | --remove" >&2; exit 2 ;;
esac
