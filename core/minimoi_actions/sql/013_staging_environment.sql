-- MiniMoi 1.4 door 3b. Additive; after 001–012. Names staging on grant and
-- receipt tables. Replaces known environment membership CHECKs after verifying
-- their definitions. Other CHECKs stay. Historical migrations stay intact.
-- Safe to run twice. Changes no row.
-- Serves TECHNICAL_PLAN_1_4_DOOR_v0.3 step 3b. Does not widen installation or standing.
BEGIN;

DO $$
DECLARE
    item record;
    def text;
    keys int[];
    env_att int;
    tbl regclass;
BEGIN
    FOR item IN SELECT * FROM (VALUES
        ('guild.mc_action_receipts', 'mc_action_receipts_environment_check'),
        ('guild.mc_action_grants', 'mc_action_grants_environment_check')
    ) AS t(rel, conname)
    LOOP
        tbl := item.rel::regclass;
        SELECT a.attnum INTO env_att
        FROM pg_attribute a
        WHERE a.attrelid = tbl AND a.attname = 'environment' AND NOT a.attisdropped;
        IF env_att IS NULL THEN
            RAISE EXCEPTION 'unexpected target definition: % has no environment column', item.rel;
        END IF;
        SELECT pg_get_constraintdef(c.oid), c.conkey INTO def, keys
        FROM pg_constraint c
        WHERE c.conrelid = tbl AND c.conname = item.conname AND c.contype = 'c';
        -- Compare PostgreSQL's full canonical definition. Additional values or
        -- predicates can carry policy and must never be silently discarded.
        IF def IS NULL OR keys IS DISTINCT FROM ARRAY[env_att]::int[]
           OR def NOT IN (
               $rule$CHECK ((environment = ANY (ARRAY['dev'::text, 'prod'::text])))$rule$,
               $rule$CHECK ((environment = ANY (ARRAY['dev'::text, 'staging'::text, 'prod'::text])))$rule$
           ) THEN
            RAISE EXCEPTION 'unexpected target definition for %.%: %', item.rel, item.conname, def;
        END IF;
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', tbl, item.conname);
    END LOOP;
END $$;

ALTER TABLE guild.mc_action_receipts
    ADD CONSTRAINT mc_action_receipts_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));
ALTER TABLE guild.mc_action_grants
    ADD CONSTRAINT mc_action_grants_environment_check
    CHECK (environment IN ('dev', 'staging', 'prod'));

COMMIT;
