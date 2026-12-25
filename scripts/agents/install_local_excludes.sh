#!/bin/sh
# Put the private-material ignore rules into this repository's shared exclude file, so they hold at once in every
# worktree on this machine, whatever branch it was cut from (the same rules are in .gitignore from MiniMoi 1.3).
# Run once per clone:  sh scripts/agents/install_local_excludes.sh      Remove:  ... --remove
set -eu
common=$(git rev-parse --git-common-dir)
file="$common/info/exclude"
mark="# minimoi: private material stays out (install_local_excludes.sh)"
mkdir -p "$common/info"; touch "$file"
tmp=$(mktemp); awk -v m="$mark" '$0==m{skip=4} skip>0{skip--; next} {print}' "$file" > "$tmp"
if [ "${1:-}" != "--remove" ]; then
  printf '%s\n/planning-studio/**\n/data/guild/agent_requests/\n/data/handoffs/\n' "$mark" >> "$tmp"
fi
cat "$tmp" > "$file"; rm -f "$tmp"
echo "excludes $( [ "${1:-}" = "--remove" ] && echo removed || echo installed ) in $file"
