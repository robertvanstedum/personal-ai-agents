#!/bin/bash
# Refreshes Master Craftsman's copy of the repository on production (MC itself cannot reach GitHub).
# Usage (on the host, as root): refresh [nightly] | install-cron
#
# The copy is writable from inside MC's container, so nothing in it is trusted: no git on the host reads it, and the host
# never writes through anything MC can place. Two steps:
#   1. the host fetches the public repository, from a fixed address, into repo-source.git, which MC cannot see;
#   2. a throwaway container with no network, as the copy's owner, writes those files into the copy and gives it a fresh .git.
# A file changed in the copy is left alone: the update is skipped and says so. So is work only its .git holds (a branch, a
# stash, a commit of its own). A deleted file comes back.
#
# Run by each production deploy (MINIMOI_MC_REPO_REF = the released commit) and nightly at 04:40 Chicago (main).
# Result: work/REPO_COPY_STATUS.txt, "status=ok|skipped|held commit= wanted= dirty= untracked= reason= at=", read by job
# health. To freeze the copy for a sitting, create repo-refresh.hold in MC's folder (root-only); remove it to resume.
set -euo pipefail
umask 022

MC_DIR="${MINIMOI_MC_DIR:-/opt/minimoi/mc}"
URL="${MINIMOI_MC_REPO_URL:-https://github.com/robertvanstedum/personal-ai-agents.git}"
REF="${MINIMOI_MC_REPO_REF:-main}"
CONTAINER="${MINIMOI_MC_CONTAINER:-minimoi-mc-agent}"
ROOT_DIR="${MINIMOI_ROOT:-/opt/minimoi}"
ETC="${MINIMOI_ETC:-/etc}"
UNIT=minimoi-mc-repo-refresh
LOCK_WAIT="${MINIMOI_MC_LOCK_WAIT:-600}"

# Runs inside the throwaway container. R the copy, W the work folder, S the fetched store (read-only). Its own git folder is
# made fresh each time. BASES are the commits the copy may still hold files from (the last applied, and any a cut-off run was
# writing). A file that would be overwritten or removed, and matches none of them nor the wanted commit, stops the update.
INNER='
set -u
R=${R:-/repo}; W=${W:-/work}; S=${S:-/source}
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null LC_ALL=C
G=$(mktemp -d) && T=$(mktemp -d) || exit 3
g() { git --git-dir="$G" --work-tree="$R" -c core.hooksPath=/dev/null -c core.quotePath=false -c gc.auto=0 "$@"; }
st=skipped; dirty=unknown; untracked=unknown; have=$PREV; touched=0
# Reads the wanted paths, then the untracked ones: prints an untracked file that stands where a folder or file must go.
cat > "$T/clash.awk" <<\EOF
NR == FNR { want[$0] = 1; q = $0; while (sub(/\/[^\/]*$/, "", q)) parent[q] = 1; next }
{ if ($0 in parent) { print; next }
  q = $0; while (sub(/\/[^\/]*$/, "", q)) if (q in want) { print; break } }
EOF
# A folder made read-only inside a .git must not leave it there for good.
clear_old() { chmod -R u+rwx "$@" 2>/dev/null; rm -rf "$@"; }
there() { while IFS= read -r p; do if [ -f "$R/$p" ] || [ -L "$R/$p" ]; then printf "%s\n" "$p"; fi; done; }

# Is there work that only the old .git holds, and a fresh one would lose? Read as plain files, never by running git on it.
# Every commit it names (branches, detached heads, linked worktrees, and tags once a fresh .git has been written) must be
# one the store holds, which means a public one.
named() {
  d="$R/.git"
  kinds=refs/heads
  [ "$PREV" = unknown ] || kinds="refs/heads refs/tags"                # the first clone may carry public tags
  for f in "$d/HEAD" "$d"/worktrees/*/HEAD; do [ ! -f "$f" ] || printf "%s\n" "$(head -c 200 "$f")"; done
  for k in $kinds; do
    [ ! -d "$d/$k" ] || find "$d/$k" -type f | while IFS= read -r f; do printf "%s\n" "$(head -c 200 "$f")"; done
    [ ! -f "$d/packed-refs" ] || awk -v k="$k/" "index(\$2, k) == 1 { print \$1 }" "$d/packed-refs"
  done
}
own_work() {
  d="$R/.git"
  [ -d "$d" ] || return 1
  if [ -e "$d/refs/stash" ] || grep -q " refs/stash$" "$d/packed-refs" 2>/dev/null; then return 0; fi
  named | while IFS= read -r v; do
    case $v in
      ""|"ref: "*) ;;                                                 # a branch is listed by itself
      *[!0-9a-f]*) echo own ;;
      *) git --git-dir="$G" cat-file -e "$v^{commit}" 2>/dev/null || echo own ;;
    esac
  done | grep -q own
}

apply() {
  git init -q --bare "$G" && git --git-dir="$G" config core.bare false || return 1
  clear_old "$R/.git.new" "$R/.git.old" || return 1                  # left by a run that was cut off
  printf "%s\n" "$S/objects" > "$G/objects/info/alternates" || return 1
  if [ -f "$S/shallow" ]; then cp "$S/shallow" "$G/shallow" || return 1; fi
  # Compare bytes: a .gitattributes in the copy must not make an edit look like no change.
  mkdir -p "$G/info" && printf "%s\n" "* -text -ident -filter -working-tree-encoding -eol" > "$G/info/attributes" || return 1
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
  if own_work; then REASON=local_commits; return 1; fi
  touched=1
  comm -23 "$T/known" "$T/list" | there | tr "\n" "\0" | (cd "$R" && xargs -0 rm -f --) || return 1
  g checkout-index -a -f || { REASON=checkout_failed; return 1; }
  g update-index -q --refresh >/dev/null 2>&1
  # Always a fresh .git: one the agent wrote, whatever commit it names, never survives.
  # Moved aside whole, then removed: a cut-off removal never leaves a half .git in place.
  cp -R "$G" "$R/.git.new" && rm "$R/.git.new/objects/info/alternates" \
    && cp -R "$S/objects/." "$R/.git.new/objects/" && printf "%s\n" "$WANT" > "$R/.git.new/HEAD" \
    && { [ ! -e "$R/.git" ] && [ ! -L "$R/.git" ] || mv "$R/.git" "$R/.git.old"; } \
    && mv "$R/.git.new" "$R/.git" && clear_old "$R/.git.old" || { REASON=git_folder; return 1; }
}

if [ "$HELD" = 1 ]; then
  st=held
elif [ -z "$REASON" ]; then
  if apply; then st=ok; have=$WANT; else REASON=${REASON:-error}; fi
fi
line="status=$st commit=$have wanted=$WANT dirty=$dirty untracked=$untracked reason=${REASON:-none} at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
[ ! -d "$W/REPO_COPY_STATUS.txt" ] || exit 3        # mv would move the record into it and report success
printf "%s\n" "$line" > "$W/.REPO_COPY_STATUS.tmp" && mv -f "$W/.REPO_COPY_STATUS.tmp" "$W/REPO_COPY_STATUS.txt" || exit 3
echo "mc-repo-refresh: $line"
[ "$st" = skipped ] || exit 0
[ "$touched" = 1 ] || exit 4                         # skipped with the copy not touched
exit 1
'

# Run in the container, once, while nothing is recorded as applied: the commit the copy says it is at and the one its
# clone's main branch names, one per line, read as plain text (no git). A wrong answer can only name another public commit.
HEAD_OF_COPY='
d=${R:-/repo}/.git
ref() {
  case $1 in *..*) return ;; esac
  if [ -f "$d/$1" ]; then head -c 200 "$d/$1"; else awk -v r="$1" "\$2 == r { print \$1 }" "$d/packed-refs" 2>/dev/null; fi
}
h=$(head -c 200 "$d/HEAD" 2>/dev/null)
case $h in "ref: refs/heads/"*) h=$(ref "${h#ref: }") ;; esac
printf "%s\n%s\n" "$h" "$(ref refs/heads/main)"
'

REPORT=""        # set once there is a copy and a work folder: from then on a failure is written where job health reads it

# The container normally writes the status. When it could not, the host does: written in MC's folder (root-only) and
# renamed into place, so whatever stands at that name in the work folder is replaced, never followed.
report_failure() {
  python3 -I - "$MC_DIR" "$MC_DIR/work/REPO_COPY_STATUS.txt" \
    "status=skipped commit=${2:-unknown} wanted=${3:-unknown} dirty=unknown untracked=unknown reason=$1 at=$(date -u +%Y-%m-%dT%H:%M:%SZ)" <<'PY' || true
import os, sys, tempfile
folder, target, line = sys.argv[1:4]
fd, tmp = tempfile.mkstemp(prefix=".repo-status.", dir=folder)
with os.fdopen(fd, "w") as out:
    out.write(line + "\n")
os.chmod(tmp, 0o644)
try:
    os.replace(tmp, target)
finally:
    if os.path.exists(tmp):
        os.unlink(tmp)
PY
}

die() { echo "mc-repo-refresh: $1" >&2; [[ -z "$REPORT" ]] || report_failure "${2:-error}"; exit 1; }

# The copy's files are only ever handled inside this: no network, no capabilities, the copy's owner.
confined() { timeout -k 10 "$1" docker run --rm --init --name "$UNIT" --network none --user "$2" --cap-drop ALL \
    --security-opt no-new-privileges --read-only --tmpfs /tmp --pids-limit 100 --memory 512m -e HOME=/tmp "${@:3}"; }

refresh() {
  local repo="$MC_DIR/repo" work="$MC_DIR/work" src="$MC_DIR/repo-source.git" held=0 reason="" want=unknown prev=unknown bases="" head="" main="" found="" spec sha image owner added=0 rc=0
  [[ -d "$repo" ]] || die "no repository copy at $repo"
  [[ -d "$work" ]] || die "no work folder at $work"
  REPORT=1
  # A deploy and the nightly run may meet: wait, so the deploy's commit is not skipped.
  if command -v flock >/dev/null; then exec 9>"$MC_DIR/.repo-refresh.lock"; flock -w "$LOCK_WAIT" 9 || die "another run holds the lock" busy; fi
  [[ -f "$src/HEAD" ]] || git init -q --bare "$src" || die "cannot make $src"
  # The image only supplies git. If MC's container is gone, the last one used still reports and updates.
  if [[ -n "${MINIMOI_MC_REFRESH_IMAGE:-}" ]]; then image="$MINIMOI_MC_REFRESH_IMAGE"; printf '%s\n' "$image" > "$src/image"
  elif image="$(docker inspect --format '{{.Image}}' "$CONTAINER" 2>/dev/null)"; then printf '%s\n' "$image" > "$src/image"
  else image="$(cat "$src/image" 2>/dev/null)" || die "cannot read the image of $CONTAINER, and none is remembered" no_image; fi
  owner="$(stat -c %u:%g "$repo" 2>/dev/null || stat -f %u:%g "$repo")"
  [[ "$owner" != 0:* ]] || die "the copy is owned by root" copy_owned_by_root
  docker rm -f "$UNIT" >/dev/null 2>&1 || true
  [[ -e "$MC_DIR/repo-refresh.hold" ]] && held=1
  if [[ $held == 0 ]]; then
    if [[ $REF =~ ^[0-9a-f]{40}$ ]]; then spec="+$REF:refs/heads/source"; else spec="+refs/heads/$REF:refs/heads/source"; fi
    if timeout -k 10 240 git --git-dir="$src" -c gc.auto=0 fetch -q --depth=1 "$URL" "$spec"; then
      want="$(git --git-dir="$src" rev-parse --verify -q refs/heads/source)" || reason=fetch_failed
    else
      reason=fetch_failed
    fi
  fi
  [[ -f "$src/applied" ]] && prev="$(cat "$src/applied")"
  if [[ $held == 0 && -z $reason ]]; then
    # The first run here has no record, and the copy is usually behind: start from the commit the copy names.
    # An operator can also add the commit a copy holds to repo-source.git/pending, to let it catch up.
    if [[ ! -f "$src/applied" ]]; then
      found="$(confined 60 "$owner" -v "$repo:/repo:ro" --entrypoint /bin/sh "$image" -c "$HEAD_OF_COPY")" || found=""
      head="$(sed -n 1p <<<"$found")"; main="$(sed -n 2p <<<"$found")"
      [[ $head =~ ^[0-9a-f]{40}$ ]] || head=""
      # Fetched only to know it is public: the copy's files are not expected to match it, so it is no baseline.
      [[ ! $main =~ ^[0-9a-f]{40}$ ]] || git --git-dir="$src" cat-file -e "$main^{commit}" 2>/dev/null \
        || timeout -k 10 120 git --git-dir="$src" -c gc.auto=0 fetch -q --depth=1 "$URL" "$main" || true
    fi
    for sha in $head $( { cat "$src/applied" 2>/dev/null; tail -n 4 "$src/pending" 2>/dev/null; } || true ); do
      [[ $sha =~ ^[0-9a-f]{40}$ ]] || continue
      git --git-dir="$src" cat-file -e "$sha^{commit}" 2>/dev/null \
        || timeout -k 10 120 git --git-dir="$src" -c gc.auto=0 fetch -q --depth=1 "$URL" "$sha" || continue
      bases="$bases$sha "
    done
    # Written before the copy is touched, so a run cut off half way is recognised next time.
    [[ "$(tail -n 1 "$src/pending" 2>/dev/null || true)" == "$want" ]] || { printf '%s\n' "$want" >> "$src/pending"; added=1; }
  fi
  confined 300 "$owner" \
    -e "HELD=$held" -e "BASES=$bases" -e "PREV=$prev" -e "WANT=$want" -e "REASON=$reason" \
    -v "$src:/source:ro" -v "$repo:/repo" -v "$work:/work" --entrypoint /bin/sh "$image" -c "$INNER" || rc=$?
  docker rm -f "$UNIT" >/dev/null 2>&1 || true
  # Skipped with nothing touched: the record just added is taken back, so it cannot push out a cut-off run's.
  if [[ $rc == 4 ]]; then
    [[ $added == 0 ]] || { sed '$d' "$src/pending" > "$src/pending.tmp" && mv -f "$src/pending.tmp" "$src/pending"; }
    rc=1
  fi
  # 0 applied, 1 skipped (both written by the container). Anything else: it did not get that far.
  [[ $rc == 0 || $rc == 1 ]] || report_failure "container_$rc" "$prev" "$want"
  if [[ $rc == 0 && $held == 0 ]]; then printf '%s\n' "$want" > "$src/applied"; rm -f "$src/pending"; fi
  # Job health watches this for the nightly run alone: a deploy, or a run that failed, must not make it look alive.
  [[ $rc != 0 || "${1:-}" != nightly ]] || touch "$MC_DIR/repo-refresh.nightly"
  return "$rc"
}

# Writes the nightly schedule, and takes out the earlier refresh line, which MC's release script wrote beside the judgment
# collection. 3: this host has no copy of MC's.
install_cron() {
  local d="$ETC/cron.d" old tmp
  [[ -d "$MC_DIR/repo" ]] || return 3
  # Job health counts from when the schedule is first written, not as "never ran" until the first night.
  [[ -e "$MC_DIR/repo-refresh.nightly" ]] || touch "$MC_DIR/repo-refresh.nightly"
  old="$d/minimoi-mc-judgment"
  if [[ -f "$old" ]] && grep -qF "git -C $MC_DIR/repo " "$old"; then
    tmp="$(mktemp "$d/.mc-judgment.XXXXXX")"
    grep -vF "git -C $MC_DIR/repo " "$old" > "$tmp" || true
    chmod 0644 "$tmp"; mv -f "$tmp" "$old"
  fi
  tmp="$(mktemp "$d/.mc-repo-refresh.XXXXXX")"
  printf 'CRON_TZ=America/Chicago\n40 4 * * * root /bin/bash %s/scripts/mc_repo_refresh.sh refresh nightly >> %s/logs/mc-repo-refresh.log 2>&1\n' \
    "$ROOT_DIR" "$ROOT_DIR" > "$tmp"
  chmod 0644 "$tmp"; mv -f "$tmp" "$d/minimoi-mc-repo-refresh"
}

case "${1:-}" in
  refresh) refresh "${2:-}" ;;
  install-cron) install_cron ;;
  *) echo "usage: $0 refresh | install-cron" >&2; exit 2 ;;
esac
