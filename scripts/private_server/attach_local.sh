#!/bin/bash
# attach_local.sh attach|detach|status: put the private server where this machine's agent command lines can start
# it, and register it with each one that is installed (Claude Code, Codex, Grok).
#
# Serves INIT-2026-0034 spec v0.1 section 8 step 1 ("served as skills to Claude Code and Codex on the owner's Mac")
# and section 5 point 2: the caller name is fixed here, per command line, and no model can change it.
#
# Guarantees: `attach` installs the files of the commit this script is run from into a folder of their own, so a
# later change in a working copy is not served until `attach` is run again; it replaces an earlier registration
# of the same name and touches no other server an agent has. `detach` removes the three registrations only.
# Refuses: to install from a working copy whose server files differ from the commit (what is served must be a
# commit a reviewer can name).
# Must not be assumed: that a registered agent uses the tools unprompted, or that the caller name is verified.
# Neither `attach` nor `detach` ever removes the record of calls or an installed release.
set -euo pipefail

ACTION="${1:-status}"
NAME=minimoi
HOME_DIR="${MINIMOI_PRIVATE_SERVER_HOME:-$HOME/minimoi-runtime/private-server}"
RECORD="$HOME_DIR/record/calls.jsonl"
REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
PATHS=(services/__init__.py services/private_server processes)

have() { command -v "$1" >/dev/null 2>&1; }

detach() {
  # A missing registration is not an error: detach must be safe to run twice.
  if have claude; then claude mcp remove --scope user "$NAME" >/dev/null 2>&1 || true; fi
  if have codex; then codex mcp remove "$NAME" >/dev/null 2>&1 || true; fi
  if have grok; then grok mcp remove -s user "$NAME" >/dev/null 2>&1 < /dev/null || true; fi
}

case "$ACTION" in
attach)
  git -C "$REPO" diff --quiet HEAD -- "${PATHS[@]}" || { echo "server files differ from the commit; commit first"; exit 1; }
  COMMIT="$(git -C "$REPO" rev-parse --short=9 HEAD)"
  RELEASE="$HOME_DIR/releases/$COMMIT"
  PYTHON="$(command -v python3)"
  # The record folder is private to this account: the record itself refuses a file others can read.
  mkdir -p "$HOME_DIR/releases" "$HOME_DIR/record"
  chmod 0700 "$HOME_DIR/record"
  if [ ! -d "$RELEASE" ]; then
    mkdir "$RELEASE"
    git -C "$REPO" archive "$COMMIT" "${PATHS[@]}" | tar -x -C "$RELEASE"
    chmod -R a-w "$RELEASE"   # a served release is not edited in place; a change is a new commit and a new folder
  fi
  detach
  # The start command names the release folder itself. It must not depend on PYTHONPATH or on the folder an agent
  # happens to start in: one desktop client was seen to start servers without the registered environment, and the
  # server then failed with "No module named services.private_server".
  LAUNCH="import sys; sys.path.insert(0, '$RELEASE'); from services.private_server.__main__ import main; raise SystemExit(main())"
  start() {  # the start command's arguments for one caller, as a JSON list
    "$PYTHON" -c 'import json,sys; print(json.dumps(sys.argv[1:]))' -B -c "$LAUNCH" \
      --processes "$RELEASE/processes" --caller "$1" --record "$RECORD"
  }
  if have claude; then
    claude mcp add-json --scope user "$NAME" \
      "{\"command\":\"$PYTHON\",\"args\":$(start claude-code)}" >/dev/null
    echo "Claude Code: registered (user scope)"
  fi
  if have codex; then
    codex mcp add "$NAME" -- "$PYTHON" -B -c "$LAUNCH" \
      --processes "$RELEASE/processes" --caller codex --record "$RECORD" >/dev/null
    echo "Codex: registered"
  fi
  if have grok; then
    grok mcp add -s user "$NAME" "$PYTHON" -- -B -c "$LAUNCH" \
      --processes "$RELEASE/processes" --caller grok --record "$RECORD" >/dev/null < /dev/null
    echo "Grok: registered (user scope)"
  fi
  echo "serving commit $COMMIT from $RELEASE"
  echo "record of calls: $RECORD"
  ;;
detach)
  detach
  echo "registrations removed. Kept: the record and the releases under $HOME_DIR"
  ;;
status)
  echo "releases: $(ls "$HOME_DIR/releases" 2>/dev/null | tr '\n' ' ')"
  echo "record lines: $( [ -f "$RECORD" ] && wc -l < "$RECORD" | tr -d ' ' || echo 0 )"
  if have claude; then claude mcp get "$NAME" 2>/dev/null | grep -E 'Scope|Status|Args' || echo "Claude Code: not registered"; fi
  if have codex; then codex mcp get "$NAME" 2>/dev/null | grep -E 'enabled|args' || echo "Codex: not registered"; fi
  if have grok; then grok mcp list 2>/dev/null < /dev/null | grep "$NAME" || echo "Grok: not registered"; fi
  ;;
*)
  echo "usage: attach_local.sh attach|detach|status"; exit 2
  ;;
esac
