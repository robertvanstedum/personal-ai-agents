#!/bin/bash
# Turns on Grok for staging's work threads on the owner's Mac (owner approved, 16 Dec 2026).
# Installs: a ledger of Grok's own, a copy of the code, the ai.minimoi.grok-responder.dev job, and points the Dev sync
# at a copy of the sync script that routes Grok to that ledger. Production's sync and ledger are not touched.
# Undo: launchctl bootout both jobs' labels, restore the saved Dev sync plist, delete the grok job's plist.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
BASE="$HOME/minimoi-runtime/grok-dev"
APP="$BASE/app"
LEDGER="$BASE/ledger"
DEV="$HOME/.minimoi/supervision-dev"
AGENTS="$HOME/Library/LaunchAgents"
SYNC="$AGENTS/ai.minimoi.supervision-sync.dev.plist"
LABEL="ai.minimoi.grok-responder.dev"
PLIST="$AGENTS/$LABEL.plist"
[ -x "$HOME/.grok/bin/grok" ] || { echo "no Grok CLI"; exit 1; }
[ -f "$SYNC" ] || { echo "the Dev sync is not installed"; exit 1; }

umask 077
mkdir -p "$APP/core/agent_requests" "$APP/scripts/mc_host" "$LEDGER/pending" "$LEDGER/requests" "$DEV/bin"
: > "$LEDGER/.dev-grok-only"
cp "$REPO/core/__init__.py" "$REPO/core/unchanged_files.py" "$APP/core/"
cp "$REPO/core/agent_requests/"*.py "$APP/core/agent_requests/"
cp "$REPO/scripts/mc_host/grok_responder.py" "$APP/scripts/mc_host/"
cp "$REPO/scripts/mc_host/supervision_sync.py" "$DEV/bin/supervision_sync.py"

cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>-I</string><string>$APP/scripts/mc_host/grok_responder.py</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>MINIMOI_GROK_LEDGER</key><string>$LEDGER</string>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$BASE/grok.log</string>
  <key>StandardErrorPath</key><string>$BASE/grok.log</string>
</dict></plist>
PL
plutil -lint "$PLIST" >/dev/null

[ -e "$DEV/$(basename "$SYNC").before-grok" ] || cp -p "$SYNC" "$DEV/$(basename "$SYNC").before-grok"
plutil -replace ProgramArguments.2 -string "$DEV/bin/supervision_sync.py" "$SYNC"
plutil -replace EnvironmentVariables.MINIMOI_DEV_GROK_LEDGER -string "$LEDGER" "$SYNC"
plutil -replace StartInterval -integer 10 "$SYNC"     # the server allows 30 requests a minute; a run makes up to four
plutil -lint "$SYNC" >/dev/null

U=$(id -u)
launchctl bootout "gui/$U/$LABEL" 2>/dev/null || true
launchctl bootout "gui/$U/ai.minimoi.supervision-sync.dev"
sleep 2
launchctl bootstrap "gui/$U" "$SYNC"
launchctl bootstrap "gui/$U" "$PLIST"
echo "installed $LABEL (ledger $LEDGER; log $BASE/grok.log)"
