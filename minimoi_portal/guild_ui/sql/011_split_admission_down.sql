-- Isolated candidate only. Stop admission and drain workers before either direction.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE guild.mc_turn_ledger IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM guild.mc_turn_ledger WHERE state IN ('claimed', 'unknown')) THEN
        RAISE EXCEPTION 'resolve live and uncertain claims before changing admission';
    END IF;
END $$;

CREATE UNIQUE INDEX mc_turn_ledger_one_claim_per_owner ON guild.mc_turn_ledger (principal)
    WHERE state = 'claimed';
DROP INDEX guild.mc_one_class_claim;
DROP INDEX guild.mc_one_chat_claim;
DROP TRIGGER require_split_writer ON guild.mc_turn_ledger;
DROP TRIGGER require_split_writer ON guild.mc_turn_barrier;
DROP FUNCTION guild.require_split_writer();
COMMIT;
