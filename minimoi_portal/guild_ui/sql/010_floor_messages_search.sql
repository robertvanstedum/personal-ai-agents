-- MC recall searches every conversation's notes at once (#881). Without these indexes the search is still correct, as
-- a sequential scan: about 29 ms over staging's 4,469 notes (9 Dec 2026), rising to roughly a second at two years'
-- growth (100-200k notes).
--
-- * Trigram index on the note text: serves recall's "text ILIKE '%word%'" for every word of three or more characters.
--   Shorter words still filter correctly, from the rows the longer words select.
-- * created_at index: serves "newest first, LIMIT n" when the words are common.
--   Recall does not filter by author: a conversation's agent replies are part of what it finds.
--
-- Safe to re-run. Applied by hand per host, on the owner's word for production; it is not in
-- scripts/operations/mc_prod_db_migrate.sh's one-transaction list. That runner forbids CONCURRENTLY, and
-- CREATE EXTENSION needs a role allowed to create it in this database (pg_trgm is a trusted extension from
-- PostgreSQL 13: the database owner may).
-- Plain CREATE INDEX blocks writes to guild.floor_messages while it builds. That takes well under a second at
-- today's size. On a much larger table, build each index outside a transaction with
-- CREATE INDEX CONCURRENTLY IF NOT EXISTS ... instead.
--
-- Down: DROP INDEX IF EXISTS guild.floor_messages_text_trgm, guild.floor_messages_created;
--       (leave the extension; other objects may use it).

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX IF NOT EXISTS floor_messages_text_trgm ON guild.floor_messages USING gin (text gin_trgm_ops);
CREATE INDEX IF NOT EXISTS floor_messages_created ON guild.floor_messages (created_at DESC);
