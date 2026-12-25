-- Before a release that brings per-chat pauses to a host whose running portal still keeps one pause per owner
-- (specs/mm13-path2.md, section 19). It adds what the new portal reads and keeps the key the old one writes with, so
-- both work on it: the old portal's INSERT names no conversation and needs the key (principal) for its ON CONFLICT.
-- What the new portal cannot do yet: hold a second paused chat of one owner. That needs 012, which must therefore run
-- soon after the new portal does. Repeatable; changes no pause.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE guild.mc_turn_barrier IN ACCESS EXCLUSIVE MODE;
ALTER TABLE guild.mc_turn_barrier ADD COLUMN IF NOT EXISTS conversation_id text;
UPDATE guild.mc_turn_barrier b
   SET conversation_id = l.conversation_id
  FROM guild.mc_turn_ledger l
 WHERE b.ledger_id = l.id
   AND b.conversation_id IS NULL;
-- The new portal's ON CONFLICT (principal, conversation_id) is refused without a unique index on exactly these two.
CREATE UNIQUE INDEX IF NOT EXISTS mc_turn_barrier_chat ON guild.mc_turn_barrier (principal, conversation_id);
COMMIT;
