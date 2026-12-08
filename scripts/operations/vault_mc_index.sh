#!/bin/bash
# MC's Vault index on the production host (#594): the job, its schedule and its folders, all from the release.
# Usage (root): run | install | setup | status | remove
#   run      one index run, in the running portal's image. What MC may see comes from that release
#            (config/vault/career_filter.default.json) plus this host's private file, which can only add limits.
#   install  the schedule, rewritten by every deploy (host_script_parity.py install-cron). The first time, it takes over the
#            line that was added to root's crontab by hand, and only when both give exactly the same rules.
#   setup    a new host: the folders and an empty private file, then install. Never touches a private file that exists.
#   status   what is scheduled, and whether the published index was built with this release's rules. Changes nothing.
# Exit: 0 done; 3 this host has no MC index (install); 4 refused, nothing changed; 1 failed.
# Runbook: docs/runbooks/mc_vault_search.md. Test hooks: MINIMOI_ROOT, MINIMOI_ETC, VAULT_MC_TEST_PATH.
set -euo pipefail
umask 077
export PATH="${VAULT_MC_TEST_PATH:+$VAULT_MC_TEST_PATH:}/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ROOT="${MINIMOI_ROOT:-/opt/minimoi}"
VMC="$ROOT/vault-mc"; PRIVATE="$VMC/career_filter.private.json"; OLD_RULES="$VMC/rules.mc.json"
CRON="${MINIMOI_ETC:-/etc}/cron.d/minimoi-vault-mc-index"
JOB='core.memory_index.mc_index build'          # what a hand-made line runs; this file's own line never contains it

say() { echo "vault-mc-index: $*"; }
image() { docker inspect minimoi-portal --format '{{.Image}}'; }
sandbox() { docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges:true --tmpfs /tmp:size=16m "$@"; }

run() {
  local img; img="$(image)"
  sandbox --network minimoi-vault-embed -v "$ROOT/vault:/vault:ro" -v "$VMC:/vault-mc" "$img" \
    python -m core.memory_index.mc_index build --embedder-url http://vault-embedder:11434 \
    --shelf /vault/current/shelf --release-from /vault/current --out /vault-mc/index/memory-mc.sqlite \
    --private /vault-mc/career_filter.private.json --require-private
}

digest() {  # the digest of the release's rules (no argument) or of a rules file in vault-mc, each with the private file
  local img; img="$(image)"
  sandbox --network none -v "$VMC:/vault-mc:ro" "$img" python -c '
import sys
from core.memory_index import career_filter as c
print(c.load(sys.argv[1] or None, "/vault-mc/career_filter.private.json", require_private=True).digest)' "${1:+/vault-mc/$1}"
}

crontab_now() {  # root's crontab; an empty one is fine, an unreadable one is not (it would be rewritten as empty)
  local out
  if out="$(crontab -l 2>&1)"; then printf '%s\n' "$out"
  elif [[ "$out" != *"no crontab for"* ]]; then return 1; fi
}
by_hand() { grep -vE '^[[:space:]]*#' | grep -F "$JOB" || true; }

write_cron() {
  mkdir -p "${CRON%/*}"
  printf '%s\n' "# minimoi-vault-mc-index (#594): from scripts/operations/vault_mc_index.sh; edit the repo, not this file" \
    "7,22,37,52 * * * * root /opt/minimoi/scripts/vault_mc_index.sh run >> /opt/minimoi/logs/vault_mc_index.log 2>&1" > "${CRON%/*}/.vmi.tmp"
  chmod 0644 "${CRON%/*}/.vmi.tmp"; mv -f "${CRON%/*}/.vmi.tmp" "$CRON"
}

install_job() {
  [[ -d "$VMC/index" ]] || { say "not set up on this host (setup makes the folders)"; exit 3; }
  [[ -f "$PRIVATE" ]] || { say "refused: $PRIVATE is missing; restore it, it may hold limits"; exit 4; }
  local tab old; tab="$(crontab_now)" || { say "failed: root's crontab cannot be read"; exit 1; }
  old="$(by_hand <<< "$tab")"
  if [[ -n "$old" ]]; then
    local theirs ours keep=""
    [[ "$old" != *"--rules /vault-mc/rules.mc.json"* ]] || keep=rules.mc.json
    ours="$(digest)" && theirs="$(digest "$keep")" || { say "failed: the rules cannot be compared; the old schedule stays"; exit 1; }
    if [[ -z "$ours" || "$ours" != "$theirs" ]]; then
      say "refused: this host's rules (${theirs:0:12}) are not the release's (${ours:0:12}); the old schedule stays"; exit 4
    fi
    local backup; backup="$VMC/root-crontab.before-$(date -u +%Y%m%dT%H%M%SZ)"
    printf '%s\n' "$tab" > "$backup"
    write_cron
    if ! { grep -vxF -- "$old" <<< "$tab" || true; } | crontab - || [[ -n "$(crontab_now | by_hand)" ]]; then
      rm -f "$CRON"; crontab "$backup" || true
      say "failed: root's crontab was not changed; the old schedule stays"; exit 1
    fi
    # no longer read: renamed, so nobody edits it expecting an effect
    [[ ! -f "$OLD_RULES" ]] || mv -f "$OLD_RULES" "$OLD_RULES.retired"
    say "took over from root's crontab (copy: $backup)"
  fi
  write_cron
  say "installed $CRON"
}

setup() {
  if [[ -d "$VMC" && ! -f "$PRIVATE" ]]; then say "refused: $VMC exists without its private file; restore it"; exit 4; fi
  install -d -m 0700 "$VMC" "$VMC/index" "$VMC/memory-ask"
  if [[ ! -f "$PRIVATE" ]]; then
    printf '%s\n' '{"schema": "minimoi.career-filter.v1", "terms": [], "exclude_providers": [], "exclude_records": []}' > "$PRIVATE"
    chmod 0600 "$PRIVATE"
  fi
  install_job
  say "next: MC's grant and the service (runbook, Production activation)"
}

status() {
  local tab old want have rc=0
  if [[ -f "$CRON" ]]; then say "schedule: $CRON"; else say "schedule: not installed"; rc=1; fi
  tab="$(crontab_now)" || { say "root's crontab: unreadable"; exit 1; }
  old="$(by_hand <<< "$tab")"
  [[ -z "$old" ]] || { say "root's crontab: still has a line made by hand"; rc=1; }
  [[ ! -f "$OLD_RULES" || -n "$old" ]] || say "note: $OLD_RULES is not read; the rules come from the release"
  want="$(digest)" || { say "rules: cannot be read"; exit 1; }
  have="$(sandbox --network none -v "$VMC:/vault-mc:ro" "$(image)" python -c '
import sqlite3
c = sqlite3.connect("file:/vault-mc/index/memory-mc.sqlite?mode=ro&immutable=1", uri=True)
print(dict(c.execute("select key, value from meta")).get("career_filter_digest", "none"))')" || have=unreadable
  say "rules: release ${want:0:12}, published index ${have:0:12}"
  if [[ "$want" == "$have" ]]; then say "current: yes"; else say "current: no (a rebuild starts within 15 minutes)"; rc=1; fi
  exit "$rc"
}

case "${1:-}" in
  run) run ;;
  install) install_job ;;
  setup) setup ;;
  status) status ;;
  remove) rm -f "$CRON"; say "removed $CRON; the index and the rules stay" ;;
  *) echo "usage: $0 run | install | setup | status | remove" >&2; exit 2 ;;
esac
