#!/bin/bash
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/opt/postgresql@16/bin:/opt/homebrew/bin:$PATH"
export REVIEW_LAB_HOME="${REVIEW_LAB_HOME:-$PWD/private}"
if [[ -x "$PWD/runtime/bin/python" ]]; then export PATH="$PWD/runtime/bin:$PATH"; fi
export PYTHONDONTWRITEBYTECODE=1
exec python3 local.py "$@"
