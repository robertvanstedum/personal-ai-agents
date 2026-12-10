#!/usr/bin/env bash
# One automatic UAT run against staging (SPEC_AUTOMATIC_UAT v0.1 §3 and §5). Runs on the staging host.
#
#   scripts/uat/run_staging_uat.sh [extra staging_uat.py args, e.g. --only A1,B2]
#
# * A subset of cases: UAT_CASES=B6,B7 (comma list of case ids; unset = every case), or --only as above. The report,
#   the totals and the exit code then cover only those cases.
# * UAT_BUILD_E2E=1 switches on case B7, which starts a real build and opens a DRAFT pull request on the public
#   repository (Robert closes it afterwards). Without it B7 is a skip. Example, B7 alone:
#     UAT_CASES=B7 UAT_BUILD_E2E=1 scripts/uat/run_staging_uat.sh
# * The runner runs in docker/Dockerfile.uat (the official Playwright image, pinned by digest, plus the matching
#   Python package), built on the host the first time. The repo is mounted read-only; only the output folder is writable.
# * The sign-in token comes from SSM (/minimoi/staging/uat_signin_token, SecureString). It is passed to the container
#   as a read-only 0600 file mounted at /run/uat_token, so it never appears on a command line, in `ps`, in
#   `docker inspect`, or in this script's output.
# * Output: /opt/minimoi-staging/uat/<UTC run id>/ (report.md, report.json, screenshots/, runner.log, exit_code).
# * Exit code: the runner's (0 green, 1 a case failed or errored, 2 configuration), 75 if another run holds the lock.
set -euo pipefail
set +x                                                       # never trace: the token lives in this shell

IMAGE="${UAT_IMAGE:-minimoi-staging/uat-runner:pw1.49.1}"
UAT_ROOT="${UAT_ROOT:-/opt/minimoi-staging/uat}"
SSM_NAME="${UAT_SSM_NAME:-/minimoi/staging/uat_signin_token}"
BASE_URL="${UAT_BASE_URL:-https://dev.minimoi.ai}"
REPO_DIR="${UAT_REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
RUN_ID="${UAT_RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
LOCK="${UAT_LOCK:-$UAT_ROOT/.uat.lock}"

case "$BASE_URL" in
  https://dev.minimoi.ai|https://dev.minimoi.ai/) ;;
  *) echo "refusing: UAT runs against staging (https://dev.minimoi.ai) only, not $BASE_URL" >&2; exit 2 ;;
esac

for a in "$@"; do
  case "$a" in --base-url*|--token-env*|--token-file*|--out*|--run-id*) echo "refusing: $a is set by this script" >&2; exit 2 ;; esac
done

mkdir -p "$UAT_ROOT"
# The watcher already holds the lock (UAT_LOCK_HELD=1); a hand run takes it here so two runs never overlap.
if [ "${UAT_LOCK_HELD:-0}" != "1" ]; then
  exec 9>"$LOCK"
  if ! flock -n 9; then echo "another UAT run holds $LOCK" >&2; exit 75; fi
fi

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "building $IMAGE from docker/Dockerfile.uat"
  docker build -q -t "$IMAGE" -f "$REPO_DIR/docker/Dockerfile.uat" "$REPO_DIR/docker" >/dev/null
fi

OUT="$UAT_ROOT/$RUN_ID"
mkdir -p "$OUT"

MINIMOI_UAT_TOKEN="$(aws ssm get-parameter --name "$SSM_NAME" --with-decryption \
  --query Parameter.Value --output text 2>/dev/null)" || { echo "could not read the UAT token from SSM" >&2; exit 2; }
if [ -z "$MINIMOI_UAT_TOKEN" ] || [ "$MINIMOI_UAT_TOKEN" = "None" ]; then
  echo "the UAT token in SSM is empty" >&2; exit 2
fi
# The token reaches the container as a read-only 0600 file, not an env var, so it is not in `docker inspect` or
# /proc/<pid>/environ. The file lives under a private temp dir and is removed on exit.
TOKDIR="$(mktemp -d)"; chmod 700 "$TOKDIR"
trap 'rm -rf "$TOKDIR"' EXIT
( umask 077; printf '%s' "$MINIMOI_UAT_TOKEN" > "$TOKDIR/token" )
unset MINIMOI_UAT_TOKEN

# an export from uat_cases.sh names its commit in .uat-commit; a checkout answers git
CASES_AT="$(head -c 12 "$REPO_DIR/.uat-commit" 2>/dev/null || git -C "$REPO_DIR" rev-parse --short=12 HEAD 2>/dev/null || echo '?')"
echo "UAT run $RUN_ID → $OUT (image $IMAGE, repo $REPO_DIR @ $CASES_AT)"

set +e
docker run --rm --init --ipc=host \
  --name "minimoi-uat-$RUN_ID" \
  --user "$(id -u):$(id -g)" \
  -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e UAT_RUN_ID="$RUN_ID" \
  -e UAT_CASES="${UAT_CASES:-}" -e UAT_BUILD_E2E="${UAT_BUILD_E2E:-}" \
  -v "$TOKDIR/token:/run/uat_token:ro" \
  -v "$REPO_DIR:/repo:ro" \
  -v "$OUT:/out" \
  -w /tmp \
  "$IMAGE" \
  python3 /repo/tests/uat/staging_uat.py --base-url "$BASE_URL" --token-file /run/uat_token \
    --run-id "$RUN_ID" --out /out "$@" 2>&1 | tee "$OUT/runner.log"
rc=${PIPESTATUS[0]}
set -e

echo "$rc" > "$OUT/exit_code"
echo "UAT run $RUN_ID finished: exit $rc, report $OUT/report.md"
exit "$rc"
