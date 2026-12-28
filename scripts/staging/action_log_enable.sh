#!/bin/bash
# Switch the Action Log on (or back off) on the staging host, by hand, as root. specs/action-log.md.
#
#   AL_COMMIT=<full sha> AL_RELEASE=<name> bash scripts/staging/action_log_enable.sh            switch it on
#   AL_RELEASE=<name of the run to undo> bash scripts/staging/action_log_enable.sh rollback    put the old service back
#
# Run it from a checkout of AL_COMMIT on the host, after promote_candidate.sh has promoted the same commit: that run
# builds the scheduler's image, which is also the task service's and its worker's, and puts the portal on the code.
#
# What "on" does, in order, under the automatic test's lock:
#   1. makes the Action Log's own folder (root, 0700) if it is not there;
#   2. swaps the task service to the image, with that folder mounted for it alone (clone_container.py --mount-own
#      refuses if any other container can reach the folder) and the three settings; then swaps the worker;
#   3. gives MC's and CoS's seats the Action Log permission and the worker's seat "deliver", in the service's seat
#      records, and restarts the service to read them. The records as they were are kept beside the deploy record;
#      a service that does not come back healthy gets them back;
#   4. saves, reads and closes one made-up action through the service as MC, and checks CoS cannot read it;
#   5. switches on the portal (the owner's pages and MC's tools) and the scheduler (CoS's tool and her Actions tab) with
#      MINIMOI_ACTION_LOG, unless the promotion already did (PORTAL_SET and SCHEDULER_SET=MINIMOI_ACTION_LOG=on save a
#      second restart of each). Both start on an empty list: nothing is moved from CoS's older list, which takes no
#      new actions while this is on and can be read again after a rollback;
#   6. writes operators/<release>/action-log.json.
# The older service refuses seat records that name the permission, so "rollback" restores the records first.
# The Action Log's folder is never removed here. Production is never touched: every name here is staging's.
# No setting value, token or title is printed.
set -euo pipefail
MODE="${1:-on}"
ROOT=/opt/minimoi-staging
AL="${AL_FOLDER:-/opt/minimoi-staging-action-log}"
INSTALLATION="${AL_INSTALLATION:-staging}"; ZONE="${AL_TIMEZONE:-America/Chicago}"
RELEASE="${AL_RELEASE:?a release name}"; OPS="$ROOT/operators/$RELEASE"
T=minimoi-partnership-tasks; W=minimoi-partnership-worker; P=minimoi-portal; S=minimoi-cos-scheduler
HERE="$(cd "$(dirname "$0")/../.." && pwd)"; cd "$HERE"
CLONE=(python3 -B scripts/staging/clone_container.py)

exec 9>"$ROOT/uat/.uat.lock"
echo "waiting for the test lock from $(date -u)"
flock -w 2400 9 || { echo LOCK_STILL_HELD_AFTER_40_MIN; exit 2; }
echo "==== $MODE start $(date -u) ===="

env_of() { docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" | grep "^$2=" | cut -d= -f2-; }
test "$(env_of $T PARTNERSHIP_ENVIRONMENT)" = dev || { echo "this is not the staging task service: nothing done"; exit 2; }
SECRETS="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/run/secrets/partnership"}}{{.Source}}{{end}}{{end}}' $T)"
RECORDS="$SECRETS/$(basename "$(env_of $T PARTNERSHIP_BINDINGS)")"
test -f "$RECORDS" || { echo "seat records not found: nothing done"; exit 2; }
wait_healthy() { for _ in $(seq 1 40); do [ "$(docker inspect -f '{{.State.Health.Status}}' $T 2>/dev/null)" = healthy ] && return 0; sleep 3; done; return 1; }

if [ "$MODE" = rollback ]; then
  test -f "$OPS/seat-records.before.json" || { echo "no kept seat records for $RELEASE: nothing done"; exit 2; }
  "${CLONE[@]}" $S "$(docker inspect -f '{{.Image}}' $S)" http://127.0.0.1:8769/health --set MINIMOI_ACTION_LOG=off
  "${CLONE[@]}" $P "$(docker inspect -f '{{.Image}}' $P)" http://127.0.0.1:5001/health --set MINIMOI_ACTION_LOG=off
  cat "$OPS/seat-records.before.json" > "$RECORDS"; echo "seat records restored"
  for c in $T $W; do
    docker inspect "$c-prev" >/dev/null 2>&1 || { echo "no $c-prev: $c left as it is"; continue; }
    docker rm -f "$c" >/dev/null; docker rename "$c-prev" "$c"; docker start "$c" >/dev/null; echo "old $c started"
  done
  wait_healthy && echo "ROLLBACK_OK $(date -u)" || { echo ROLLBACK_SERVICE_NOT_HEALTHY; exit 1; }
  exit 0
fi

: "${AL_COMMIT:?full commit}"
test "$(git -c safe.directory="$HERE" rev-parse HEAD)" = "$AL_COMMIT" || { echo "this checkout is not AL_COMMIT: nothing done"; exit 2; }
IMAGE="$(docker inspect -f '{{.Image}}' $S)"
test "$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' $S)" = "$AL_COMMIT" \
  || { echo "the scheduler does not run AL_COMMIT; promote it first: nothing done"; exit 2; }
mkdir -p "$OPS"; umask 077

echo "==== 1. the folder ===="
[ -d "$AL" ] || { mkdir "$AL"; echo made; }
chown root:root "$AL"; chmod 700 "$AL"

echo "==== 2. the service, then its worker ===="
SET=(--set PARTNERSHIP_ACTION_LOG_ROOT=/action-log --set "PARTNERSHIP_INSTALLATION=$INSTALLATION" --set "PARTNERSHIP_ACTION_LOG_TIMEZONE=$ZONE" --set "MINIMOI_BUILD_COMMIT=$AL_COMMIT")
MOUNTS=$(docker inspect -f '{{range .Mounts}}{{println .Destination}}{{end}}' $T)   # captured first: a pipe into grep -q can fail under pipefail
if grep -qx /action-log <<< "$MOUNTS"; then OWN=(); else OWN=(--mount-own "$AL:/action-log"); fi
"${CLONE[@]}" $T "$IMAGE" healthcheck "${SET[@]}" ${OWN[@]+"${OWN[@]}"}
"${CLONE[@]}" $W "$IMAGE" running --set "MINIMOI_BUILD_COMMIT=$AL_COMMIT"

echo "==== 3. the seats ===="
HASH='import os,sys,hashlib;print(hashlib.sha256(open(os.environ[sys.argv[1]]).read().strip().encode()).hexdigest())'
MCH="$(docker exec $P python -c "$HASH" PARTNERSHIP_MC_TOKEN_FILE)"; CSH="$(docker exec $S python -c "$HASH" COS_TASKS_COS_TOKEN_FILE)"
WKH="$(docker exec $W python -c "$HASH" PARTNERSHIP_DRAINER_TOKEN_FILE)"
[ -f "$OPS/seat-records.before.json" ] || cat "$RECORDS" > "$OPS/seat-records.before.json"
MCH="$MCH" CSH="$CSH" WKH="$WKH" python3 - "$RECORDS" <<'PY'
import json, os, sys
path = sys.argv[1]; records = json.load(open(path)); changed = 0
for seat, origin, token, grant in (("mc", "agent", os.environ["MCH"], ["read", "write"]),
                                   ("cos", "agent", os.environ["CSH"], ["read", "write"]),
                                   (None, "platform", os.environ["WKH"], ["deliver"])):
    found = [r for r in records if r["token_sha256"] == token]
    assert len(found) == 1 and found[0]["origin"] == origin and not found[0].get("revoked_at"), "seat record not as expected"
    assert seat is None or found[0]["seat"] == seat, "seat record not as expected"
    if found[0].get("action_log") != grant:
        found[0]["action_log"] = grant; changed += 1
    print("seat", found[0]["seat"], "origin", origin, "Action Log:", ",".join(grant))
if changed:
    with open(path, "r+") as f:                 # in place: the file keeps its owner, mode and place in the mount
        f.seek(0); f.truncate(); json.dump(records, f, indent=1)
print("seat records changed:", changed, "of", len(records))
PY
docker restart -t 25 $T >/dev/null
wait_healthy || { echo "service not healthy with the new seat records: restoring them"; cat "$OPS/seat-records.before.json" > "$RECORDS"
                  docker restart -t 25 $T >/dev/null; wait_healthy && echo "service healthy on the old records" || echo SERVICE_NOT_HEALTHY; exit 1; }
echo "service healthy on the new seat records"

echo "==== 4. one made-up action through the service ===="
CHECK='
import os, sys, secrets
from services.partnership_tasks.client import TaskClient, TaskServiceRefused, read_token
client = TaskClient(os.environ.get("COS_TASKS_URL") or os.environ.get("PARTNERSHIP_TASKS_URL") or "http://partnership-tasks:8772", lambda: read_token(os.environ[sys.argv[1]]))
if sys.argv[2] == "save":
    made = client.action_log("open", {"title": "Staging check " + secrets.token_hex(6), "kind": "follow-up"}, operation_id="enable-" + secrets.token_hex(8))["action"]
    seen = client.action_log("get", {"id": made["id"]})["action"]
    assert seen["id"] == made["id"] and seen["party"] == "mc" and seen["visible_to"] == ["owner", "mc"]
    print(made["id"], made["revision"])
elif sys.argv[2] == "hidden":
    for ident in (sys.argv[3], "act-" + "0" * 32):
        try:
            client.action_log("get", {"id": ident}); print("READ"); break
        except TaskServiceRefused as refused:
            print(refused.code)
else:
    done = client.action_log("close", {"id": sys.argv[3], "revision": int(sys.argv[4]), "outcome": "done"}, operation_id="enable-" + secrets.token_hex(8))["action"]
    print(done["status"])
'
read -r ID REV < <(docker exec $P python -c "$CHECK" PARTNERSHIP_MC_TOKEN_FILE save)
echo "saved and read back as MC: ${ID:0:8}… revision $REV"
HIDDEN="$(docker exec $S python -c "$CHECK" COS_TASKS_COS_TOKEN_FILE hidden "$ID" | tr '\n' ' ')"
echo "CoS, the real id then a made-up one: $HIDDEN"
[ "$HIDDEN" = "not_found not_found " ] || { echo CHECK_FAILED_COS_NOT_REFUSED_ALIKE; exit 1; }
echo "closed as MC: $(docker exec $P python -c "$CHECK" PARTNERSHIP_MC_TOKEN_FILE close "$ID" "$REV")"
echo "files in the folder: $(find "$AL" -type f | wc -l); worker errors about reminders: $(docker logs --since 5m $W 2>&1 | grep -c 'action log reminders failed' || true)"

echo "==== 5. the portal, then the scheduler ===="
if [ "$(env_of $P MINIMOI_ACTION_LOG)" = on ]; then echo "already on (promoted with PORTAL_SET=MINIMOI_ACTION_LOG=on): the portal is not restarted"
else "${CLONE[@]}" $P "$(docker inspect -f '{{.Image}}' $P)" http://127.0.0.1:5001/health --set MINIMOI_ACTION_LOG=on; fi
if [ "$(env_of $S MINIMOI_ACTION_LOG)" = on ]; then echo "already on (promoted with SCHEDULER_SET=MINIMOI_ACTION_LOG=on): the scheduler is not restarted"
else "${CLONE[@]}" $S "$(docker inspect -f '{{.Image}}' $S)" http://127.0.0.1:8769/health --set MINIMOI_ACTION_LOG=on; fi
echo "page without a sign-in answers $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:5001/guild/actions) (404 would mean off)"

echo "==== 6. record ===="
python3 - "$OPS/action-log.json" "$AL_COMMIT" "$RELEASE" "$AL" "$INSTALLATION" <<'PY'
import json, sys, time
path, commit, release, folder, installation = sys.argv[1:]
json.dump({"commit": commit, "release": release, "folder": folder, "installation": installation, "action_log": "on",
           "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, open(path, "w"), indent=1)
print("record", path)
PY
for c in $T $W $P $S; do docker inspect "$c" --format '{{.Name}} {{.State.Status}} {{index .Config.Labels "org.opencontainers.image.revision"}}' | cut -c1-60; done
echo "ACTION_LOG_ON $(date -u)"
