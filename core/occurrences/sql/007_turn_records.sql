-- Pillar 2 cube, Phase 1 slice 4 (INIT-2026-0038; contracts section 8): one row for each partner turn, and for 30 days the
-- block the record gave that turn. The owner's words and the reply's words are never here: only the reply's length and
-- fingerprint. A Private chat has no row. Adds two tables. Safe to re-run.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.turn_records (
    turn_id           text NOT NULL CHECK (length(turn_id) BETWEEN 1 AND 128),
    reader            text NOT NULL CHECK (reader IN ('mc', 'cos')),
    conversation      text NOT NULL CHECK (length(conversation) BETWEEN 1 AND 128),
    started_at        timestamptz NOT NULL,
    finished_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    outcome           text NOT NULL CHECK (outcome IN ('answered', 'cut_off', 'stopped', 'failed')),
    model_requested   text CHECK (length(model_requested) <= 200),     -- NULL: not known
    model_served      text CHECK (length(model_served) <= 200),        -- NULL: no evidence, never the requested one instead
    handed_refs       text[] NOT NULL DEFAULT '{}',
    handed_sha256     text NOT NULL CHECK (handed_sha256 ~ '^[0-9a-f]{64}$'),
    handed_chars      integer NOT NULL,
    detail_expired_at timestamptz,
    reply_sha256      text CHECK (reply_sha256 ~ '^[0-9a-f]{64}$'),
    reply_chars       integer,
    PRIMARY KEY (reader, turn_id)
);
CREATE INDEX IF NOT EXISTS turn_records_finished ON guild.turn_records (finished_at);
CREATE TABLE IF NOT EXISTS guild.turn_handed (
    reader     text NOT NULL,
    turn_id    text NOT NULL,
    seq        integer NOT NULL,
    block_name text NOT NULL CHECK (length(block_name) BETWEEN 1 AND 64),
    text       text NOT NULL CHECK (length(text) <= 20000),
    PRIMARY KEY (reader, turn_id, seq),
    FOREIGN KEY (reader, turn_id) REFERENCES guild.turn_records ON DELETE CASCADE
);
COMMIT;
