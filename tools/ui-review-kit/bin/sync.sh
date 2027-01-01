#!/bin/bash
# Refresh a working copy of the kit from this one, so a copy is never a hand-edited fork (README, "Where this lives").
#   KIT_WORKING=<folder> bin/sync.sh to-working
# It replaces everything in KIT_WORKING except node_modules and kit.paths.json, so it refuses a folder that is not
# empty and is not already a copy of the kit. There is no opposite direction: changes to the kit go through a branch.
set -euo pipefail
SOURCE="$(cd "$(dirname "$0")/.." && pwd)"
[ "${1:-}" = to-working ] || { echo "usage: KIT_WORKING=<folder> bin/sync.sh to-working" >&2; exit 2; }
[ -n "${KIT_WORKING:-}" ] || { echo "Set KIT_WORKING to the folder to refresh." >&2; exit 2; }
if [ -d "$KIT_WORKING" ] && [ -n "$(ls -A "$KIT_WORKING")" ] && ! grep -q '"name": "ui-review-kit"' "$KIT_WORKING/package.json" 2>/dev/null; then
  echo "Refused: $KIT_WORKING is not empty and is not a copy of the kit." >&2; exit 2
fi
mkdir -p "$KIT_WORKING"
rsync -a --delete --exclude node_modules --exclude kit.paths.json --exclude .DS_Store "$SOURCE"/ "$KIT_WORKING"/
echo "$SOURCE ($(cat "$SOURCE/VERSION")) -> $KIT_WORKING"
