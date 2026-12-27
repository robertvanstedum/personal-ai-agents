#!/bin/bash
# Install or remove the workstation job that publishes the owner's approved working folders (issue 977).
# Usage: install | remove | status      Runbook: docs/runbooks/working_files.md
# It runs scripts/operations/working_files_publish.py once a minute while the workstation is awake. The job does
# nothing until the owner's manifest exists at ~/minimoi-runtime/working-files/manifest.json.
set -euo pipefail
LABEL=ai.minimoi.working-files-publish
HOME_WF="$HOME/minimoi-runtime/working-files"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/working_files_publish.py"

case "${1:-}" in
  install)
    mkdir -p "$HOME_WF" "$HOME/Library/LaunchAgents"
    # A copy outside the checkout, so the job does not depend on which branch the checkout is on.
    cp "$SRC" "$HOME_WF/.publish.py.tmp" && chmod 0755 "$HOME_WF/.publish.py.tmp" && mv -f "$HOME_WF/.publish.py.tmp" "$HOME_WF/working_files_publish.py"
    cat > "$PLIST" <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>$HOME_WF/working_files_publish.py</string></array>
  <key>StartInterval</key><integer>60</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$HOME_WF/publish.log</string>
  <key>StandardErrorPath</key><string>$HOME_WF/publish.log</string>
  <key>ProcessType</key><string>Background</string>
</dict></plist>
PLIST_END
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    echo "installed $LABEL (manifest: $HOME_WF/manifest.json)" ;;
  remove)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "removed $LABEL; the manifest, the log and the published copies are left in place" ;;
  status)
    launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null | grep -E "state|last exit" || echo "not loaded"
    cat "$HOME_WF/status.json" 2>/dev/null || echo "no run recorded" ;;
  *) echo "usage: $0 install | remove | status" >&2; exit 2 ;;
esac
