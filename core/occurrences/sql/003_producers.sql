-- Pillar 2 cube, Phase 1 slice 2 (INIT-2026-0038; contracts section 1): what happens on the server joins the record with
-- no Mac and no session. Widens the two lists of 001 and adds two tables. No row of the record is touched.
--
--   intake_held       the same item arriving again and differing in anything: its words, author, recipient, time, links
--                     or who may read it. The first stays, the second is not taken in, and ``differs`` names what did.
--                     The digests are of the whole item, not only of its words.
--   expected_sources  what should be heard from, and how long it may be silent. Set here, never by what arrives, so a
--                     source that goes silent cannot drop out of the status.
-- Safe to re-run, also after 013: a word allowed later stands here too, or its entries would stop this step.
BEGIN;
ALTER TABLE guild.occurrences DROP CONSTRAINT IF EXISTS occurrences_source_check;
ALTER TABLE guild.occurrences ADD CONSTRAINT occurrences_source_check CHECK (source IN
    ('exchange', 'note', 'file', 'presence', 'release', 'job', 'guard', 'backup', 'session-note', 'status', 'handoff'));
ALTER TABLE guild.occurrences DROP CONSTRAINT IF EXISTS occurrences_sort_check;
ALTER TABLE guild.occurrences ADD CONSTRAINT occurrences_sort_check CHECK (sort IN
    ('message', 'note', 'file revision', 'run result', 'presence', 'release', 'job health', 'guard result',
     'backup result', 'status', 'handoff entry'));
CREATE TABLE IF NOT EXISTS guild.intake_held (
    source       text NOT NULL CHECK (length(source) BETWEEN 1 AND 64),
    source_id    text NOT NULL CHECK (length(source_id) BETWEEN 1 AND 600),
    revision     text NOT NULL DEFAULT '' CHECK (length(revision) <= 128),
    first_sha256 text NOT NULL CHECK (first_sha256 ~ '^[0-9a-f]{64}$'),
    new_sha256   text NOT NULL CHECK (new_sha256 ~ '^[0-9a-f]{64}$'),
    differs      text[] NOT NULL,
    arrived_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (source, source_id, revision, new_sha256)
);
CREATE TABLE IF NOT EXISTS guild.expected_sources (
    source   text PRIMARY KEY CHECK (length(source) BETWEEN 1 AND 64),
    bound_s  integer NOT NULL CHECK (bound_s BETWEEN 60 AND 2592000),
    required boolean NOT NULL DEFAULT true
);
-- The Mac sleeps, so its silence is said and is not by itself a fault. The producers run on the server and must be heard.
INSERT INTO guild.expected_sources (source, bound_s, required) VALUES
    ('mac-sync', 86400, false), ('producer:release', 600, true), ('producer:job', 600, true),
    ('producer:backup', 600, true), ('producer:guard', 900, true)
ON CONFLICT (source) DO NOTHING;
COMMIT;
