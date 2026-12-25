#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$(pg_config --bindir):$PATH"
trial=$(mktemp -d /tmp/nc43.XXXXXXXX)
trap 'pg_ctl -D "$trial/db" -m fast -w stop >/dev/null 2>&1 || true; if [[ "$trial" == /tmp/nc43.???????? ]]; then rm -rf -- "$trial"; fi' EXIT
export PGHOST="$trial" PGDATABASE=postgres PGUSER=owner PGPORT=55443
unset PGHOSTADDR PGSSLMODE PGREQUIREAUTH PGCHANNELBINDING PGSERVICE PGSERVICEFILE PGPASSWORD PGOPTIONS
export PYTHONDONTWRITEBYTECODE=1 SOURCE_DATE_EPOCH=1700000000
python -m pip wheel --no-deps --no-build-isolation --no-index --no-cache-dir -w "$trial" .
python -m pip install --no-deps --no-index --no-cache-dir --target "$trial/lib" "$trial"/*.whl
shasum -a 256 "$trial"/*.whl
export PYTHONPATH="$trial/lib"
python tests/oversight_bounds.py
initdb -U owner -D "$trial/db" -A trust --encoding=UTF8 --locale=C >/dev/null
pg_ctl -D "$trial/db" -l "$trial/log" -o "-h '' -k $trial -p $PGPORT" -w start
python tests/exercise.py
createdb -T postgres oversight_test
if [[ -n "${OVERSIGHT_SOAK_SECONDS:-}" ]]; then
  PGDATABASE=oversight_test python -u tests/oversight.py soak
else
  PGDATABASE=oversight_test python tests/oversight.py
fi
pg_ctl -D "$trial/db" -m immediate -w stop
pg_ctl -D "$trial/db" -l "$trial/log" -o "-h '' -k $trial -p $PGPORT" -w start
PGDATABASE=oversight_test python tests/oversight_recover.py
pg_dump --format=custom --file="$trial/backup" postgres
python tests/exercise.py recover
# Repeat recovery on a logical backup with the same role catalog. No external sends.
createdb restored
pg_restore --exit-on-error --dbname=restored "$trial/backup"
PGDATABASE=restored python tests/exercise.py recover
echo "PASS logical restore into an isolated second database"
if [[ -n "${MINIMOI_CHECKOUT:-}" ]]; then
  PYTHONPATH="$trial/lib:$PWD:$MINIMOI_CHECKOUT" python tests/minimoi_contract.py
  if python -c 'import flask, requests' 2>/dev/null; then
    createdb host_work
    PGDATABASE=host_work PYTHONPATH="$trial/lib:$MINIMOI_CHECKOUT" python "$MINIMOI_CHECKOUT/tests/coordination_host_work.py"
    createdb host_threads
    PGDATABASE=host_threads PYTHONPATH="$trial/lib:$MINIMOI_CHECKOUT" python "$MINIMOI_CHECKOUT/tests/coordination_host_threads.py"
    createdb host_delegation
    PGDATABASE=host_delegation PYTHONPATH="$trial/lib:$MINIMOI_CHECKOUT" python "$MINIMOI_CHECKOUT/tests/coordination_host_delegation.py"
    createdb host_delegation_reply
    PGDATABASE=host_delegation_reply PYTHONPATH="$trial/lib:$MINIMOI_CHECKOUT" python "$MINIMOI_CHECKOUT/tests/coordination_host_delegation_reply.py"
    # T16 through the portal, with the database stopped hard and started again in the middle.
    createdb replay_portal
    PGDATABASE=replay_portal PYTHONPATH="$trial/lib:$MINIMOI_CHECKOUT" python "$MINIMOI_CHECKOUT/tests/replay_960_portal.py"
    pg_ctl -D "$trial/db" -m immediate -w stop
    pg_ctl -D "$trial/db" -l "$trial/log" -o "-h '' -k $trial -p $PGPORT" -w start
    PGDATABASE=replay_portal PYTHONPATH="$trial/lib:$MINIMOI_CHECKOUT" python "$MINIMOI_CHECKOUT/tests/replay_960_portal.py" recover
  else
    echo "SKIP host_work: install requirements.test.txt to test the application's handoff route"
  fi
fi
createdb transition_test
PGDATABASE=transition_test python tests/upgrade.py
createdb transition11_test
PGDATABASE=transition11_test python tests/upgrade_1_1.py
createdb transition20_test
PGDATABASE=transition20_test python tests/upgrade_2_0.py
createdb transition21_test
PGDATABASE=transition21_test python tests/upgrade_2_1.py
createdb repair_test
PGDATABASE=repair_test python tests/repair.py
createdb threads_test
PGDATABASE=threads_test python tests/threads.py
createdb threads_delegation_test
PGDATABASE=threads_delegation_test python tests/threads_delegation.py
# T16: the #960 replay on the record, with the database stopped hard and started again in the middle.
createdb replay_960_test
PGDATABASE=replay_960_test python tests/replay_960.py
pg_ctl -D "$trial/db" -m immediate -w stop
pg_ctl -D "$trial/db" -l "$trial/log" -o "-h '' -k $trial -p $PGPORT" -w start
PGDATABASE=replay_960_test python tests/replay_960.py recover
createdb goal_test
PGDATABASE=goal_test python tests/goal.py
if [[ -n "${REVIEW_SOAK_SECONDS:-}" ]]; then
  createdb load_test
  PGDATABASE=load_test python -u tests/endurance.py
fi
