-- Pillar 2 cube, Phase 1 slice 2b (INIT-2026-0038): find an exchange by the request it belongs to. Without this the
-- five-minute comparison of what is owed reads the whole record once for every open request: on staging, 328 requests
-- and 7,600 rows, 11 seconds against the record's limit of 8, so it was cancelled and closed nothing, every time.
-- Adds one index. Safe to re-run.
BEGIN;
CREATE INDEX IF NOT EXISTS occurrences_exchange_request ON guild.occurrences ((relations->>'request'), happened_at)
    WHERE source = 'exchange';
COMMIT;
