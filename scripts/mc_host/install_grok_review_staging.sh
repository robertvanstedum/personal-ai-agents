#!/bin/bash
# install_grok_review_staging.sh [--check | --remove]
#
# Switches on Grok's read-only reviews (specs/grok-review-route.md) on the staging Mac's Grok Build connection
# (ai.minimoi.connection.grok-build). The owner approved this for staging on 1 January 2027; production is not touched.
#
# What it changes, and nothing else:
#   ~/minimoi-staging/agent-code-grok-review-<commit>/   a copy of core/, scripts/ and utils/ at this checkout's commit
#   ~/minimoi-staging/review-scratch/                    the folder review exports are made in (emptied after each run)
#   the connection's launch file                         runs the copy above, with --review-checkout and --review-scratch
# The launch file as it was is kept in ~/minimoi-staging/backups/. The standing Grok Build session keeps its session,
# its folder and its own permissions: this script does not tighten or loosen it.
#
#   --check    says what it would do and changes nothing
#   --remove   puts the saved launch file back and restarts the connection (the code copy stays; it is unused)
#
# The standing session's own program file (core/agent_requests/grok_build_session.py) is carried over from the installed
# copy when it differs from this commit's: the installed connection runs a version of that one file that is another
# lane's work and is not on main, and this change must leave the standing session exactly as it is. The script says so
# when it does.
#
# It runs only while the connection is idle, because the restart ends whatever the standing session is doing.
# Committed files only: the copy is made from HEAD, and the script refuses when the files it copies differ from HEAD.
set -euo pipefail
mode=install
case "${1:-}" in "") ;; --check) mode=check ;; --remove) mode=remove ;; *) echo "usage: install_grok_review_staging.sh [--check | --remove]"; exit 2 ;; esac

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
LABEL=ai.minimoi.connection.grok-build
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
STAGING="$HOME/minimoi-staging"
LEDGER="$STAGING/data/guild/agent_requests"
BACKUPS="$STAGING/backups"
SAVED="$BACKUPS/$LABEL.plist.before-grok-review"
SCRATCH="$STAGING/review-scratch"
CHECKOUT="$HOME/Projects/personal-ai-agents"          # only read: commits are looked up in its git data, nothing is checked out
U=$(id -u)

[ -f "$PLIST" ] || { echo "the Grok Build connection is not installed on this Mac"; exit 1; }

idle() {
  /usr/bin/python3 - "$LEDGER/connection/grok-build/status.json" <<'PY'
import json, sys
try:
    state = json.load(open(sys.argv[1])).get("state")
except (OSError, ValueError):
    state = "unknown"
print(state)
sys.exit(0 if state in ("idle", "offline") else 1)
PY
}

restart() {
  launchctl bootout "gui/$U/$LABEL" 2>/dev/null || true
  sleep 2
  launchctl bootstrap "gui/$U" "$PLIST"
}

if [ "$mode" = remove ]; then
  [ -f "$SAVED" ] || { echo "no saved launch file: nothing to put back"; exit 1; }
  state=$(idle) || { echo "the connection is $state, not idle: try again when it is free"; exit 1; }
  cp -p "$SAVED" "$PLIST"
  plutil -lint "$PLIST" >/dev/null
  restart
  echo "put back the launch file from before reviews; the connection was restarted"
  exit 0
fi

COMMIT=$(git -C "$REPO" rev-parse HEAD)
[ -z "$(git -C "$REPO" status --porcelain -- core scripts utils)" ] || { echo "core/, scripts/ or utils/ differ from HEAD: commit first"; exit 1; }
CODE="$STAGING/agent-code-grok-review-${COMMIT:0:9}"
echo "commit        $COMMIT"
echo "code copy     $CODE"
echo "scratch       $SCRATCH"
echo "launch file   $PLIST (saved to $SAVED)"
state=$(idle) || { echo "the connection is $state, not idle: try again when it is free"; exit 1; }
[ "$mode" = check ] && { echo "check only: nothing was changed"; exit 0; }

umask 077
mkdir -p "$BACKUPS" "$SCRATCH"
if [ ! -d "$CODE" ]; then
  mkdir "$CODE.tmp.$$"
  git -C "$REPO" archive "$COMMIT" core scripts utils | tar -x -C "$CODE.tmp.$$"
  SESSION_FILE=core/agent_requests/grok_build_session.py
  INSTALLED="$(/usr/bin/python3 -c 'import plistlib,sys,os; print(os.path.dirname(os.path.dirname(plistlib.load(open(sys.argv[1],"rb"))["ProgramArguments"][1])))' "$PLIST")"
  if [ -f "$INSTALLED/$SESSION_FILE" ] && ! cmp -s "$INSTALLED/$SESSION_FILE" "$CODE.tmp.$$/$SESSION_FILE"; then
    cp -p "$INSTALLED/$SESSION_FILE" "$CODE.tmp.$$/$SESSION_FILE"
    echo "kept the installed $SESSION_FILE (it differs from this commit's): the standing session is unchanged"
  fi
  mv "$CODE.tmp.$$" "$CODE"
fi
[ -e "$SAVED" ] || cp -p "$PLIST" "$SAVED"           # the first install's launch file is the one to go back to
/usr/bin/python3 - "$PLIST" "$CODE/scripts/agent_connection.py" "$CHECKOUT" "$SCRATCH" <<'PY'
import plistlib, sys
path, script, checkout, scratch = sys.argv[1:]
with open(path, "rb") as fh:
    doc = plistlib.load(fh)
args = doc["ProgramArguments"]
if not args[1].endswith("/scripts/agent_connection.py") or args[-2:] != ["run", "--start"] or "grok-build-session" not in args:
    sys.exit("the launch file is not the Grok Build connection this script knows; nothing was changed")
for name in ("--review-checkout", "--review-scratch"):      # a second install replaces the options, it does not add them twice
    while name in args:
        i = args.index(name)
        del args[i:i + 2]
args[1] = script
args[-2:-2] = ["--review-checkout", checkout, "--review-scratch", scratch]
with open(path, "wb") as fh:
    plistlib.dump(doc, fh)
PY
plutil -lint "$PLIST" >/dev/null
restart
echo "installed: reviews are on for $LABEL. Undo with: bash scripts/mc_host/install_grok_review_staging.sh --remove"
