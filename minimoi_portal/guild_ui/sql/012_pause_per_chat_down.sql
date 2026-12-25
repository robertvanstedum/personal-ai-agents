-- Takes 012 back to the state that both portals work on (012_pause_per_chat_before.sql), before an older portal starts.
-- One pause per owner fits there, so of several paused chats the oldest pause stays, as the older portal itself would
-- have kept it. The others are dropped here; their turns stay 'failed' or 'unknown' on the ledger.
-- Not for a host with 011: its writer check and per-chat claims belong together with 012.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE guild.mc_turn_barrier IN ACCESS EXCLUSIVE MODE;
DELETE FROM guild.mc_turn_barrier b
 USING guild.mc_turn_barrier k
 WHERE k.principal = b.principal
   AND (k.created_at, k.ledger_id) < (b.created_at, b.ledger_id);
ALTER TABLE guild.mc_turn_barrier DROP CONSTRAINT mc_turn_barrier_pkey;
ALTER TABLE guild.mc_turn_barrier ADD PRIMARY KEY (principal);
ALTER TABLE guild.mc_turn_barrier ALTER COLUMN conversation_id DROP NOT NULL;
CREATE UNIQUE INDEX mc_turn_barrier_chat ON guild.mc_turn_barrier (principal, conversation_id);
COMMIT;
