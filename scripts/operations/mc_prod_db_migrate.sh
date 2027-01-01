#!/bin/bash
# Bring the production database up to Master Craftsman's schema (the Guild, actions, domain-action, MC tools and
# delegation migrations dev already has). Runbook: docs/runbooks/mc_container_prod.md.
#
#   mc_prod_db_migrate.sh rehearse   copy prod's database into a throwaway Postgres (no network, same host), apply every
#                                    migration there in one transaction, list the result, delete the copy. Prod untouched.
#   mc_prod_db_migrate.sh apply      back up prod's database (pg_dump, root 0600 under /opt/minimoi/backups), then apply
#                                    every migration in ONE transaction: all or nothing.
#
#                                    Every run ends with dispatcher 002 (protocol version 2) then dispatcher 003 (task
#                                    fences, the operation ledger), because the partnership worker needs both. Both only
#                                    add: new tables and nullable or defaulted columns; 002 also widens two checks. No row
#                                    is changed or removed. Having the tables opens nothing: runner and launch gates stay
#                                    closed. After the run the script checks that their objects exist.
#                                    Lock waits: the one transaction opens with SET LOCAL lock_timeout = '5s' (right after
#                                    SET ROLE), so every file's lock wait is bounded (the earlier ones re-run ALTER TABLE
#                                    ... IF NOT EXISTS, which takes its lock even with nothing to do); 002 and 003 also say
#                                    it themselves. On LockNotAvailable the whole transaction rolls back: nothing changed,
#                                    run it again (a fresh backup is taken each time). A timeout bounds the wait, not 002's
#                                    rewrite of guild.mc_delegations (queue_seq) on its first run: the rehearsal prints how
#                                    long the whole apply took on the production-shaped copy.
#
#   ... rehearse|apply --host-runtime   the same, with supervision 003 (runtime decisions, contacts, watch, outbox) and
#                                    then supervision 004 (#778: connection alerts, the health mirror, the outbox's
#                                    'connection' channel) added LAST. Only by this explicit opt-in (host runtime P1-a, on
#                                    the owner's word). After such a run the script also checks that every supervision
#                                    003 and 004 object exists.
#   mc_prod_db_migrate.sh version     prints this script's version; a copy older than P1-a has no `version` and prints
#                                    its usage instead (it would ignore --host-runtime: never run that copy with it). A copy
#                                    that doesn't print partnership-1 leaves out task fences; one that doesn't print
#                                    connection-alerts-1 leaves out supervision 004; one that doesn't print cube-13
#                                    leaves out the record's 002 to 013 (the Agent Cube). The
#                                    script and the SQL reach /opt/minimoi only through an MC image release (mc-agent-v*,
#                                    deploy-mc-agent.yml installs /opt/minimoi/scripts/ and /opt/minimoi/mc-migrations).
#
# The migration files are shipped beside this script in $DIR (MIGRATIONS lists them in dependency order; each is written
# to be safe to re-run). They run as the role that owns the existing Guild tables, so new tables have the same owner.
set -euo pipefail

DIR="${MC_MIGRATIONS_DIR:-/opt/minimoi/mc-migrations}"
DB=personal_agents
PG=postgres-ai-agents
MIGRATIONS=(
  minimoi_portal/guild_ui/sql/002_board.sql
  minimoi_portal/guild_ui/sql/003_media.sql
  minimoi_portal/guild_ui/sql/004_board_place.sql
  minimoi_portal/guild_ui/sql/005_board_size.sql
  minimoi_portal/guild_ui/sql/006_agent_reply_size.sql
  minimoi_portal/guild_ui/sql/007_mc_turn_ledger.sql
  minimoi_portal/guild_ui/sql/008_board_operations.sql
  minimoi_portal/guild_ui/sql/009_mc_lead_review_lane.sql
  core/minimoi_actions/sql/001_runtime_bindings.sql
  core/minimoi_actions/sql/002_standing_ingress.sql
  core/minimoi_actions/sql/003_standing_control.sql
  core/minimoi_actions/sql/004_action_receipts.sql
  core/minimoi_actions/sql/005_action_grants.sql
  core/minimoi_actions/sql/006_owner_annotation_intents.sql
  core/mc_domain_actions/sql/001_guest_action_evidence.sql
  core/mc_domain_actions/sql/002_guest_proposals.sql
  core/mc_tools/sql/001_tool_turns.sql
  core/mc_tools/sql/002_tool_run_binding.sql
  core/mc_tools/sql/003_offer_display_and_clocks.sql
  core/mc_tools/sql/004_tool_turn_revocation.sql
  core/mc_tools/sql/005_tool_runtime_instance.sql
  core/mc_tools/sql/006_tool_policy.sql
  core/mc_tools/sql/007_admission_outcome.sql
  core/mc_tools/sql/008_handoffs.sql
  core/mc_tools/sql/009_turn_revocations.sql
  core/mc_tools/sql/010_runtime_instance_history.sql
  core/mc_tools/sql/011_portal_epoch.sql
  core/mc_tools/sql/012_board_conversation.sql
  core/mc_tools/sql/013_host_reads.sql
  core/mc_tools/sql/014_host_artifacts.sql
  core/mc_tools/sql/015_agent_contact.sql
  core/mc_tools/sql/016_task_watch.sql
  core/mc_tools/sql/017_approved_agent_handoff.sql
  core/mc_tools/sql/018_status_reply_protocol.sql
  core/mc_tools/sql/019_delegate_build.sql
  core/mc_tools/sql/020_issue_create_update.sql
  core/mc_tools/sql/021_depth_continuation.sql
  core/mc_tools/sql/022_pre_admission_refusals.sql
  # GitHub issue 950: one more proposal kind (build_log_status). After 020, whose list it widens.
  core/mc_tools/sql/024_build_log_status.sql
  # MiniMoi 1.4 door 3b: name staging on the tutor-path membership checks.
  core/mc_tools/sql/025_staging_environment.sql
  core/minimoi_actions/sql/013_staging_environment.sql
  core/mc_delegation_dispatcher/sql/001_delegations.sql
  core/supervision/sql/001_supervision.sql
  core/supervision/sql/002_grok_and_exchanges.sql
  # Central information flow, steps A and 0: an exchange is kept whole (after 002, whose table it widens), then the
  # record both partners read. Both only add; both before the Mac's sync is told to send exchanges whole.
  core/supervision/sql/005_exchanges_whole.sql
  core/occurrences/sql/001_occurrences.sql
  # Pillar 2 cube, slice 1: who wrote each occurrence, beside the record. Only adds; after 001, whose table it names.
  core/occurrences/sql/002_callers.sql
  # Slice 2: the server's own events. Widens two of 001's lists and adds two tables; after 001.
  core/occurrences/sql/003_producers.sql
  # Slices 2b and 5: what is owed, and the dated status. Only adds; after 003, whose expected_sources the status reads.
  core/occurrences/sql/004_obligations_and_status.sql
  # Slice 6: warnings and incidents. Only adds.
  core/occurrences/sql/005_warnings.sql
  # Slice 3: who opened which original. Only adds.
  core/occurrences/sql/006_read_audit.sql
  # Slice 4: one row for each partner turn. Only adds.
  core/occurrences/sql/007_turn_records.sql
  # Slice 2b at volume: an exchange found by its request. Adds one index; after 001, whose table it is on.
  core/occurrences/sql/008_exchange_request.sql
  # What the task service last answered about its unconfirmed effects. Only adds.
  core/occurrences/sql/009_effect_readings.sql
  # What was decided, judged and learned, on what, and what came of it. Only adds.
  core/occurrences/sql/010_judgments.sql
  # A kept turn's tool calls, guidance and cited references, without their words. Only adds.
  core/occurrences/sql/011_turn_detail.sql
  # Withdrawn access numbered and sealed, so a restored database can be told from the one it replaces. After 005 of the grants.
  core/occurrences/sql/012_access_changes.sql
  core/occurrences/sql/013_handoff_entries.sql
  # The partnership worker's: after everything else, 002 then 003 (DispatcherStore needs 002's columns).
  core/mc_delegation_dispatcher/sql/002_host_runtime_v2.sql
  core/mc_delegation_dispatcher/sql/003_task_fences.sql
  # Three builders (10 Dec): a job may name Grok; widens 002's actor check, after it.
  core/mc_delegation_dispatcher/sql/004_three_builders.sql
)
# The host runtime's migrations (P1-a, then #778): never in the list above; added last, only by --host-runtime.
# They must stay last (S1-G closure C-N7), 003 before 004.
HOST_RUNTIME_MIGRATIONS=(
  core/supervision/sql/003_runtime_decisions_and_watch.sql
  # #778: connection alerts and the health mirror; needs 003's outbox, so it comes after it.
  core/supervision/sql/004_connection_alerts.sql
)
VERSION="mc-migrate partnership-1 connection-alerts-1 three-builders-1 occurrences-1 cube-13"
if [[ "${1:-}" == version && $# -eq 1 ]]; then echo "$VERSION"; exit 0; fi
HOST_RUNTIME=0
case "${2:-}" in
  "") ;;
  --host-runtime) HOST_RUNTIME=1; MIGRATIONS+=("${HOST_RUNTIME_MIGRATIONS[@]}") ;;
  *) echo "usage: $0 rehearse|apply [--host-runtime]" >&2; exit 2 ;;
esac
[[ $# -le 2 ]] || { echo "usage: $0 rehearse|apply [--host-runtime]" >&2; exit 2; }

log() { echo "mc-migrate: $*"; }
die() { echo "mc-migrate: REFUSED: $*" >&2; exit 2; }

for f in "${MIGRATIONS[@]}"; do test -f "$DIR/$f" || die "missing $DIR/$f"; done

owner_of() {   # the role that owns the existing Guild tables in container $1
  docker exec "$1" psql -U postgres -d "$DB" -Atc "select tableowner from pg_tables where schemaname='guild' and tablename='floor_messages'"
}

apply_all() {  # container $1: every migration, one transaction, as the Guild owner role
  local c="$1" role; role=$(owner_of "$c")
  [[ "$role" =~ ^[a-z_][a-z0-9_]{0,62}$ ]] || die "cannot read the Guild owner role"
  # Every lock wait in the one transaction is bounded, not only 002's and 003's (P1-a review SF1).
  local args=(-U postgres -d "$DB" -v ON_ERROR_STOP=1 --single-transaction -q -c "SET ROLE $role"
              -c "SET LOCAL lock_timeout = '5s'")
  for f in "${MIGRATIONS[@]}"; do args+=(-f "/mc-migrations/$f"); done
  docker exec "$c" rm -rf /mc-migrations
  docker cp "$DIR" "$c:/mc-migrations"
  # Most migrations carry their own BEGIN;/COMMIT;. Inside --single-transaction a COMMIT would end the outer
  # transaction partway (rehearsal, 26 Oct), so the copies lose those standalone lines: all or nothing, for real.
  docker exec "$c" find /mc-migrations -name '*.sql' -exec sed -i -E '/^[[:space:]]*(BEGIN|COMMIT)[[:space:]]*;[[:space:]]*$/d' {} +
  # (A function body's bare BEGIN ... END is not a transaction statement and is left alone.)
  if docker exec "$c" grep -rliE '^[[:space:]]*(BEGIN|COMMIT|ROLLBACK|END)[[:space:]]*(TRANSACTION|WORK)?[[:space:]]*;|START[[:space:]]+TRANSACTION' /mc-migrations >/dev/null; then
    die "a migration still controls its own transaction"
  fi
  # CREATE SCHEMA IF NOT EXISTS needs the database's CREATE right even when the schema exists, and the Guild owner role
  # does not hold it in prod (first apply, 26 Oct: refused, rolled back). For a schema that already exists the
  # statement is a no-op, so the copies drop it; a schema that does not exist yet is left in and fails loudly.
  local s
  for s in $(docker exec "$c" sh -c "grep -rhoiE '^[[:space:]]*CREATE SCHEMA IF NOT EXISTS [a-z_]+;' /mc-migrations" | awk '{print $6}' | tr -d ';' | sort -u); do
    if [[ "$(docker exec "$c" psql -U postgres -d "$DB" -Atc "select 1 from pg_namespace where nspname='$s'")" == "1" ]]; then
      docker exec "$c" find /mc-migrations -name '*.sql' -exec sed -i -E "/^[[:space:]]*CREATE SCHEMA IF NOT EXISTS $s;[[:space:]]*$/Id" {} +
    fi
  done
  docker exec "$c" psql "${args[@]}"
  docker exec "$c" rm -rf /mc-migrations
  log "applied ${#MIGRATIONS[@]} migrations in one transaction as role $role"
}

tables() { docker exec "$1" psql -U postgres -d "$DB" -Atc "select count(*) from pg_tables where schemaname='guild'"; }

verify_partnership() {  # container $1: every dispatcher 002 and 003 object is there, or the run is refused
  local c="$1" q
  q="select (select count(*) from information_schema.columns where table_schema='guild' and table_name='mc_delegations'
       and column_name='queue_seq') = 1
     and (select count(*) from information_schema.columns where table_schema='guild' and table_name='mc_task_operations'
       and column_name='approval_event') = 1
     and to_regclass('guild.mc_delegation_events') is not null and to_regclass('guild.mc_delegation_reservations') is not null
     and to_regclass('guild.mc_task_fences') is not null"
  [[ "$(docker exec "$c" psql -U postgres -d "$DB" -Atc "$q")" == "t" ]] || die "partnership objects missing after apply"
  log "partnership: dispatcher 002 and 003 objects present (mc_delegations has $(docker exec "$c" psql -U postgres -d "$DB" -Atc \
    "select count(*) from guild.mc_delegations") rows)"
}

verify_cube() {  # container $1: every step of the Agent Cube (occurrences 002 to 013) is there, or the run is refused
  local c="$1" q
  q="select (select count(*) from unnest(array['occurrence_callers', 'intake_held', 'expected_sources', 'obligations', 'status_passes',
       'owner_notices', 'incidents', 'read_audit', 'turn_records', 'effect_readings', 'judgments', 'outcomes', 'turn_tool_calls',
       'turn_cited', 'access_changes']) t where to_regclass('guild.' || t) is null) = 0
     and to_regclass('guild.occurrences_exchange_request') is not null
     and (select count(*) from pg_constraint where conrelid = to_regclass('guild.occurrences')
          and pg_get_constraintdef(oid) like '%handoff%') = 2
     and (select count(*) from pg_trigger where tgrelid = to_regclass('guild.occurrences')
          and tgname in ('access_readers', 'access_remembered')) = 2"
  [[ "$(docker exec "$c" psql -U postgres -d "$DB" -Atc "$q")" == "t" ]] || die "Agent Cube objects missing after apply"
  log "Agent Cube: the record's steps 002 to 013 present"
}

verify_host_runtime() {  # container $1: after --host-runtime, every supervision 003 and 004 object is there, or the run is refused
  local c="$1" q
  q="select to_regclass('guild.supervision_decision_messages') is not null and to_regclass('guild.supervision_contacts') is not null
     and to_regclass('guild.supervision_watch') is not null and to_regclass('guild.supervision_outbox') is not null
     and to_regclass('guild.supervision_connection_alerts') is not null and to_regclass('guild.supervision_connections') is not null
     and (select count(*) from pg_constraint where conrelid = 'guild.supervision_outbox'::regclass
          and conname = 'supervision_outbox_channel_check' and pg_get_constraintdef(oid) like '%''connection''%') = 1"
  [[ "$(docker exec "$c" psql -U postgres -d "$DB" -Atc "$q")" == "t" ]] || die "host runtime objects missing after apply"
  log "host runtime: supervision 003 and 004 objects present"
}

timed_apply() {  # container $1: apply_all, timed (the rehearsal's measure of 002's rewrite on a production-shaped copy)
  local start=$SECONDS
  if [[ "$HOST_RUNTIME" == "1" ]]; then
    log "host runtime opt-in: ${#MIGRATIONS[@]} migrations, the last two supervision 003 and 004"
  fi
  apply_all "$1"
  log "the one transaction took $((SECONDS - start)) s"
  verify_partnership "$1"
  verify_cube "$1"
  if [[ "$HOST_RUNTIME" == "1" ]]; then verify_host_runtime "$1"; fi
}

case "${1:-}" in
  rehearse)
    R=mc-migrate-rehearsal
    docker rm -f "$R" >/dev/null 2>&1 || true
    image=$(docker inspect --format '{{.Config.Image}}' "$PG")
    docker run -d --name "$R" --network none -e POSTGRES_HOST_AUTH_METHOD=trust "$image" >/dev/null
    trap 'docker rm -f "$R" >/dev/null 2>&1 || true' EXIT
    for _ in $(seq 1 30); do docker exec "$R" pg_isready -U postgres >/dev/null 2>&1 && break; sleep 2; done
    # Mirror prod's ownership exactly (database owned by postgres, objects by their real owners, grants restored): a
    # copy owned by the Guild role hid a missing database privilege on the first apply.
    for r in $(docker exec "$PG" psql -U postgres -Atc "select rolname from pg_roles where rolname !~ '^pg_' and rolname <> 'postgres'"); do
      docker exec "$R" psql -U postgres -qc "CREATE ROLE \"$r\"" >/dev/null 2>&1 || true
    done
    docker exec "$R" createdb -U postgres "$DB"
    docker exec "$PG" pg_dump -U postgres -Fc "$DB" | docker exec -i "$R" pg_restore -U postgres -d "$DB" 2>/dev/null || true
    log "copy owners: database $(docker exec "$R" psql -U postgres -Atc "select pg_get_userbyid(datdba) from pg_database where datname='$DB'"), CREATE for $(owner_of "$PG"): $(docker exec "$R" psql -U postgres -Atc "select has_database_privilege('$(owner_of "$PG")','$DB','CREATE')")"
    log "copy restored: $(tables "$R") guild tables (prod has $(tables "$PG"))"
    timed_apply "$R"
    log "after: $(tables "$R") guild tables"
    docker exec "$R" psql -U postgres -d "$DB" -Atc "select tablename from pg_tables where schemaname='guild' order by 1" | tr '\n' ' '; echo
    log "rehearsal copy deleted; prod untouched"
    ;;
  apply)
    install -d -m 0700 /opt/minimoi/backups
    b=/opt/minimoi/backups/mc-migrate-$(date -u +%Y%m%dT%H%M%SZ).dump
    ( umask 077; docker exec "$PG" pg_dump -U postgres -Fc "$DB" > "$b" )
    [[ -s "$b" ]] || die "backup is empty"
    log "backup $b ($(du -h "$b" | cut -f1))"
    timed_apply "$PG"
    log "prod now has $(tables "$PG") guild tables"
    ;;
  *) echo "usage: $0 rehearse|apply [--host-runtime] | version" >&2; exit 2;;
esac
