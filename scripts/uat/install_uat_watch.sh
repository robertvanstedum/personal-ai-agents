#!/usr/bin/env bash
# Installs or updates the staging UAT watcher: its own checkout at one commit, and the systemd timer that runs it every
# 5 minutes. On the staging host, as root:
#
#   scripts/uat/install_uat_watch.sh [commit]        default: origin/main
#   UAT_WATCH_COMMIT=<sha> UAT_WATCH_BRANCH=<branch> bash install_uat_watch.sh     the same, e.g. through ssm_run.sh
#
# * The checkout (/opt/minimoi-staging-src/uat) holds only the watcher's own code: uat_watch.sh, uat_cases.sh and
#   run_staging_uat.sh. The cases it runs come from the deployed release at each run (uat_cases.sh), so this script runs
#   only when the watcher's own code changes.
# * It refuses a checkout with local changes: the host never carries a hand edit.
# * It writes minimoi-uat-watch.service and .timer only when they differ, then enables the timer. Same unit text as
#   installed by hand on 26 Nov 2026.
# * Staging only: it needs /opt/minimoi-staging and refuses a host with the production root /opt/minimoi/.env.
set -euo pipefail

DIR="${UAT_WATCH_DIR:-/opt/minimoi-staging-src/uat}"
URL="${UAT_WATCH_URL:-https://github.com/robertvanstedum/personal-ai-agents.git}"
WANT="${1:-${UAT_WATCH_COMMIT:-}}"
BRANCH="${UAT_WATCH_BRANCH:-main}"
UNIT_DIR="${UAT_UNIT_DIR:-/etc/systemd/system}"
LOG=/opt/minimoi-staging/uat/watch.log

[ -d /opt/minimoi-staging ] || { echo "refusing: no /opt/minimoi-staging here, so this is not the staging host" >&2; exit 2; }
[ ! -e /opt/minimoi/.env ] || { echo "refusing: /opt/minimoi/.env exists, so this looks like production" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "refusing: run as root (systemd units)" >&2; exit 2; }

# a clone or a worktree of another checkout (as on the host since 26 Nov: a worktree of /opt/minimoi-staging-src/repo)
top="$(git -C "$DIR" rev-parse --show-toplevel 2>/dev/null || true)"
if [ -z "$top" ] || [ "$top" != "$(cd "$DIR" && pwd -P)" ]; then
  git clone -q --no-checkout "$URL" "$DIR"
fi
# a clone that never got checked out (no index) has nothing local to lose; anything else must be clean
if [ -f "$(git -C "$DIR" rev-parse --path-format=absolute --git-path index)" ] \
   && [ -n "$(git -C "$DIR" status --porcelain --untracked-files=no)" ]; then
  echo "refusing: $DIR has local changes; the watcher's code comes from git only" >&2
  git -C "$DIR" status --short --untracked-files=no >&2
  exit 1
fi
git -C "$DIR" fetch -q origin "refs/heads/$BRANCH"
target="${WANT:-$(git -C "$DIR" rev-parse FETCH_HEAD)}"
git -C "$DIR" cat-file -e "$target^{commit}" 2>/dev/null || git -C "$DIR" fetch -q origin "$target"
before="$(git -C "$DIR" rev-parse --short=12 HEAD 2>/dev/null || echo none)"
# under the UAT lock, so no UAT run starts on a half-written tree (waits for a run in progress)
mkdir -p /opt/minimoi-staging/uat
exec 9>"${UAT_LOCK:-/opt/minimoi-staging/uat/.uat.lock}"
flock -w 900 9 || { echo "a UAT run held the lock for 15 minutes: try again later" >&2; exit 1; }
git -C "$DIR" checkout -q --detach "$target"
echo "watcher checkout $DIR: $before → $(git -C "$DIR" rev-parse --short=12 HEAD)"
for f in uat_watch.sh uat_cases.sh run_staging_uat.sh; do
  [ -x "$DIR/scripts/uat/$f" ] || { echo "the commit has no executable scripts/uat/$f" >&2; exit 1; }
done

changed=0
put() {                                      # $1 file, stdin its text; rewritten only when it differs
  local new; new="$(cat)"
  if [ "$(cat "$UNIT_DIR/$1" 2>/dev/null)" != "$new" ]; then
    printf '%s\n' "$new" > "$UNIT_DIR/$1"; changed=1; echo "wrote $UNIT_DIR/$1"
  fi
}
put minimoi-uat-watch.service <<EOF
[Unit]
Description=MiniMoi staging automatic UAT watcher (SPEC_AUTOMATIC_UAT v0.1 section 5)
[Service]
Type=oneshot
ExecStart=/bin/bash -c '$DIR/scripts/uat/uat_watch.sh >> $LOG 2>&1'
EOF
put minimoi-uat-watch.timer <<'EOF'
[Unit]
Description=Run the MiniMoi staging UAT watcher every 5 minutes
[Timer]
OnBootSec=5min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF
[ "$changed" = 0 ] || systemctl daemon-reload
systemctl enable --now minimoi-uat-watch.timer
echo "timer: $(systemctl is-enabled minimoi-uat-watch.timer) / $(systemctl is-active minimoi-uat-watch.timer)"
