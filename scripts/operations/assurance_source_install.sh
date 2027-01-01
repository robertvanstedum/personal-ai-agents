#!/bin/bash
# Install one Assurance source bundle into a clean directory named by its commit.
# Unpacking over an older tree would keep a Python file that the new revision deleted.
# A digest mismatch refuses the install. Nothing else on the host is changed.

set -euo pipefail

BUNDLE="${1:?bundle path required}"
DIGEST="${2:?bundle digest required}"
COMMIT="${3:?40-hex commit required}"
ROOT="${MINIMOI_ROOT:-/opt/minimoi}"

digest_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "assurance source commit is not 40 hex. Nothing was changed." >&2; exit 1; }
[[ "$DIGEST" =~ ^[0-9a-f]{64}$ ]] || { echo "assurance bundle digest is not sha256. Nothing was changed." >&2; exit 1; }
[[ -f "$BUNDLE" ]] || { echo "assurance source bundle is missing. Nothing was changed." >&2; exit 1; }

actual="$(digest_of "$BUNDLE")"
[[ "$actual" == "$DIGEST" ]] || { echo "assurance bundle digest does not match. Nothing was changed." >&2; exit 1; }

DEST="$ROOT/assurance-build/$COMMIT"
rm -rf "$DEST"
install -d -m 0755 "$DEST"
tar -xzf "$BUNDLE" --no-same-owner -C "$DEST"

[[ -f "$DEST/assurance-source.commit" ]] || { echo "assurance source commit file is missing after install." >&2; exit 1; }
got="$(tr -d '[:space:]' < "$DEST/assurance-source.commit")"
[[ "$got" == "$COMMIT" ]] || { echo "assurance source commit does not match this release." >&2; exit 1; }
[[ -f "$DEST/docker/Dockerfile.assurance" ]] || { echo "assurance Dockerfile is missing after install." >&2; exit 1; }
[[ -d "$DEST/services/assurance" ]] || { rm -rf "$DEST"; echo "assurance source is missing after install." >&2; exit 1; }

printf '%s\n' "$DIGEST" > "$DEST/assurance-source.sha256"
printf '%s\n' "$COMMIT" > "$ROOT/assurance-build/current"
echo "ASSURANCE_BUILD=$DEST"
