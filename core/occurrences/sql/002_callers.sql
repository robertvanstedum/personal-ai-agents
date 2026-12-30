-- Pillar 2 cube, Phase 1 slice 1 (INIT-2026-0038; contracts section 2): who wrote each occurrence, as far as it could be
-- checked. Beside the record, not in it: guild.occurrences and its rows are untouched, and with no key file configured
-- neither table is written.
--
--   occurrence_callers  what the seal check said about a row that is in the record.
--   intake_refused      an item that was not taken in, and why. Never its words. Refused again: counted, not repeated.
-- Safe to re-run.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.occurrence_callers (
    no         bigint PRIMARY KEY REFERENCES guild.occurrences (no),
    state      text NOT NULL CHECK (state IN ('verified', 'relayed', 'claimed')),
    caller     text NOT NULL DEFAULT '' CHECK (length(caller) <= 64),
    kid        text NOT NULL DEFAULT '' CHECK (length(kid) <= 64),
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS guild.intake_refused (
    source    text NOT NULL CHECK (length(source) BETWEEN 1 AND 64),
    source_id text NOT NULL CHECK (length(source_id) BETWEEN 1 AND 600),
    revision  text NOT NULL DEFAULT '' CHECK (length(revision) <= 128),
    reason    text NOT NULL CHECK (length(reason) BETWEEN 1 AND 64),
    caller    text NOT NULL DEFAULT '' CHECK (length(caller) <= 64),
    first_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    times     integer NOT NULL DEFAULT 1,
    PRIMARY KEY (source, source_id, revision)
);
COMMIT;
