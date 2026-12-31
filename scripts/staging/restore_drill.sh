#!/usr/bin/env bash
# The restore drill on a real copy (docs/HARDENING.md): dump this host's database, put it in a throwaway PostgreSQL with no
# network, withdraw access after "the backup", restore the backup, and see that nothing opens until the withdrawals are back.
# The live database is only read. The copy and its container are removed at the end, also after a failure.
#   restore_drill.sh <image with this code> [source container] [database]
set -euo pipefail
IMAGE=$1; PG=${2:-postgres-ai-agents}; DB=${3:-personal_agents}; R=cube-restore-drill
docker inspect "$R" >/dev/null 2>&1 && { echo "$R exists: another drill runs, or one was cut off"; exit 1; }
F=$(mktemp -d); trap 'docker rm -fv "$R" >/dev/null 2>&1 || true; rm -rf "$F"' EXIT; chmod 700 "$F"
took() { echo "$1: $((SECONDS - T)) s"; T=$SECONDS; }; T=$SECONDS
docker run -d --name "$R" --network none -e POSTGRES_HOST_AUTH_METHOD=trust "$(docker inspect -f '{{.Config.Image}}' "$PG")" >/dev/null
for _ in $(seq 1 30); do docker exec "$R" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1 && break; sleep 1; done
for r in $(docker exec "$PG" psql -U postgres -Atc "select rolname from pg_roles where rolname !~ '^pg_' and rolname <> 'postgres'"); do
  docker exec "$R" psql -U postgres -qc "CREATE ROLE \"$r\" LOGIN"; done
docker exec "$PG" pg_dump -U postgres -Fc "$DB" > "$F/live.dump"; took "dump of the live database ($(du -h "$F/live.dump" | cut -f1))"
back() { docker exec "$R" createdb -U postgres "$1"; docker exec -i "$R" pg_restore -U postgres -d "$1" 2> "$F/restore.err" || true
  echo "$1: $(docker exec "$R" psql -U postgres -d "$1" -Atc 'select count(*) from guild.occurrences') entries, $(grep -c 'error:' "$F/restore.err" || true) restore errors"; }
back drill_live < "$F/live.dump"; took "restore"
py() { docker run --rm --network "container:$R" --user "$(id -u)" --entrypoint python3 -v "$F:/drill" -w /app -e MINIMOI_OCCURRENCES=1 \
  -e DATABASE_URL="postgresql://postgres@127.0.0.1:5432/$1" "$IMAGE" -B scripts/staging/restore_drill.py "$2"; }
if [ "$(docker exec "$R" psql -U postgres -d drill_live -Atc "select to_regclass('guild.access_changes') is null")" = t ]; then
  docker run --rm --network none --entrypoint cat "$IMAGE" /app/core/occurrences/sql/012_access_changes.sql |
    docker exec -i "$R" psql -q -v ON_ERROR_STOP=1 -U postgres -d drill_live 2>&1 | grep -v NOTICE || true; echo "migration 012 applied to the copy"; fi
docker exec "$R" pg_dump -U postgres -Fc drill_live > "$F/backup.dump"; rm "$F/live.dump"; T=$SECONDS
code=0; py drill_live lose || code=1
back drill_back < "$F/backup.dump"; took "restore of the backup"
py drill_back return || code=1
[ $code = 0 ] && echo "DRILL HOLDS" || echo "DRILL FAILED"
exit $code
