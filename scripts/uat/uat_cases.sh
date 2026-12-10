#!/usr/bin/env bash
# The UAT cases at the commit staging runs, as a folder run_staging_uat.sh takes as UAT_REPO_DIR. uat_watch.sh calls it
# before every automatic run, so a deploy is tested with its own release's cases. Until 9 Dec 2026 the watcher ran the
# cases of the checkout it was installed from: 28 Nov cases against release 7.
#
#   scripts/uat/uat_cases.sh      prints "<folder> <commit> <where the commit came from>" on one line; notes on stderr
#
# * The commit: the newest deploy record by time, $UAT_OPERATORS_DIR/*/applied.json ("commit", 40 hex; "branch" helps
#   the fetch). Every staging slice deploy writes one. No record: origin/main.
# * The files: only what the runner reads (tests/uat, docker/Dockerfile.uat), exported with git archive from this
#   checkout's object store into $UAT_ROOT/cases/<commit>/. The checkout's working files never change, so the watcher's
#   own code stays as installed (scripts/uat/install_uat_watch.sh), whatever an older release branch holds.
# * A deployed commit that is not on GitHub: origin/main, and it says so. No network: the newest earlier export, and it
#   says so. None at all: exit 1, so the watcher starts nothing and tries again next tick.
# * Keeps the last $UAT_KEEP_CASES exports (5).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SELF_REPO="${UAT_SELF_REPO:-$(cd "$HERE/../.." && pwd)}"
UAT_ROOT="${UAT_ROOT:-/opt/minimoi-staging/uat}"
OPERATORS="${UAT_OPERATORS_DIR:-/opt/minimoi-staging/operators}"
CASES="${UAT_CASES_ROOT:-$UAT_ROOT/cases}"
KEEP="${UAT_KEEP_CASES:-5}"
FILES=(tests/uat docker/Dockerfile.uat)

note() { echo "uat_cases: $*" >&2; }
git_() { git -C "$SELF_REPO" "$@"; }
have() { git_ cat-file -e "$1^{commit}" 2>/dev/null; }
fetch() {                                    # quiet, bounded where timeout(1) exists; never fatal
  if command -v timeout >/dev/null 2>&1; then timeout 300 git -C "$SELF_REPO" fetch -q origin "$@" 2>/dev/null
  else git -C "$SELF_REPO" fetch -q origin "$@" 2>/dev/null; fi
}

deployed() {                                 # commit, branch, release, record of the newest applied.json; nothing if none
  python3 - "$OPERATORS" <<'PY'
import glob, json, os, re, sys
best = None
for f in glob.glob(os.path.join(sys.argv[1], "*", "applied.json")):
    try:
        m = json.load(open(f))
        t = os.stat(f).st_mtime
    except Exception:
        continue
    c = m.get("commit") if isinstance(m, dict) else None
    if isinstance(c, str) and re.fullmatch(r"[0-9a-f]{40}", c) and (best is None or t > best[0]):
        best = (t, c, str(m.get("branch") or "-"), str(m.get("release") or "-"), f)
if best:
    print("\t".join(best[1:]))
PY
}

export_at() {                                # $CASES/<commit>/ with the runner's files; reused when already there
  local commit=$1 dir="$CASES/$1" tmp
  if [ -f "$dir/.uat-commit" ]; then touch "$dir"; return 0; fi
  tmp=$(mktemp -d "$CASES/.tmp.XXXXXX")
  if ! git_ archive --format=tar "$commit" -- "${FILES[@]}" | tar -x -C "$tmp"; then
    rm -rf "$tmp"; return 1
  fi
  echo "$commit" > "$tmp/.uat-commit"
  chmod 755 "$tmp"
  rm -rf "$dir"; mv "$tmp" "$dir"
}

prune() {
  ls -1td "$CASES"/*/ 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm -rf --
}

mkdir -p "$CASES"
commit="" branch="" release="" record="" from=""
IFS=$'\t' read -r commit branch release record < <(deployed) || true

if [ -n "$commit" ]; then
  from="release $release ($branch), $record"
  if [ ! -f "$CASES/$commit/.uat-commit" ] && ! have "$commit"; then
    [ "$branch" != "-" ] && fetch "refs/heads/$branch" || true
    have "$commit" || fetch "$commit" || true
  fi
  if [ ! -f "$CASES/$commit/.uat-commit" ] && ! have "$commit"; then
    note "the deployed commit ${commit:0:12} ($from) is not on origin: using origin/main"
    commit=""
  fi
fi
if [ -z "$commit" ]; then
  if fetch refs/heads/main; then
    commit=$(git_ rev-parse FETCH_HEAD)
    from="${from:+origin/main in place of $from}"; from="${from:-origin/main (no deploy record)}"
  fi
fi

if [ -n "$commit" ] && export_at "$commit"; then
  prune
  echo "$CASES/$commit $commit $from"
  exit 0
fi

last=$(ls -1td "$CASES"/*/ 2>/dev/null | head -n 1 || true)
if [ -n "$last" ] && [ -f "$last/.uat-commit" ]; then
  last=${last%/}
  note "could not export the cases (no network?): using the newest earlier export"
  echo "$last $(cat "$last/.uat-commit") an earlier export, STALE: wanted ${commit:-origin/main}"
  exit 0
fi
note "no UAT cases to run: no export could be made and none is left from before"
exit 1
