-- Pair concurrency on a host that already has 011+013. Drop the split class
-- index so two typed claims can coexist. Non-typed work still holds both pair
-- slots. Fail-closed writer: a missing admission marker is refused.
-- Keep queued, unknown, and per-chat barriers. Refuse if any row is claimed.
-- Repeatable. Present as split_v1 while the trigger is rewritten.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL minimoi.admission = 'split_v1';
LOCK TABLE guild.mc_turn_ledger, guild.mc_turn_barrier IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT FROM guild.mc_turn_ledger WHERE state = 'claimed') THEN
        RAISE EXCEPTION 'resolve live claims before changing pair indexes';
    END IF;
    IF to_regclass('guild.mc_pair_first') IS NULL
       OR to_regclass('guild.mc_pair_second') IS NULL
       OR to_regclass('guild.mc_one_chat_claim') IS NULL THEN
        RAISE EXCEPTION 'pair indexes required';
    END IF;
END $$;

DROP INDEX IF EXISTS guild.mc_one_class_claim;

CREATE OR REPLACE FUNCTION guild.require_split_writer() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    marker text;
BEGIN
    marker := current_setting('minimoi.admission', true);
    IF marker IS DISTINCT FROM 'split_v1' AND marker IS DISTINCT FROM 'chat_pair_v1' THEN
        RAISE EXCEPTION 'stale admission writer';
    END IF;
    RETURN NULL;
END $$;

COMMIT;
