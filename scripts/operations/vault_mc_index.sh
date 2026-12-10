#!/bin/bash
# MC's Vault index on the production host (#594): the job, its schedule and its folders, all from the release.
# Usage (root): run | install | setup | status | remove
#   run      one index run, in the running portal's image. What MC may see comes from that release
#            (config/vault/career_filter.default.json) plus this host's private file, which can only add limits.
#   install  the schedule, rewritten by every deploy (host_script_parity.py install-cron). The first time, it takes over the
#            line that was added to root's crontab by hand, and only when that line's rules are exactly those of the running
#            release and of the one being deployed (the deploy puts its rules file beside this script).
#   setup    a new host: the folders and an empty private file, then install. Never touches a private file that exists.
#   status   what is scheduled, and whether the published index was built with this release's rules. Changes nothing.
# Exit: 0 done; 3 this host has no MC index (install); 4 refused, nothing changed; 1 failed.
# Runbook: docs/runbooks/mc_vault_search.md. Test hooks: MINIMOI_ROOT, MINIMOI_ETC, VAULT_MC_*.
set -euo pipefail
umask 077
export PATH="${VAULT_MC_TEST_PATH:+$VAULT_MC_TEST_PATH:}/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ROOT="${MINIMOI_ROOT:-/opt/minimoi}"
VMC="$ROOT/vault-mc"; PRIVATE="$VMC/career_filter.private.json"; OLD_RULES="$VMC/rules.mc.json"
CRON="${MINIMOI_ETC:-/etc}/cron.d/minimoi-vault-mc-index"
NEXT_RULES="${VAULT_MC_NEXT_RULES:-/opt/minimoi/scripts/career_filter.default.json}"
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

digest() {  # the digest of the running release's rules (no argument) or of a rules file on this host, each with the private file
  local img; img="$(image)" || return 1
  [[ -z "${1:-}" || -f "$1" ]] || return 1
  sandbox --network none -v "$VMC:/vault-mc:ro" ${1:+-v "$1:/rules.json:ro"} "$img" python -c '
import sys
from core.memory_index import career_filter as c
print(c.load(sys.argv[1] or None, "/vault-mc/career_filter.private.json", require_private=True).digest)' "${1:+/rules.json}"
}

crontab_now() {  # root's crontab; an empty one is fine, an unreadable one is not (it would be rewritten as empty)
  local out
  if out="$(crontab -l 2>&1)"; then printf '%s\n' "$out"
  elif [[ "$out" != *"no crontab for"* ]]; then return 1; fi
}
by_hand() { grep -vE '^[[:space:]]*#' | grep -F "$JOB" || true; }

stays() {  # $1 exit code, $2 why: the line made by hand keeps running, alone (two schedules with two sets of rules would rebuild forever)
  rm -f "$CRON"; say "$2; the old schedule stays"; exit "$1"
}

compare() {  # 0 when this host's old rules file, the running release and the new one say the same; else the exit code, with WHY set
  local theirs ours next
  ours="$(digest)" && next="$(digest "$NEXT_RULES")" && theirs="$(digest "$OLD_RULES")" && [[ -n "$ours" && -n "$next" && -n "$theirs" ]] \
    || { WHY="failed: the rules cannot be compared"; return 1; }
  [[ "$theirs" == "$ours" && "$theirs" == "$next" ]] \
    || { WHY="refused: $OLD_RULES (${theirs:0:12}) is not the same as the running release (${ours:0:12}) and the new one (${next:0:12})"; return 4; }
}
retire() { mv -f "$OLD_RULES" "$OLD_RULES.retired"; }  # no longer read: renamed, so nobody edits it expecting an effect

take_over() {  # $1 root's crontab, $2 the line made by hand
  local tab="$1" old="$2" without now backup rc=0
  # only the line we know: one line, these two files. Anything else is for a person to look at.
  [[ "$old" != *$'\n'* && "$old" == *" --rules /vault-mc/rules.mc.json "* && "$old" == *" --private /vault-mc/career_filter.private.json "* ]] \
    || stays 4 "refused: root's crontab runs the index in a way this script does not know"
  compare || rc=$?
  (( rc == 0 )) || stays "$rc" "$WHY"
  backup="$VMC/root-crontab.before-$(date -u +%Y%m%dT%H%M%SZ)"
  printf '%s\n' "$tab" > "$backup"
  without="$(grep -vxF -- "$old" <<< "$tab" || true)"
  write_cron
  crontab - <<< "$without" || true              # judged by what the crontab then holds, not by the exit code
  now="$(crontab_now)" || now=unreadable
  if [[ "$now" != "$without" ]]; then
    [[ "$now" == "$tab" ]] || { crontab "$backup" || true; now="$(crontab_now)" || now=unreadable; }
    [[ "$now" != "$tab" ]] || stays 1 "failed: root's crontab could not be changed"
    say "FAILED: root's crontab is not as it was; its copy is $backup. The release's schedule is in place"; exit 1
  fi
  retire
  say "took over from root's crontab (copy: $backup)"
}

write_cron() {
  mkdir -p "${CRON%/*}"
  printf '%s\n' "# minimoi-vault-mc-index (#594): from scripts/operations/vault_mc_index.sh; edit the repo, not this file" \
    "7,22,37,52 * * * * root /opt/minimoi/scripts/vault_mc_index.sh run >> /opt/minimoi/logs/vault_mc_index.log 2>&1" > "${CRON%/*}/.vmi.tmp"
  chmod 0644 "${CRON%/*}/.vmi.tmp"; mv -f "${CRON%/*}/.vmi.tmp" "$CRON"
}

install_job() {
  [[ -d "$VMC/index" ]] || { say "not set up on this host (setup makes the folders)"; exit 3; }
  [[ -f "$PRIVATE" ]] || { say "refused: $PRIVATE is missing; restore it, it may hold limits"; exit 4; }
  local tab old rc=0; tab="$(crontab_now)" || { say "failed: root's crontab cannot be read"; exit 1; }
  old="$(by_hand <<< "$tab")"
  if [[ -n "$old" ]]; then take_over "$tab" "$old"
  elif [[ -e "$OLD_RULES" ]]; then              # the line is gone but its rules are not: they may hold limits
    compare || rc=$?
    (( rc == 0 )) || { say "$WHY; nothing was changed. Move its limits to the private file, then rename it"; exit "$rc"; }
    retire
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
