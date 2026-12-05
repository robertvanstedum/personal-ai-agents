#!/bin/bash
# Production host steps around the 4 Dec 2026 release (#756, #778, #788, #776, #787, the send-card and table fixes).
# The owner runs it as root ON THE PRODUCTION EC2 HOST, through his own production session. Plan:
# _working/prod-release-plan-2026-12-04.md. Nothing here deploys, pulls an image or recreates a container.
#
#   check                 read-only: what the release meets on this host (switches, scripts, database objects,
#                         Chief of Staff's waiting items, the push files). Prints names, counts and switch values only.
#   keep-cos-pending      BEFORE the release merges: copy Chief of Staff's items saved for the owner's approval out of the
#                         running cos-scheduler (/app/data/pending-actions, which no volume held) into
#                         $ROOT/cos_pending_actions, the folder the release mounts there. Never overwrites a file that
#                         differs; refuses once the folder is already mounted (nothing left to keep).
#   owner-waiting on|off  set MINIMOI_OWNER_WAITING in $ROOT/.env (a timestamped backup first). It takes effect when the
#                         portal and cos-scheduler are next recreated, which the release does.
set -euo pipefail
ROOT=${MINIMOI_ROOT:-/opt/minimoi}
DOCKER=${MINIMOI_DOCKER:-docker}      # tests put a fake here
ENV_FILE=$ROOT/.env
COS=minimoi-cos-scheduler
PG=postgres-ai-agents
KEEP=$ROOT/cos_pending_actions
INSIDE=/app/data/pending-actions

TMP=""
trap 'if [[ -n "$TMP" ]]; then rm -rf "$TMP"; fi' EXIT

log() { echo "prep: $*"; }
die() { echo "prep: refused: $*" >&2; exit 2; }

env_value() { [[ -f "$ENV_FILE" ]] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 || true; }
mounted() { "$DOCKER" inspect -f '{{range .Mounts}}{{.Destination}} {{end}}' "$COS" 2>/dev/null | tr ' ' '\n' | grep -qx "$INSIDE"; }
inside_count() { "$DOCKER" exec "$COS" sh -c "find $INSIDE -type f 2>/dev/null | wc -l" 2>/dev/null | tr -d ' ' || echo unknown; }
host_count() { [[ -d "$KEEP" ]] && find "$KEEP" -type f | wc -l | tr -d ' ' || echo "no folder"; }
sql() { "$DOCKER" exec "$PG" psql -U postgres -d personal_agents -Atc "$1" 2>/dev/null || echo unknown; }

check() {
  local key
  for key in MINIMOI_SUPERVISION MINIMOI_OWNER_WAITING MINIMOI_PUSH; do
    echo "env $key: $(env_value "$key" | grep . || echo unset)"           # switches only, never a secret
  done
  echo "env MINIMOI_PUSH_VAPID_PUBLIC: $([[ -n "$(env_value MINIMOI_PUSH_VAPID_PUBLIC)" ]] && echo set || echo unset)"
  echo "migrate script: $("$ROOT/scripts/mc_prod_db_migrate.sh" version 2>/dev/null | head -n 1 || echo missing)"
  echo "  (the release needs 'connection-alerts-1': it arrives with the next mc-agent-v* tag)"
  echo "deploy_mc_container_ec2.sh push: $(grep -q 'push on|off|status' "$ROOT/scripts/deploy_mc_container_ec2.sh" 2>/dev/null \
    && echo present || echo 'absent (arrives with the next mc-agent-v* tag)')"
  echo "supervision 003 (outbox): $(sql "select to_regclass('guild.supervision_outbox') is not null")"
  echo "supervision 004 (connection alerts): $(sql "select to_regclass('guild.supervision_connection_alerts') is not null and to_regclass('guild.supervision_connections') is not null")"
  echo "supervisor container: $("$DOCKER" ps --format '{{.Names}}' 2>/dev/null | grep -qx minimoi-supervisor && echo running || echo 'not running')"
  echo "Chief of Staff's waiting items: $(mounted && echo 'on a volume' || echo 'in the container only (no volume)'),"\
       "$(inside_count) file(s) in the container, $(host_count) in $KEEP"
  echo "push key file: $([[ -f "$ROOT/push/vapid-private.pem" ]] && echo present || echo absent)," \
       "raise token: $([[ -s "$ROOT/push-raise/token" ]] && echo present || echo absent)"
}

keep_cos_pending() {
  "$DOCKER" inspect "$COS" >/dev/null 2>&1 || die "$COS is not there"
  mounted && die "$COS already mounts $INSIDE: her items are on the volume, nothing to keep"
  install -d -m 0700 "$KEEP"
  [[ "$(id -u)" != 0 ]] || chown root:root "$KEEP"
  TMP=$(mktemp -d "$ROOT/.cos-pending-keep.XXXXXX")
  local tmp=$TMP
  if ! "$DOCKER" cp "$COS:$INSIDE" "$tmp/" >/dev/null 2>&1; then
    log "no $INSIDE in $COS: she has saved nothing; nothing to keep"
    return 0
  fi
  local src=$tmp/pending-actions rel clash=0
  while IFS= read -r -d '' rel; do
    rel=${rel#"$src"/}
    if [[ -e "$KEEP/$rel" ]] && ! cmp -s "$src/$rel" "$KEEP/$rel"; then
      echo "prep: differs, not overwritten: $rel" >&2; clash=1
    fi
  done < <(find "$src" -type f -print0)
  [[ $clash == 0 ]] || die "files in $KEEP differ from the container's; nothing copied"
  cp -Rp "$src/." "$KEEP/"
  chmod -R go-rwx "$KEEP"
  log "kept $(find "$src" -type f | wc -l | tr -d ' ') file(s) from $COS; $KEEP now holds $(host_count)"
  log "an item she saves from now until the release recreates her is not in this copy: run this again just before merging"
}

owner_waiting() {
  local to="${1:-}" value
  case "$to" in on) value=1;; off) value=0;; *) die "owner-waiting on|off";; esac
  [[ -f "$ENV_FILE" ]] || die "no $ENV_FILE"
  local backup; backup="$ENV_FILE.bak-owner-waiting-$(date -u +%Y%m%dT%H%M%SZ)"
  cp -p "$ENV_FILE" "$backup"
  local tmp; tmp=$(mktemp "$ENV_FILE.owner-waiting.XXXXXX")
  { grep -v '^MINIMOI_OWNER_WAITING=' "$ENV_FILE" || true; printf 'MINIMOI_OWNER_WAITING=%s\n' "$value"; } > "$tmp"
  chmod "$(stat -c '%a' "$backup" 2>/dev/null || stat -f '%Lp' "$backup")" "$tmp"
  [[ "$(id -u)" != 0 ]] || chown --reference="$backup" "$tmp"
  mv "$tmp" "$ENV_FILE"
  log "MINIMOI_OWNER_WAITING=$value in $ENV_FILE (backup $backup); the portal and cos-scheduler take it when next recreated"
}

case "${1:-}" in
  check) check;;
  keep-cos-pending) keep_cos_pending;;
  owner-waiting) owner_waiting "${2:-}";;
  *) echo "usage: $0 check | keep-cos-pending | owner-waiting on|off" >&2; exit 2;;
esac
