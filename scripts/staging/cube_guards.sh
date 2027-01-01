#!/usr/bin/env bash
# The stop file and the witness of withdrawn access on the staging host (core/stop.py, core/restore.py, docs/HARDENING.md).
#
#   sudo scripts/staging/cube_guards.sh prepare    make both files and the host's stop command; safe to run again, changes no
#                                                  file that is there and no container
#   scripts/staging/cube_guards.sh options NAME    what scripts/staging/clone_container.py needs to switch them on for that container
#   sudo scripts/staging/cube_guards.sh check      what both files say now
#
# Then swap minimoi-portal first and minimoi-cos-scheduler after it: the witness folder is writable for the portal alone,
# and that is refused once another container mounts it. Later swaps carry the mounts and settings by themselves.
#
# To stop everything on this host:    sudo /opt/minimoi-staging/cube-tools/stop set installation --by owner
# To lift it:                         sudo /opt/minimoi-staging/cube-tools/stop lift installation --by owner
# Never delete or remake the witness to open a restored database: docs/HARDENING.md, "After a restore".
set -euo pipefail
ROOT="${STAGING_ROOT:-/opt/minimoi-staging}"; PORTAL="${PORTAL:-minimoi-portal}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STOP="$ROOT/cube-stop"; WITNESS="$ROOT/cube-witness"; TOOLS="$ROOT/cube-tools"
PY="${PYTHON:-python3}"

prepare() {
  umask 022
  mkdir -p "$STOP" "$TOOLS/core" "$TOOLS/scripts/operations"; chmod 755 "$STOP" "$TOOLS"
  mkdir -p -m 700 "$WITNESS"; chmod 700 "$WITNESS"
  install -m 644 "$REPO/core/stop.py" "$TOOLS/core/stop.py"; : > "$TOOLS/core/__init__.py"
  install -m 644 "$REPO/scripts/operations/stop.py" "$TOOLS/scripts/operations/stop.py"
  printf '#!/bin/sh\nexec %s -B %s --file %s "$@"\n' "$PY" "$TOOLS/scripts/operations/stop.py" "$STOP/stops.json" > "$TOOLS/stop"; chmod 755 "$TOOLS/stop"
  [ -e "$STOP/stops.json" ] || "$TOOLS/stop" create >/dev/null
  "$TOOLS/stop" show >/dev/null || { echo "the stop file is there but cannot be read: put it right first" >&2; exit 1; }
  if [ ! -e "$WITNESS/access.json" ]; then           # made where the database is reachable, then moved here whole
    local tmp; tmp="/tmp/witness-$$.json"
    docker exec "$PORTAL" python3 -B /app/scripts/operations/access_witness.py --file "$tmp" create
    docker cp -q "$PORTAL:$tmp" "$WITNESS/access.json.new"; docker exec "$PORTAL" rm -f "$tmp" "$tmp.lock"
    chown "$(id -u):$(id -g)" "$WITNESS/access.json.new"; chmod 644 "$WITNESS/access.json.new"; mv -n "$WITNESS/access.json.new" "$WITNESS/access.json"
  fi
  check
}

options() {
  case "$1" in
    minimoi-portal) echo "--mount-ro $STOP:/run/cube-stop --mount-own $WITNESS:/run/cube-witness" ;;
    minimoi-cos-scheduler) echo "--mount-ro $STOP:/run/cube-stop --mount-ro $WITNESS:/run/cube-witness" ;;
    *) echo "only the portal and CoS's scheduler ask these files" >&2; exit 2 ;;
  esac
  echo "--set MINIMOI_STOP_FILE=/run/cube-stop/stops.json --set MINIMOI_GRANT_WITNESS_FILE=/run/cube-witness/access.json"
}

check() {
  "$TOOLS/stop" show | tr -d '\n '; echo
  "$PY" - "$WITNESS/access.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1])); print(f"witness: {d['no']} changes of access, renewed {d['at']}")
PY
}

case "${1:-}" in prepare|check) "$1" ;; options) options "${2:-}" ;; *) sed -n '2,15p' "$0"; exit 2 ;; esac
