-- MiniMoi 1.4 door 3b. Additive; after 001–024. Names staging on the tutor-path
-- tables only. Historical migrations stay intact. Safe to run twice. Changes no row.
-- Serves TECHNICAL_PLAN_1_4_DOOR_v0.3 step 3b. Does not widen Board, handoffs,
-- proposals or taint.
BEGIN;

DO $$
DECLARE
    r record;
    item text;
    tables text[] := ARRAY[
        'guild.mc_tool_runtime',
        'guild.mc_tool_runtime_history',
        'guild.mc_tool_policy',
        'guild.mc_tool_portal_epoch',
        'guild.mc_tool_evidence',
        'guild.mc_tool_refusals'
    ];
BEGIN
    FOREACH item IN ARRAY tables LOOP
        IF to_regclass(item) IS NULL THEN
            CONTINUE;
        END IF;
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

ALTER TABLE guild.mc_tool_runtime
    ADD CONSTRAINT mc_tool_runtime_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));
ALTER TABLE guild.mc_tool_runtime_history
    ADD CONSTRAINT mc_tool_runtime_history_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));
ALTER TABLE guild.mc_tool_policy
    ADD CONSTRAINT mc_tool_policy_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));
ALTER TABLE guild.mc_tool_portal_epoch
    ADD CONSTRAINT mc_tool_portal_epoch_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));
ALTER TABLE guild.mc_tool_evidence
    ADD CONSTRAINT mc_tool_evidence_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));

DO $$
BEGIN
    IF to_regclass('guild.mc_tool_refusals') IS NOT NULL THEN
        EXECUTE $sql$
            ALTER TABLE guild.mc_tool_refusals
                ADD CONSTRAINT mc_tool_refusals_environment_check
                CHECK (environment IN ('dev', 'staging', 'prod'))
        $sql$;
    END IF;
END $$;

COMMIT;
