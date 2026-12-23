-- A held line that was answered together with the lines before it (specs/in-flight-notes.md, section 5).
-- Its ledger entry ends in state 'joined' and names the turn that took it (outcome.joined_to). That turn lists its
-- lines (outcome.lines). Nothing is sent or changed by this migration. Repeatable.
-- Without it, the ledger refuses the new state and each held line is answered by itself, as before.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL minimoi.admission = 'split_v1';
ALTER TABLE guild.mc_turn_ledger DROP CONSTRAINT IF EXISTS mc_turn_ledger_state_check;
ALTER TABLE guild.mc_turn_ledger ADD CONSTRAINT mc_turn_ledger_state_check CHECK (state IN
    ('queued', 'claimed', 'answered', 'failed', 'unknown', 'not_sent', 'cancelled', 'expired', 'joined'));
COMMIT;
