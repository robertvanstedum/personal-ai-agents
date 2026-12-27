#!/bin/bash
# Promote a candidate commit to the staging portal and Chief of Staff's scheduler by hand, as root on the staging host.
#
#   PROMOTE_COMMIT=<full sha> PROMOTE_BRANCH=<branch> PROMOTE_RELEASE=<name> PROMOTE_BY=<seat> bash promote_candidate.sh
#
# Optional: PROMOTE_SRC (an isolated checkout on the host, never the live release folder), PORTAL_SET and SCHEDULER_SET
# (space-separated KEY=VALUE switches, never secrets), PORTAL_MOUNT_RO and SCHEDULER_MOUNT_RO (space-separated
# /host/path:/container/path pairs added read-only; a later swap carries them like any other mount), PROMOTE_SQL (space-separated repeatable SQL files to apply first,
# paths inside the checkout).
#
# What it does, in order, under the automatic test's lock so no test runs across a swap:
#   1. fetches exactly PROMOTE_COMMIT into PROMOTE_SRC and refuses anything else;
#   2. builds both images from it, each marked with the commit;
#   3. applies PROMOTE_SQL;
#   4. swaps the scheduler, then the portal, one at a time (clone_container.py: same settings, mounts and ports, the
#      networks inspect_clone.py requires, old container kept as NAME-prev, automatic rollback on a failed health check);
#   5. checks health and the names the portal must resolve;
#   6. writes the deploy record the automatic test reads its cases from (operators/<release>/applied.json) and the
#      delivery record Master Craftsman reads (record_delivery.py, issue 952).
# Production is never touched: every path and container here is staging's.
set -euo pipefail
: "${PROMOTE_COMMIT:?full commit}" "${PROMOTE_BRANCH:?branch}"
RELEASE="${PROMOTE_RELEASE:-$PROMOTE_BRANCH}"; BY="${PROMOTE_BY:-operator}"
ROOT=/opt/minimoi-staging
SRC="${PROMOTE_SRC:-$ROOT/operators/promote-src}"
TAG="${PROMOTE_COMMIT:0:9}"
[[ "$PROMOTE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "PROMOTE_COMMIT must be a full commit"; exit 2; }

exec 9>"$ROOT/uat/.uat.lock"
echo "waiting for the test lock from $(date -u)"
flock -w 2400 9 || { echo LOCK_STILL_HELD_AFTER_40_MIN; exit 2; }
echo "==== start $(date -u) ===="
test "$(df -k / | awk 'NR==2{print $4}')" -gt 2500000 || { echo "under 2.5 GB free: not building"; exit 2; }

G() { git -C "$SRC" -c safe.directory="$SRC" "$@"; }
G fetch -q --depth 1 origin "$PROMOTE_BRANCH"
G checkout -q --force FETCH_HEAD
test "$(G rev-parse HEAD)" = "$PROMOTE_COMMIT" || { echo "the branch head is not PROMOTE_COMMIT: nothing promoted"; exit 2; }
cd "$SRC"

export DOCKER_BUILDKIT=0
REV=(--label "org.opencontainers.image.revision=$PROMOTE_COMMIT")
docker build -q --pull=false "${REV[@]}" --build-arg MINIMOI_BUILD_COMMIT="$PROMOTE_COMMIT" -f docker/Dockerfile.portal -t "candidate-portal:$TAG" . | tail -1
docker build -q --pull=false "${REV[@]}" -f docker/Dockerfile.cos-scheduler -t "candidate-scheduler:$TAG" . | tail -1

PSQL=(docker exec -i postgres-ai-agents psql -U postgres -d personal_agents -v ON_ERROR_STOP=1 -q)
for f in ${PROMOTE_SQL:-}; do "${PSQL[@]}" < "$f" && echo "applied $f"; done

# Switches as --set arguments (no arrays read from a command: this must also parse under the Mac's older bash).
S_SET=(); for kv in ${SCHEDULER_SET:-} "MINIMOI_BUILD_COMMIT=$PROMOTE_COMMIT"; do S_SET+=(--set "$kv"); done
P_SET=(); for kv in ${PORTAL_SET:-} "MINIMOI_BUILD_COMMIT=$PROMOTE_COMMIT"; do P_SET+=(--set "$kv"); done
for m in ${SCHEDULER_MOUNT_RO:-}; do S_SET+=(--mount-ro "$m"); done
for m in ${PORTAL_MOUNT_RO:-}; do P_SET+=(--mount-ro "$m"); done
python3 -B scripts/staging/clone_container.py minimoi-cos-scheduler "candidate-scheduler:$TAG" http://127.0.0.1:8769/health "${S_SET[@]}"
python3 -B scripts/staging/clone_container.py minimoi-portal "candidate-portal:$TAG" http://127.0.0.1:5001/health "${P_SET[@]}"

echo "==== checks ===="
curl -s -o /dev/null -w 'portal %{http_code}\n' http://127.0.0.1:5001/health
curl -s -o /dev/null -w 'cos %{http_code}\n' http://127.0.0.1:8769/health
docker exec minimoi-portal python3 -c 'import socket
for host, port in (("partnership-tasks", 8772), ("minimoi-records", 18880)):
    socket.getaddrinfo(host, port); print("portal_resolves", host)'
docker exec minimoi-guildhall-mc python3 -c 'import socket; socket.getaddrinfo("portal", 5011); print("mc_worker_resolves portal")'
for n in minimoi-portal minimoi-cos-scheduler; do docker inspect "$n" --format '{{.Name}} {{.Id}} {{.State.Status}}' | cut -c1-40; done

echo "==== records ===="
mkdir -p "$ROOT/operators/$RELEASE"
python3 - "$ROOT/operators/$RELEASE/applied.json" "$PROMOTE_COMMIT" "$PROMOTE_BRANCH" "$RELEASE" "$BY" <<'PY'
import json, sys, time
path, commit, branch, release, by = sys.argv[1:]
json.dump({"commit": commit, "branch": branch, "release": release, "promoted_by": by,
           "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, open(path, "w"), indent=1)
print("deploy record", path)
PY
python3 -I -B scripts/staging/record_delivery.py --release "$RELEASE" --commit "$PROMOTE_COMMIT" --branch "$PROMOTE_BRANCH" \
  --by "$BY" --container minimoi-portal --container minimoi-cos-scheduler || echo "DELIVERY_RECORD_NOT_WRITTEN (see above)"
df -h / | tail -1
echo "PROMOTION_OK $(date -u)"
