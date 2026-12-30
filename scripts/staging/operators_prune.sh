#!/bin/bash
# operators_prune.sh — free the staging disk: remove old git checkouts of the source from the per-deploy folders under
# $STAGING_ROOT/operators. The folder itself, its logs and its records always stay.
#
#   STAGING_ROOT=/opt/minimoi-staging scripts/staging/operators_prune.sh            # dry run: lists, removes nothing
#   STAGING_ROOT=/opt/minimoi-staging scripts/staging/operators_prune.sh --apply    # removes what the dry run listed
#
# Options:
#   --older-than-days N   only folders in which nothing changed for N days (default 2)
#   --keep NAME           never touch this operator folder; repeatable
#   --only GLOB           only operator folders whose name matches, for example --only 'p1-*' (quote it)
#   --with-edited         also remove a checkout whose tracked files were edited and never committed
#
# Removed: a real subfolder named src, src2, src-fix, src_r2 and so on that is a git checkout (it has .git). For each one a
# line "commit=<short sha> removed <UTC time>" is added to SOURCE_REMOVED in the operator folder, so the source can be
# fetched again by its commit.
#
# Kept: a folder in use. That is one with a container's mount source or Compose file inside it (stopped containers too: they
# are the rollback), one named in state/*.release, and one that holds the pinned release. Also kept: a checkout that other
# git worktrees depend on, and one whose commit cannot be read.
# A checkout with edited tracked files is kept unless --with-edited is given: its commit alone would not restore it.
#
# Not checked: systemd units, cron lines and open shells. Name such a folder with --keep.
#
# With --apply, exits 1 and removes nothing when Docker cannot be asked what is in use. Exits 1 if any removal failed.

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
require_absolute_root

APPLY=0; DAYS=2; ONLY='*'; KEEP=(); EDITED=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --with-edited) EDITED=1; shift ;;
    --older-than-days) [[ "${2:-}" =~ ^[0-9]{1,5}$ ]] || die "--older-than-days needs a whole number"; DAYS=$((10#$2)); shift 2 ;;
    --keep) [[ -n "${2:-}" ]] || die "--keep needs a folder name"; KEEP+=("$2"); shift 2 ;;
    --only) [[ -n "${2:-}" ]] || die "--only needs a pattern"; ONLY="$2"; shift 2 ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) die "unknown option '$1' (see --help)" ;;
  esac
done

[[ -d "$STAGING_ROOT/operators" ]] || die "no folder $STAGING_ROOT/operators"
OPERATORS="$(realpath "$STAGING_ROOT")/operators"
# A symlinked operators folder would move every delete below somewhere else.
[[ "$(realpath "$STAGING_ROOT/operators")" == "$OPERATORS" ]] || die "$STAGING_ROOT/operators leads outside $STAGING_ROOT; nothing removed"

resolved() { realpath "$1" 2>/dev/null || printf '%s\n' "$1"; }

# Every host path a container uses, one per line. Fails if Docker cannot answer for all of them.
container_paths() {
  local ids
  ids=$(docker ps -aq --no-trunc) || return 1
  [[ -n "$ids" ]] || return 0
  # shellcheck disable=SC2086  # container ids, one word each
  docker inspect --format '{{range .Mounts}}{{println .Source}}{{end}}{{println (index .Config.Labels "com.docker.compose.project.working_dir")}}{{println (index .Config.Labels "com.docker.compose.project.config_files")}}' $ids \
    | tr ',' '\n'
}

USED=""
if raw=$(container_paths 2>/dev/null); then
  while IFS= read -r path; do
    [[ "$path" == /* ]] || continue
    USED+="$path"$'\n'"$(resolved "$path")"$'\n'
  done <<< "$raw"
elif [[ "$APPLY" == 1 ]]; then
  die "Docker could not say what is in use; nothing removed"
else
  note "WARNING: Docker could not say what is in use, so folders in use may be listed; --apply would refuse"
fi
# The pinned releases, and the checkout this script runs from.
for path in "$RELEASE_DIR" "$STAGING_PORTAL_RELEASE_DIR" "$STAGING_SCRIPTS_DIR"; do USED+="$path"$'\n'"$(resolved "$path")"$'\n'; done

# in_use FOLDER: prints why it must stay; fails when nothing uses it.
in_use() {
  local path file word name
  while IFS= read -r path; do
    [[ "$path/" != "$1/"* && "$path/" != "$STAGING_ROOT/operators/${1##*/}/"* ]] || { echo "in use: $path"; return 0; }
  done <<< "$USED"
  name="${1##*/}"
  for file in "$STAGING_ROOT"/state/*.release; do
    [[ -f "$file" ]] || continue
    while IFS= read -r word || [[ -n "$word" ]]; do
      [[ "/$word/" != *"/$name/"* ]] || { echo "in use: named in state/${file##*/}"; return 0; }
    done < "$file"
  done
  return 1
}

# .git is named outright, so git never climbs to a repository above a damaged checkout. The other two settings keep this
# read-only: no index refresh (it would make the folder look new) and no program from the checkout's own config.
checkout_git() { GIT_OPTIONAL_LOCKS=0 git -c core.fsmonitor=false --git-dir="$1/.git" --work-tree="$1" "${@:2}"; }

RM=(rm -rf)
! rm --version >/dev/null 2>&1 || RM+=(--one-file-system)      # GNU only: never crosses into something mounted inside

total_kb=0; count=0; failed=0
shopt -s nullglob
for folder in "$OPERATORS"/*; do
  name="${folder##*/}"
  # shellcheck disable=SC2053  # --only is a pattern on purpose
  [[ -d "$folder" && ! -L "$folder" && "$name" == $ONLY ]] || continue
  checkouts=()
  for sub in "$folder"/src*; do
    base="${sub##*/}"
    [[ "$base" == src || "$base" == src[-_0-9a-zA-Z]* ]] || continue
    [[ -d "$sub" && ! -L "$sub" && -e "$sub/.git" ]] || continue
    checkouts+=("$sub")
  done
  [[ ${#checkouts[@]} -gt 0 ]] || continue

  why=""
  for kept in ${KEEP[@]+"${KEEP[@]}"}; do [[ "$kept" != "$name" ]] || why="--keep"; done
  [[ -n "$why" ]] || why=$(in_use "$folder") || why=""
  if [[ -z "$why" && "$DAYS" -gt 0 ]]; then      # 0 means any age; find reads "-0" differently on the Mac and on Linux
    recent=$(find "$folder" -mmin "-$((DAYS * 1440))" -print -quit 2>/dev/null) || why="its age could not be read"
    [[ -z "$recent" ]] || why="changed in the last $DAYS days"
  fi
  if [[ -n "$why" ]]; then note "keep    $name ($why)"; continue; fi

  for sub in "${checkouts[@]}"; do
    label="$name/${sub##*/}"
    if [[ -d "$sub/.git/worktrees" && -n "$(ls -A "$sub/.git/worktrees")" ]]; then
      note "keep    $label (other git worktrees depend on it)"; continue
    fi
    commit=$(checkout_git "$sub" rev-parse --short=9 HEAD 2>/dev/null) || { note "keep    $label (its commit could not be read)"; continue; }
    edits=$(checkout_git "$sub" status --porcelain --untracked-files=no 2>/dev/null | wc -l | tr -d ' ') || edits="unknown"
    kb=$(du -sk "$sub" 2>/dev/null | awk '{print $1}') || kb=0
    detail="commit=$commit, $((kb / 1024)) MB"
    if [[ "$edits" != 0 ]]; then
      # Edited tracked files exist nowhere else: the commit alone would not bring them back.
      if [[ "$EDITED" != 1 ]]; then note "keep    $label (edited tracked files: $edits; --with-edited removes it too)"; continue; fi
      detail="$detail, edited tracked files: $edits"
    fi
    if [[ "$APPLY" == 1 ]]; then
      marker="$folder/SOURCE_REMOVED"
      # Looked at again here, because the listing above took time: still the same real folder, and a marker that is a file.
      if [[ -L "$sub" || "$(resolved "$sub")" != "$OPERATORS/$label" || -L "$marker" ]] || ! touch "$marker" 2>/dev/null; then
        note "FAILED  $label (it or its SOURCE_REMOVED record is not a plain path); not removed"; failed=1; continue
      fi
      if ! "${RM[@]}" -- "$sub" || [[ -e "$sub" ]]; then
        note "FAILED  $label (could not be removed completely)"; failed=1; continue
      fi
      echo "commit=$commit removed $(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$marker"
      note "removed $label ($detail)"
    else
      note "would remove $label ($detail)"
    fi
    total_kb=$((total_kb + kb)); count=$((count + 1))
  done
done

if [[ "$APPLY" == 1 ]]; then
  note "total: removed $count checkouts, $((total_kb / 1024)) MB"
else
  note "total: would remove $count checkouts, $((total_kb / 1024)) MB. Dry run: nothing was removed; add --apply"
fi
exit "$failed"
