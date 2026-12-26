#!/bin/bash
# attach_local.sh attach|detach|status: put the private server where this machine's agent command lines can start
# it, and register it with each one that is installed (Claude Code, Codex, Grok).
#
# Serves INIT-2026-0034 spec v0.1 section 8 step 1 ("served as skills to Claude Code and Codex on the owner's Mac")
# and section 5 point 2: the caller name is fixed here, per command line, and no model can change it.
#
# Guarantees: `attach` installs the files of the commit this script is run from into a folder of their own, so a
# later change in a working copy is not served until `attach` is run again. A release folder is served only after
# it has been checked against that commit, file by file, whether it was just made or was already there. A new
# release is built under a temporary name and appears under its own name in one step, so an interrupted install
# leaves no folder a later `attach` would take for a release. `attach` replaces an earlier registration of the same
# name and touches no other server an agent has. `detach` removes the three registrations only.
# Refuses: to install from a working copy whose server files differ from the commit (what is served must be a
# commit a reviewer can name); and to serve a release folder that does not hold the commit exactly. That refusal
# comes before any registration is touched, so the agents keep the server they had.
# Must not be assumed: that a registered agent uses the tools unprompted, or that the caller name is verified.
# Neither `attach` nor `detach` ever removes the record of calls or an installed release. A folder left by an
# interrupted install (`.incoming-*`, counted by `status`) is not a release and may be deleted by hand.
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

verify_release() {  # $1 = a folder. Succeeds only if it holds the files of $COMMIT under $PATHS, and nothing else.
  # Guarantees: every file is compared with the commit by content; an extra file, an extra folder, a missing file
  # or a link fails the check. Compared without filters: if the repository ever gains an attribute that makes an
  # archive differ from the committed bytes, this fails loudly instead of serving text nobody reviewed.
  # Must not be assumed: that it checks permissions. A reused release is made read-only again by the caller.
  "$PYTHON" - "$REPO" "$COMMIT" "$1" "${PATHS[@]}" <<'PY'
import os, subprocess, sys
repo, commit, folder, *paths = sys.argv[1:]
listed = subprocess.run(['git', '-C', repo, 'ls-tree', '-r', '-z', commit, '--', *paths],
                        capture_output=True, check=True).stdout
want = {}
for entry in filter(None, listed.split(b'\0')):
    meta, name = entry.split(b'\t', 1)
    mode, kind, blob = meta.split()
    if kind != b'blob' or mode not in (b'100644', b'100755'):
        sys.exit(1)                       # a link or a submodule is never part of a release
    want[os.fsdecode(name)] = blob.decode()
folders = set()                           # every folder the commit's files need, and no other
for name in want:
    while '/' in name:
        name = name.rsplit('/', 1)[0]
        folders.add(name)
if not want or os.path.islink(folder) or not os.path.isdir(folder):
    sys.exit(1)
have = []
for top, dirs, files in os.walk(folder):
    for name in dirs + files:
        path = os.path.normpath(os.path.join(os.path.relpath(top, folder), name))
        if os.path.islink(os.path.join(top, name)):
            sys.exit(1)
        if name in dirs:
            if path not in folders:
                sys.exit(1)
        else:
            have.append(path)
if sorted(have) != sorted(want):
    sys.exit(1)
hashed = subprocess.run(['git', '-C', repo, 'hash-object', '--no-filters', '--stdin-paths'], capture_output=True,
                        check=True, input='\n'.join(os.path.join(folder, name) for name in have).encode()).stdout
sys.exit(0 if hashed.decode().split() == [want[name] for name in have] else 1)
PY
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
  if [ -e "$RELEASE" ] || [ -L "$RELEASE" ]; then
    # A folder of this name is not proof of a release: an install interrupted under an earlier version of this
    # script left a partial folder here. Check it before the registrations are touched, so a refusal changes
    # nothing.
    verify_release "$RELEASE" || {
      echo "$RELEASE does not hold commit $COMMIT exactly (an interrupted or altered install)."
      echo "Nothing was changed and the registrations are as they were. Move that folder aside, then attach again."
      exit 1
    }
    chmod -R a-w "$RELEASE"
  else
    INCOMING="$(mktemp -d "$HOME_DIR/releases/.incoming-$COMMIT.XXXXXX")"
    # Covers a failed step. It cannot cover a kill; that leaves an .incoming folder, which is never served.
    trap 'chmod -R u+w "$INCOMING" 2>/dev/null; rm -rf "$INCOMING"' EXIT
    chmod 0755 "$INCOMING"
    git -C "$REPO" archive "$COMMIT" "${PATHS[@]}" | tar -x -C "$INCOMING"
    verify_release "$INCOMING" || { echo "the extracted files do not match commit $COMMIT; nothing was installed"; exit 1; }
    chmod -R a-w "$INCOMING"   # a served release is not edited in place; a change is a new commit and a new folder
    # One rename, so the release name never points at a partial folder. os.rename and not mv: if another attach
    # published the same commit first, mv would nest this folder inside that one; os.rename fails and we stop.
    # The top folder stays writable for the rename (macOS refuses to rename a folder its owner cannot write) and
    # is closed straight after. A kill between the two is mended by the next attach, which closes a reused release.
    chmod u+w "$INCOMING"
    "$PYTHON" -c 'import os, sys; os.rename(sys.argv[1], sys.argv[2])' "$INCOMING" "$RELEASE"
    trap - EXIT
    chmod a-w "$RELEASE"
  fi
  detach
  # The start command names the release folder itself. It must not depend on PYTHONPATH or on the folder an agent
  # happens to start in: one desktop client was seen to start servers without the registered environment, and the
  # server then failed with "No module named services.private_server".
  # The folder is passed as an argument and never written into the Python text: a home folder with an apostrophe
  # in its name would otherwise end the string early, and the server would not start.
  LAUNCH='import sys; sys.path.insert(0, sys.argv.pop(1)); from services.private_server.__main__ import main; raise SystemExit(main())'
  claude_json() {  # the whole registration for Claude Code, from a JSON writer, so that no path can break it
    "$PYTHON" -c 'import json, sys; print(json.dumps({"command": sys.argv[1], "args": sys.argv[2:]}))' "$PYTHON" \
      -B -c "$LAUNCH" "$RELEASE" --processes "$RELEASE/processes" --caller claude-code --record "$RECORD"
  }
  if have claude; then
    claude mcp add-json --scope user "$NAME" "$(claude_json)" >/dev/null
    echo "Claude Code: registered (user scope)"
  fi
  if have codex; then
    codex mcp add "$NAME" -- "$PYTHON" -B -c "$LAUNCH" "$RELEASE" \
      --processes "$RELEASE/processes" --caller codex --record "$RECORD" >/dev/null
    echo "Codex: registered"
  fi
  if have grok; then
    grok mcp add -s user "$NAME" "$PYTHON" -- -B -c "$LAUNCH" "$RELEASE" \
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
  # ls hides these by their leading dot, so without this line an interrupted install would be invisible.
  echo "unfinished installs (never served, safe to delete): $(find "$HOME_DIR/releases" -maxdepth 1 -name '.incoming-*' 2>/dev/null | wc -l | tr -d ' ')"
  echo "record lines: $( [ -f "$RECORD" ] && wc -l < "$RECORD" | tr -d ' ' || echo 0 )"
  if have claude; then claude mcp get "$NAME" 2>/dev/null | grep -E 'Scope|Status|Args' || echo "Claude Code: not registered"; fi
  if have codex; then codex mcp get "$NAME" 2>/dev/null | grep -E 'enabled|args' || echo "Codex: not registered"; fi
  if have grok; then grok mcp list 2>/dev/null < /dev/null | grep "$NAME" || echo "Grok: not registered"; fi
  ;;
*)
  echo "usage: attach_local.sh attach|detach|status"; exit 2
  ;;
esac
