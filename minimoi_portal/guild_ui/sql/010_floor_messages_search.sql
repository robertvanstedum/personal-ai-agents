-- MC recall searches every conversation's notes at once (#881): an ILIKE '%word%' per word, which the trigram index
-- serves. Without these indexes the search is still correct, as a sequential scan (29 ms over staging's 4,469 notes
-- on 9 Dec 2026; roughly a second at two years' growth).
--
-- These are exactly the statements the owner approved and that were applied on staging on 9 Dec 2026 (pg_trgm 1.6;
-- staging measured 1.75 ms for a two-word search with them). Production gets them from the owner by hand.
--
-- Run with psql, one statement at a time, outside a transaction: CREATE INDEX CONCURRENTLY cannot run in a
-- transaction block. That is also why this file is not in scripts/operations/mc_prod_db_migrate.sh, whose run is one
-- transaction. CREATE EXTENSION needs a role allowed to create it in this database. pg_trgm is a trusted extension
-- from PostgreSQL 13, so the database owner may.
-- Safe to re-run: every statement is IF NOT EXISTS, so it does nothing on staging. If a CONCURRENTLY build fails
-- halfway it leaves an INVALID index. Drop it before running this again.
--
-- floor_messages_author_created is not used by recall's query (recall does not filter by author: a conversation's agent
-- replies are part of what it finds). It was approved and applied with the trigram index, so it is recorded here too.
--
-- Down: DROP INDEX CONCURRENTLY IF EXISTS guild.floor_messages_text_trgm;
--       DROP INDEX CONCURRENTLY IF EXISTS guild.floor_messages_author_created;
--       (leave the extension; other objects may use it).

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX CONCURRENTLY IF NOT EXISTS floor_messages_text_trgm ON guild.floor_messages USING gin (text gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS floor_messages_author_created ON guild.floor_messages (author, created_at DESC);
