#!/bin/bash
# Dev's refresh step for Master Craftsman's copy of the repository (INIT-2026-0029, phase 1). Production refreshes that copy
# in .github/workflows/deploy.yml; Dev is moved by operator commands, so its copy once fell a month behind.
# Usage (on the Dev host, as root): refresh | install | remove
#
# The copy is writable from inside MC's container, so nothing in it is trusted: no git ever reads its settings, hooks or
# excludes, and the host never writes into it. Two steps:
#   1. the host fetches the public repository, from a fixed address, into repo-source.git, which MC cannot see;
#   2. a throwaway container with no network, as the copy's owner, writes those files into the copy and gives it a fresh .git.
# A file changed in the copy is left alone: the update is skipped and says so.
#
# Result: work/REPO_COPY_STATUS.txt, "status=ok|skipped|held commit= wanted= dirty= untracked= reason= at=". An old "at"
# means the step is not running. To freeze the copy for a sitting, create repo-refresh.hold in MC's folder (root-only, so
# MC cannot); remove it to resume.
set -euo pipefail
umask 022

MC_DIR="${MINIMOI_MC_DIR:-/opt/minimoi-staging/mc}"
URL="${MINIMOI_MC_REPO_URL:-https://github.com/robertvanstedum/personal-ai-agents.git}"
REF="${MINIMOI_MC_REPO_REF:-main}"
CONTAINER="${MINIMOI_MC_CONTAINER:-minimoi-mc-agent}"
SCRIPT_DIR="${MINIMOI_MC_SCRIPT_DIR:-/opt/minimoi-staging/scripts}"
ETC="${MINIMOI_ETC:-/etc}"
SCTL="${SYSTEMCTL:-systemctl}"
UNIT=minimoi-mc-repo-refresh

# Runs inside the throwaway container. R the copy, W the work folder, S the fetched store (read-only). Its own git folder is
# made fresh each time. BASES are the commits the copy may still hold files from (the last applied, and any a cut-off run was
# writing). A file that would be overwritten or removed, and matches none of them nor the wanted commit, stops the update.
INNER='
set -u
R=${R:-/repo}; W=${W:-/work}; S=${S:-/source}
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null LC_ALL=C
G=$(mktemp -d) && T=$(mktemp -d) || exit 3
g() { git --git-dir="$G" --work-tree="$R" -c core.hooksPath=/dev/null -c core.quotePath=false -c gc.auto=0 "$@"; }
st=skipped; dirty=unknown; untracked=unknown; have=$PREV
# Reads the wanted paths, then the untracked ones: prints an untracked file that stands where a folder or file must go.
cat > "$T/clash.awk" <<\EOF
NR == FNR { want[$0] = 1; q = $0; while (sub(/\/[^\/]*$/, "", q)) parent[q] = 1; next }
{ if ($0 in parent) { print; next }
  q = $0; while (sub(/\/[^\/]*$/, "", q)) if (q in want) { print; break } }
EOF
there() { while IFS= read -r p; do if [ -f "$R/$p" ] || [ -L "$R/$p" ]; then printf "%s\n" "$p"; fi; done; }

apply() {
  git init -q --bare "$G" && git --git-dir="$G" config core.bare false || return 1
  printf "%s\n" "$S/objects" > "$G/objects/info/alternates" || return 1
  if [ -f "$S/shallow" ]; then cp "$S/shallow" "$G/shallow" || return 1; fi
  : > "$T/safe"; : > "$T/known"
  for base in $BASES "$WANT"; do                       # the wanted commit last: its index and list are used below
    g read-tree "$base" || { REASON=no_baseline; return 1; }
    g update-index -q --refresh >/dev/null 2>&1
    g ls-files > "$T/list" && g diff-files --name-only > "$T/diff" || return 1
    sort -o "$T/list" "$T/list" && sort -o "$T/diff" "$T/diff" || return 1
    comm -23 "$T/list" "$T/diff" >> "$T/safe" && cat "$T/list" >> "$T/known" || return 1
  done
  sort -u -o "$T/safe" "$T/safe" && sort -u -o "$T/known" "$T/known" || return 1
  g ls-files --others > "$T/others" && sort -o "$T/others" "$T/others" || return 1
  comm -23 "$T/others" "$T/known" > "$T/extra" || return 1
  untracked=$(($(wc -l < "$T/extra")))
  { comm -23 "$T/known" "$T/safe" | there; awk -f "$T/clash.awk" "$T/list" "$T/extra"; } | sort -u > "$T/changed" || return 1
  dirty=$(($(wc -l < "$T/changed")))
  [ "$dirty" = 0 ] || { REASON=local_changes; head -n 5 "$T/changed" | sed "s/^/mc-repo-refresh: changed: /"; return 1; }
  comm -23 "$T/known" "$T/list" | there | tr "\n" "\0" | (cd "$R" && xargs -0 rm -f --) || return 1
  g checkout-index -a -f || { REASON=checkout_failed; return 1; }
  g update-index -q --refresh >/dev/null 2>&1
  # Always a fresh .git: one the agent wrote, whatever commit it names, never survives.
  rm -rf "$R/.git.new" && cp -R "$G" "$R/.git.new" && rm "$R/.git.new/objects/info/alternates" \
    && cp -R "$S/objects/." "$R/.git.new/objects/" && printf "%s\n" "$WANT" > "$R/.git.new/HEAD" \
    && rm -rf "$R/.git" && mv "$R/.git.new" "$R/.git" || { REASON=git_folder; return 1; }
}

if [ "$HELD" = 1 ]; then
  st=held
elif [ -z "$REASON" ]; then
  if apply; then st=ok; have=$WANT; else REASON=${REASON:-error}; fi
fi
line="status=$st commit=$have wanted=$WANT dirty=$dirty untracked=$untracked reason=${REASON:-none} at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf "%s\n" "$line" > "$W/.REPO_COPY_STATUS.tmp" && mv -f "$W/.REPO_COPY_STATUS.tmp" "$W/REPO_COPY_STATUS.txt" || exit 3
echo "mc-repo-refresh: $line"
[ "$st" != skipped ]
'

die() { echo "mc-repo-refresh: $1" >&2; exit 1; }

refresh() {
  local repo="$MC_DIR/repo" work="$MC_DIR/work" src="$MC_DIR/repo-source.git" held=0 reason="" want=unknown prev=unknown bases="" sha image owner rc=0
  [[ -d "$repo" ]] || die "no repository copy at $repo"
  [[ -d "$work" ]] || die "no work folder at $work"
  if command -v flock >/dev/null; then exec 9>"$MC_DIR/.repo-refresh.lock"; flock -n 9 || exit 0; fi
  [[ -f "$src/HEAD" ]] || git init -q --bare "$src" || die "cannot make $src"
  [[ -e "$MC_DIR/repo-refresh.hold" ]] && held=1
  if [[ $held == 0 ]]; then
    if timeout -k 10 240 git --git-dir="$src" -c gc.auto=0 fetch -q --depth=1 "$URL" "+refs/heads/$REF:refs/heads/source"; then
      want="$(git --git-dir="$src" rev-parse --verify -q refs/heads/source)" || reason=fetch_failed
    else
      reason=fetch_failed
    fi
  fi
  [[ -f "$src/applied" ]] && prev="$(cat "$src/applied")"
  if [[ $held == 0 && -z $reason ]]; then
    # An operator can add the commit a copy holds to repo-source.git/pending, to let a copy that is behind catch up.
    for sha in $( { cat "$src/applied" 2>/dev/null; tail -n 4 "$src/pending" 2>/dev/null; } || true ); do
      [[ $sha =~ ^[0-9a-f]{40}$ ]] || continue
      git --git-dir="$src" cat-file -e "$sha^{commit}" 2>/dev/null \
        || timeout -k 10 120 git --git-dir="$src" -c gc.auto=0 fetch -q --depth=1 "$URL" "$sha" || continue
      bases="$bases$sha "
    done
    # Written before the copy is touched, so a run cut off half way is recognised next time.
    [[ "$(tail -n 1 "$src/pending" 2>/dev/null || true)" == "$want" ]] || printf '%s\n' "$want" >> "$src/pending"
  fi
  # The image only supplies git. If MC's container is gone, the last one used still reports and updates.
  if image="$(docker inspect --format '{{.Image}}' "$CONTAINER" 2>/dev/null)"; then printf '%s\n' "$image" > "$src/image"
  else image="$(cat "$src/image" 2>/dev/null)" || die "cannot read the image of $CONTAINER, and none is remembered"; fi
  owner="$(stat -c %u:%g "$repo" 2>/dev/null || stat -f %u:%g "$repo")"
  [[ "$owner" != 0:* ]] || die "the copy is owned by root"
  docker rm -f "$UNIT" >/dev/null 2>&1 || true
  timeout -k 10 300 docker run --rm --init --name "$UNIT" --network none --user "$owner" --cap-drop ALL \
    --security-opt no-new-privileges --read-only --tmpfs /tmp --pids-limit 100 --memory 512m -e HOME=/tmp \
    -e "HELD=$held" -e "BASES=$bases" -e "PREV=$prev" -e "WANT=$want" -e "REASON=$reason" \
    -v "$src:/source:ro" -v "$repo:/repo" -v "$work:/work" --entrypoint /bin/sh "$image" -c "$INNER" || rc=$?
  docker rm -f "$UNIT" >/dev/null 2>&1 || true
  if [[ $rc == 0 && $held == 0 ]]; then printf '%s\n' "$want" > "$src/applied"; rm -f "$src/pending"; fi
  return "$rc"
}

install_timer() {
  local u="$ETC/systemd/system"
  mkdir -p "$u" "$SCRIPT_DIR"
  cp "${BASH_SOURCE[0]}" "$SCRIPT_DIR/.mr.tmp" && chmod 0755 "$SCRIPT_DIR/.mr.tmp" && mv -f "$SCRIPT_DIR/.mr.tmp" "$SCRIPT_DIR/mc_repo_refresh.sh"
  printf '[Unit]\nDescription=Refresh MC repository copy on Dev\nAfter=network-online.target docker.service\n[Service]\nType=oneshot\nTimeoutStartSec=700\nEnvironment=MINIMOI_MC_DIR=%s\nEnvironment=MINIMOI_MC_REPO_REF=%s\nExecStart=%s/mc_repo_refresh.sh refresh\n' \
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
