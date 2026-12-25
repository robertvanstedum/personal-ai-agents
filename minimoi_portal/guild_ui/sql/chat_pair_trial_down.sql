BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE guild.mc_turn_ledger, guild.mc_turn_barrier IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM guild.mc_turn_ledger WHERE state IN ('claimed','unknown'))
       OR EXISTS (SELECT FROM guild.mc_turn_barrier) THEN
        RAISE EXCEPTION 'drain and reconcile before rollback';
    END IF;
END $$;
CREATE UNIQUE INDEX mc_turn_ledger_one_claim_per_owner ON guild.mc_turn_ledger(principal) WHERE state='claimed';
DROP INDEX guild.mc_one_chat_claim, guild.mc_pair_first, guild.mc_pair_second;
DROP TRIGGER mc_assign_pair_slot ON guild.mc_turn_ledger;
DROP FUNCTION guild.mc_assign_pair_slot();
ALTER TABLE guild.mc_turn_ledger DROP COLUMN pair_slot;
ALTER TABLE guild.mc_turn_barrier DROP CONSTRAINT mc_turn_barrier_pkey, ADD PRIMARY KEY (principal);
DROP TRIGGER require_pair_writer ON guild.mc_turn_ledger;
DROP TRIGGER require_pair_writer ON guild.mc_turn_barrier;
DROP FUNCTION guild.require_pair_writer();
COMMIT;
