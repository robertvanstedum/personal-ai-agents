-- Pillar 2 cube, Phase 1 slice 4 continued (INIT-2026-0038; contracts section 8): what a turn's tools did, which guidance the
-- platform gave it, and what its answer names. Adds two empty columns and two tables. Safe to re-run.
--
--   turn_tool_calls  one row for each tool call that belonged to a kept turn. Never what was asked for or what came back: the
--                    names of the arguments, the references among them, and of the result its state, length and fingerprint.
--                    Goes after 30 days with the rest of the detail.
--   turn_cited       the references the answer itself names. Not what it was handed, not what it opened, and no claim that
--                    these are all that influenced it.
BEGIN;
ALTER TABLE guild.turn_records ADD COLUMN IF NOT EXISTS role_revision text CHECK (length(role_revision) <= 128);  -- NULL: no evidence
ALTER TABLE guild.turn_records ADD COLUMN IF NOT EXISTS guidance_revisions text[] NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS guild.turn_tool_calls (
    reader         text NOT NULL,
    turn_id        text NOT NULL,
    seq            integer NOT NULL,
    tool           text NOT NULL CHECK (length(tool) BETWEEN 1 AND 64),
    operation      text CHECK (length(operation) <= 48),
    argument_names text[] NOT NULL,
    opened         text[] NOT NULL,
    status         text CHECK (length(status) <= 32),
    code           text CHECK (length(code) <= 64),
    ok             boolean,                                        -- NULL: its outcome is not known
    result_chars   integer NOT NULL,
    result_sha256  text NOT NULL CHECK (result_sha256 ~ '^[0-9a-f]{64}$'),
    started_at     timestamptz NOT NULL,
    ms             integer NOT NULL,
    PRIMARY KEY (reader, turn_id, seq),
    FOREIGN KEY (reader, turn_id) REFERENCES guild.turn_records ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS guild.turn_cited (
    reader  text NOT NULL,
    turn_id text NOT NULL,
    ref     text NOT NULL CHECK (length(ref) BETWEEN 1 AND 64),
    PRIMARY KEY (reader, turn_id, ref),
    FOREIGN KEY (reader, turn_id) REFERENCES guild.turn_records ON DELETE CASCADE
);
COMMIT;
