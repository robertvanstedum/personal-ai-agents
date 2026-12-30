-- Central information flow, step 0 (INIT-2026-0038, spec v0.2 sections 4, 6 and 12): one record of what happened, in
-- one envelope, that both partners read from their own place. Mediation only: nothing here says what a thing means.
--
--   occurrences         one row per thing that happened at one place and time. Never edited: a correction or a
--                       fuller copy is a new row that names the one it replaces (relations.replaces).
--   occurrence_readers  when each partner started reading. What happened more than a day before that is history
--                       for it: openable, never handed as news, however late it arrives.
--   occurrence_handed   what was handed to a partner on a turn it answered. Only this moves a partner's place.
--   occurrence_opened   what a partner opened whole. Kept apart from handed (spec section 6, point 2).
--   occurrence_sources  when each source was last heard from, so silence can be said.
--
-- ``sort`` is structural (what kind of record), never what it means. ``readers`` is who may see the row; it is
-- checked in every read, at the database. ``baseline`` marks what a source already held when it was first
-- connected: kept and openable, never handed as news.
-- Safe to re-run.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.occurrences (
    no          bigserial PRIMARY KEY,
    source      text NOT NULL CHECK (source IN ('exchange', 'note', 'file', 'presence')),
    source_id   text NOT NULL CHECK (length(source_id) BETWEEN 1 AND 600),
    revision    text NOT NULL DEFAULT '' CHECK (length(revision) <= 128),
    sort        text NOT NULL CHECK (sort IN ('message', 'note', 'file revision', 'run result', 'presence')),
    author      text NOT NULL DEFAULT '' CHECK (length(author) <= 64),
    recipient   text NOT NULL DEFAULT '' CHECK (length(recipient) <= 64),
    happened_at timestamptz,
    arrived_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    body        text NOT NULL DEFAULT '' CHECK (length(body) <= 64000),
    body_chars  integer NOT NULL DEFAULT 0 CHECK (body_chars >= 0),
    body_sha256 text CHECK (body_sha256 IS NULL OR body_sha256 ~ '^[0-9a-f]{64}$'),
    whole       boolean NOT NULL DEFAULT true,
    pointer     text NOT NULL DEFAULT '' CHECK (length(pointer) <= 800),
    relations   jsonb NOT NULL DEFAULT '{}'::jsonb,
    readers     text[] NOT NULL DEFAULT '{mc,cos}',
    baseline    boolean NOT NULL DEFAULT false,
    UNIQUE (source, source_id, revision)
);
CREATE INDEX IF NOT EXISTS occurrences_news ON guild.occurrences (no DESC) WHERE NOT baseline;
CREATE TABLE IF NOT EXISTS guild.occurrence_readers (
    reader     text PRIMARY KEY CHECK (reader IN ('mc', 'cos')),
    from_no    bigint NOT NULL DEFAULT 0,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
ALTER TABLE guild.occurrence_readers ALTER COLUMN from_no SET DEFAULT 0;
ALTER TABLE guild.occurrence_readers ADD COLUMN IF NOT EXISTS from_at timestamptz NOT NULL
    DEFAULT (clock_timestamp() - interval '24 hours');
CREATE TABLE IF NOT EXISTS guild.occurrence_handed (
    reader    text NOT NULL CHECK (reader IN ('mc', 'cos')),
    no        bigint NOT NULL REFERENCES guild.occurrences (no),
    handed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (reader, no)
);
CREATE TABLE IF NOT EXISTS guild.occurrence_opened (
    id        bigserial PRIMARY KEY,
    reader    text NOT NULL CHECK (reader IN ('mc', 'cos')),
    no        bigint NOT NULL REFERENCES guild.occurrences (no),
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS guild.occurrence_sources (
    source   text PRIMARY KEY CHECK (length(source) BETWEEN 1 AND 64),
    heard_at timestamptz NOT NULL
);
COMMIT;
