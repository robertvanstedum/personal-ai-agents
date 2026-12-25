-- Takes 012_pause_per_chat_before.sql back: the table as migration 007 made it. Only while the old portal runs; the new
-- one reads this column on every message. No pause is lost: the conversation is still on the ledger entry it names.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE guild.mc_turn_barrier IN ACCESS EXCLUSIVE MODE;
DROP INDEX IF EXISTS guild.mc_turn_barrier_chat;
ALTER TABLE guild.mc_turn_barrier DROP COLUMN IF EXISTS conversation_id;
COMMIT;
