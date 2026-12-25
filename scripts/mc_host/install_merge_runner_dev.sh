#!/bin/bash
# Turns on the merge runner for staging on this Mac: a background job that merges, with this Mac's GitHub sign-in, only
# what the owner approved on a staging work thread, and never into main. `--remove` turns it off.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$HOME/minimoi-runtime/merge-runner-dev"
LABEL=ai.minimoi.merge-runner.dev
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [[ "${1:-}" == "--remove" ]]; then
  launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
  rm -f "$PLIST"
  echo "removed $LABEL"
  exit 0
fi
GH="$(command -v gh)"
"$GH" auth status >/dev/null 2>&1 || { echo "gh is not signed in"; exit 1; }
security find-generic-password -s minimoi_supervision -a sync_token_dev >/dev/null 2>&1 \
  || { echo "install the Dev sync first (install_supervision_sync_dev.sh)"; exit 1; }
install -d -m 0700 "$ROOT" "$ROOT/app"
install -m 0755 "$HERE/merge_runner.py" "$ROOT/app/merge_runner.py"
cat > "$PLIST" <<EOF2
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>-I</string><string>$ROOT/app/merge_runner.py</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>MINIMOI_MERGE_RUNNER_DIR</key><string>$ROOT</string>
    <key>MINIMOI_GH</key><string>$GH</string>
    <key>HOME</key><string>$HOME</string>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin</string>
  </dict>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$ROOT/runner.log</string>
  <key>StandardErrorPath</key><string>$ROOT/runner.log</string>
</dict></plist>
EOF2
plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed $LABEL (log $ROOT/runner.log)"
