#!/bin/sh
# Install the commit-msg hook that adds "Work-Thread: T-xxxxxxxx" (thread_commit_trailer.py; specs/mm13-path2.md section 2).
#   sh scripts/agents/install_thread_trailer.sh [--remove] [REPOSITORY]     default: the repository this script is in
# One install covers every worktree of the repository: they share one hooks folder. Installed by copy, because worktrees
# come and go; re-run after a change to thread_commit_trailer.py. A commit-msg hook that is not ours is never replaced.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
remove=0
if [ "${1:-}" = "--remove" ]; then remove=1; shift; fi
repo="${1:-$here}"
hooks="$(git -C "$repo" rev-parse --path-format=absolute --git-path hooks)"
hook="$hooks/commit-msg"
script="$hooks/minimoi-thread-trailer.py"
if [ -e "$hook" ] || [ -L "$hook" ]; then
  if ! grep -q "minimoi-thread-trailer" "$hook"; then
    echo "not changed: $hook is another program's hook" >&2
    exit 1
  fi
fi
if [ "$remove" = 1 ]; then
  rm -f "$hook" "$script"
  echo "removed: $hook"
  exit 0
fi
mkdir -p "$hooks"
install -m 0644 "$here/thread_commit_trailer.py" "$script"
tmp="$hook.new.$$"
cat > "$tmp" <<'HOOK'
#!/bin/sh
# minimoi-thread-trailer: installed by scripts/agents/install_thread_trailer.sh. It never fails a commit.
python3 -I "$(dirname "$0")/minimoi-thread-trailer.py" commit-msg "$1" >/dev/null 2>&1
exit 0
HOOK
chmod 0755 "$tmp"
mv -f "$tmp" "$hook"
echo "installed: $hook"
