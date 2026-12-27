-- MiniMoi 1.4 door 3b. Additive; after 001–012. Names staging on grant and
-- receipt tables. Historical migrations stay intact. Safe to run twice. Changes no row.
-- Serves TECHNICAL_PLAN_1_4_DOOR_v0.3 step 3b. Does not widen installation or standing.
BEGIN;

DO $$
DECLARE
    r record;
    item text;
    tables text[] := ARRAY[
        'guild.mc_action_receipts',
        'guild.mc_action_grants'
    ];
BEGIN
    FOREACH item IN ARRAY tables LOOP
        FOR r IN
            SELECT c.conname, c.conrelid::regclass AS tbl
            FROM pg_constraint c
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
            WHERE c.conrelid = item::regclass
              AND c.contype = 'c'
              AND a.attname = 'environment'
        LOOP
            EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', r.tbl, r.conname);
        END LOOP;
    END LOOP;
END $$;

ALTER TABLE guild.mc_action_receipts
    ADD CONSTRAINT mc_action_receipts_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));
ALTER TABLE guild.mc_action_grants
    ADD CONSTRAINT mc_action_grants_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));

COMMIT;
