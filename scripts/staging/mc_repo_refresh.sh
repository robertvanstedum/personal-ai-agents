#!/bin/bash
# Dev's refresh step for Master Craftsman's copy of the repository (INIT-2026-0029, phase 1). Production refreshes that copy
# in .github/workflows/deploy.yml; Dev is moved by operator commands, so its copy once fell a month behind.
# Usage (on the Dev host, as root): refresh | install | remove
#
# The copy is mounted writable into MC's container, so no git command runs in it on the host: a hook or a config line placed
# there would run as the host user. git runs in a throwaway container (MC's own image, which has git) that sees only the
# copy and the work folder, as the copy's owner, with no capabilities.
#
# Result: work/REPO_COPY_STATUS.txt, "status=ok|skipped|held commit= wanted= dirty= at=". To freeze the copy for a sitting,
# create repo-refresh.hold in MC's folder (root-only, so MC cannot); remove it to resume.
set -euo pipefail
umask 022

MC_DIR="${MINIMOI_MC_DIR:-/opt/minimoi-staging/mc}"
REF="${MINIMOI_MC_REPO_REF:-main}"
CONTAINER="${MINIMOI_MC_CONTAINER:-minimoi-mc-agent}"
SCRIPT_DIR="${MINIMOI_MC_SCRIPT_DIR:-/opt/minimoi-staging/scripts}"
ETC="${MINIMOI_ETC:-/etc}"
SCTL="${SYSTEMCTL:-systemctl}"
UNIT=minimoi-mc-repo-refresh

# Runs inside the throwaway container. R is the copy, W the work folder. A fetch that fails, or a local change the new
# commit would overwrite, leaves the copy as it was and says so; nothing is reset or removed.
INNER='
R=${R:-/repo}; W=${W:-/work}
g() { git -C "$R" -c core.hooksPath=/dev/null -c core.fsmonitor=false "$@"; }
st=ok; want=unknown
if [ "$HELD" = 1 ]; then
  st=held
elif g fetch -q --depth=1 origin "$REF" && want=$(g rev-parse FETCH_HEAD) && g checkout -q --detach FETCH_HEAD; then
  st=ok
else
  st=skipped
fi
have=$(g rev-parse HEAD 2>/dev/null) || have=none
dirty=$(g status --porcelain 2>/dev/null | wc -l | tr -d " ")
line="status=$st commit=$have wanted=$want dirty=$dirty at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf "%s\n" "$line" > "$W/.REPO_COPY_STATUS.tmp" && mv -f "$W/.REPO_COPY_STATUS.tmp" "$W/REPO_COPY_STATUS.txt" || exit 3
echo "mc-repo-refresh: $line"
[ "$st" != skipped ]
'

die() { echo "mc-repo-refresh: $1" >&2; exit 1; }

refresh() {
  local repo="$MC_DIR/repo" work="$MC_DIR/work" held=0 image owner
  [[ -d "$repo/.git" ]] || die "no repository copy at $repo"
  [[ -d "$work" ]] || die "no work folder at $work"
  [[ -e "$MC_DIR/repo-refresh.hold" ]] && held=1
  if command -v flock >/dev/null; then exec 9>"$MC_DIR/.repo-refresh.lock"; flock -n 9 || exit 0; fi
  image="$(docker inspect --format '{{.Image}}' "$CONTAINER")" || die "cannot read the image of $CONTAINER"
  owner="$(stat -c %u:%g "$repo" 2>/dev/null || stat -f %u:%g "$repo")"
  [[ "$owner" != 0:* ]] || die "the copy is owned by root"
  timeout 300 docker run --rm --user "$owner" --cap-drop ALL --security-opt no-new-privileges --read-only \
    --tmpfs /tmp --pids-limit 100 --memory 256m -e HOME=/tmp -e GIT_TERMINAL_PROMPT=0 -e "REF=$REF" -e "HELD=$held" \
    -v "$repo:/repo" -v "$work:/work" --entrypoint /bin/sh "$image" -c "$INNER"
}

install_timer() {
  local u="$ETC/systemd/system"
  mkdir -p "$u" "$SCRIPT_DIR"
  cp "${BASH_SOURCE[0]}" "$SCRIPT_DIR/.mr.tmp" && chmod 0755 "$SCRIPT_DIR/.mr.tmp" && mv -f "$SCRIPT_DIR/.mr.tmp" "$SCRIPT_DIR/mc_repo_refresh.sh"
  printf '[Unit]\nDescription=Refresh MC repository copy on Dev\nAfter=network-online.target docker.service\n[Service]\nType=oneshot\nEnvironment=MINIMOI_MC_DIR=%s\nEnvironment=MINIMOI_MC_REPO_REF=%s\nExecStart=%s/mc_repo_refresh.sh refresh\n' \
    "$MC_DIR" "$REF" "$SCRIPT_DIR" > "$u/$UNIT.service"
  printf '[Unit]\nDescription=MC repository copy on Dev, every 15 minutes\n[Timer]\nOnBootSec=3min\nOnCalendar=*:0/15\nPersistent=true\n[Install]\nWantedBy=timers.target\n' \
    > "$u/$UNIT.timer"
  "$SCTL" daemon-reload; "$SCTL" enable --now "$UNIT.timer"
  echo "installed $UNIT.timer ($MC_DIR, ref $REF)"
}

case "${1:-}" in
  refresh) refresh ;;
  install) install_timer ;;
  remove) "$SCTL" disable --now "$UNIT.timer" || true
          rm -f "$ETC/systemd/system/$UNIT.timer" "$ETC/systemd/system/$UNIT.service"; "$SCTL" daemon-reload ;;
  *) echo "usage: $0 refresh | install | remove" >&2; exit 2 ;;
esac
