-- Removes state 'joined'. Refused while any entry holds it: those entries are the record of which turn answered a line.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL minimoi.admission = 'split_v1';
DO $$
BEGIN
    IF EXISTS (SELECT FROM guild.mc_turn_ledger WHERE state = 'joined') THEN
        RAISE EXCEPTION 'entries in state joined exist; they are a record and are not rewritten';
    END IF;
END $$;
ALTER TABLE guild.mc_turn_ledger DROP CONSTRAINT IF EXISTS mc_turn_ledger_state_check;
ALTER TABLE guild.mc_turn_ledger ADD CONSTRAINT mc_turn_ledger_state_check CHECK (state IN
    ('queued', 'claimed', 'answered', 'failed', 'unknown', 'not_sent', 'cancelled', 'expired'));
COMMIT;
