-- Pair slots on top of 011 split admission. Do not use chat_pair_trial.sql on a
-- host that already has 011 (that file is unsplit-only and drains the ledger).
-- Keep queued, unknown, and per-chat barriers. Refuse if any row is claimed.
-- Repeatable. require_split_writer is live, so this session presents as split_v1.
-- After commit, TurnLedger(pair=True) may set minimoi.admission = chat_pair_v1.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL minimoi.admission = 'split_v1';
LOCK TABLE guild.mc_turn_ledger, guild.mc_turn_barrier IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT FROM guild.mc_turn_ledger WHERE state = 'claimed') THEN
        RAISE EXCEPTION 'resolve live claims before adding pair slots';
    END IF;
    IF to_regclass('guild.mc_one_chat_claim') IS NULL
       OR to_regclass('guild.mc_one_class_claim') IS NULL THEN
        RAISE EXCEPTION 'split indexes required';
    END IF;
END $$;

ALTER TABLE guild.mc_turn_ledger ADD COLUMN IF NOT EXISTS pair_slot smallint;

ALTER TABLE guild.mc_turn_ledger DROP CONSTRAINT IF EXISTS mc_valid_slot;
ALTER TABLE guild.mc_turn_ledger ADD CONSTRAINT mc_valid_slot CHECK (
    CASE WHEN state = 'claimed' AND kind = 'typed'
         THEN pair_slot IS NOT NULL AND pair_slot IN (1, 2)
         ELSE pair_slot IS NULL END);

CREATE OR REPLACE FUNCTION guild.require_split_writer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('minimoi.admission', true) NOT IN ('split_v1', 'chat_pair_v1') THEN
        RAISE EXCEPTION 'stale admission writer';
    END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION guild.mc_assign_pair_slot() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.state <> 'claimed' OR NEW.kind <> 'typed' THEN
        NEW.pair_slot := NULL;
    ELSIF TG_OP = 'UPDATE' AND OLD.state = 'claimed' AND OLD.kind = 'typed' THEN
        NEW.pair_slot := OLD.pair_slot;
    ELSE
        NEW.pair_slot := CASE WHEN EXISTS (
            SELECT FROM guild.mc_turn_ledger
             WHERE principal = NEW.principal AND pair_slot = 1
        ) THEN 2 ELSE 1 END;
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS mc_assign_pair_slot ON guild.mc_turn_ledger;
CREATE TRIGGER mc_assign_pair_slot
    BEFORE INSERT OR UPDATE ON guild.mc_turn_ledger
    FOR EACH ROW EXECUTE FUNCTION guild.mc_assign_pair_slot();

CREATE UNIQUE INDEX IF NOT EXISTS mc_pair_first ON guild.mc_turn_ledger (principal)
    WHERE state = 'claimed' AND (kind <> 'typed' OR pair_slot = 1);
CREATE UNIQUE INDEX IF NOT EXISTS mc_pair_second ON guild.mc_turn_ledger (principal)
    WHERE state = 'claimed' AND (kind <> 'typed' OR pair_slot = 2);

COMMIT;
