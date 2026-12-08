#!/bin/bash
# Install, check or undo the Mac's Vault jobs from a merged commit, whatever branch the checkout is on.
#   cd <checkout> && git fetch -q origin main && git show origin/main:scripts/vault/mac_install.sh | bash -s -- plan
# The words after -- go to scripts/vault/mac_install.py (plan | apply | verify | undo). Runbook: docs/runbooks/mac_vault_jobs.md.
# It exports the files it needs to a temporary folder; the checkout and its branch are not touched.
# MINIMOI_REF names another commit (default origin/main). One that is not in origin/main needs MINIMOI_UNMERGED=1 (trials).
set -euo pipefail
repo="$(git rev-parse --show-toplevel)"
commit="$(git -C "$repo" rev-parse --verify "${MINIMOI_REF:-origin/main}^{commit}")"
if [[ "${MINIMOI_UNMERGED:-}" != 1 ]] && ! git -C "$repo" merge-base --is-ancestor "$commit" origin/main; then
  echo "refused: ${commit:0:8} is not in origin/main" >&2; exit 2
fi
src="$(mktemp -d "${TMPDIR:-/tmp}/minimoi-vault-src.XXXXXX")"
trap 'rm -rf "$src"' EXIT
git -C "$repo" archive "$commit" core scripts utils config requirements-vault.txt | tar -xf - -C "$src"
python="${MINIMOI_PYTHON:-$repo/venv/bin/python3}"
[[ -x "$python" ]] || python="$(command -v python3)"
PYTHONDONTWRITEBYTECODE=1 "$python" "$src/scripts/vault/mac_install.py" "$@" --commit "$commit" < /dev/null
