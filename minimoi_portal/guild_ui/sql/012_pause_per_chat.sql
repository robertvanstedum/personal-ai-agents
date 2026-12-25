-- Pause and Continue are per conversation. A failed or unknown turn holds
-- that chat only. Other chats stay sendable. Shared provider caps still
-- refuse the chat the owner sends in.
-- Repeatable. Staging 011's require_split_writer fires on UPDATE/DELETE, so
-- this session must present as a split writer.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL minimoi.admission = 'split_v1';
LOCK TABLE guild.mc_turn_ledger, guild.mc_turn_barrier IN ACCESS EXCLUSIVE MODE;

ALTER TABLE guild.mc_turn_barrier ADD COLUMN IF NOT EXISTS conversation_id text;
UPDATE guild.mc_turn_barrier b
   SET conversation_id = l.conversation_id
  FROM guild.mc_turn_ledger l
 WHERE b.ledger_id = l.id
   AND b.conversation_id IS NULL;
DELETE FROM guild.mc_turn_barrier WHERE conversation_id IS NULL;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'guild.mc_turn_barrier'::regclass
           AND conname = 'mc_turn_barrier_pkey'
           AND array_length(conkey, 1) = 1
    ) THEN
        ALTER TABLE guild.mc_turn_barrier ALTER COLUMN conversation_id SET NOT NULL;
        ALTER TABLE guild.mc_turn_barrier DROP CONSTRAINT mc_turn_barrier_pkey;
        ALTER TABLE guild.mc_turn_barrier ADD PRIMARY KEY (principal, conversation_id);
    END IF;
END $$;

-- Only a host that went through 012_pause_per_chat_before.sql has it; the key above now does its work.
DROP INDEX IF EXISTS guild.mc_turn_barrier_chat;

COMMIT;
