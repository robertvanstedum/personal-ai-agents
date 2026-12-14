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
initdb -U owner -D "$trial/db" -A trust --encoding=UTF8 --locale=C >/dev/null
pg_ctl -D "$trial/db" -l "$trial/log" -o "-h '' -k $trial -p $PGPORT" -w start
python tests/exercise.py
pg_ctl -D "$trial/db" -m immediate -w stop
pg_ctl -D "$trial/db" -l "$trial/log" -o "-h '' -k $trial -p $PGPORT" -w start
pg_dump --format=custom --file="$trial/backup" postgres
python tests/exercise.py recover
# Repeat recovery on a logical backup with the same role catalog. No external sends.
createdb restored
pg_restore --exit-on-error --dbname=restored "$trial/backup"
PGDATABASE=restored python tests/exercise.py recover
echo "PASS logical restore into an isolated second database"
if [[ -n "${MINIMOI_CHECKOUT:-}" ]]; then
  PYTHONPATH="$trial/lib:$PWD:$MINIMOI_CHECKOUT" python tests/minimoi_contract.py
fi
