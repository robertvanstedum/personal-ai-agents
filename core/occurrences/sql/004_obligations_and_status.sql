-- Pillar 2 cube, Phase 1 slices 2b and 5 (INIT-2026-0038; contracts sections 5 and 6): what is owed, and whether this
-- installation is well. Adds four tables; touches no other. The ask itself stays where it was made; a row here names it.
--
--   obligations     one row per ask and edition of its terms. closing_ref is the occurrence that closed it: proof for
--                   'met', the withdrawal for the other two. A receipt is never one.
--   verifier_runs   each comparison of what is owed with what arrived: when, and what it found.
--   status_passes   each dated status, so "since when" can be answered.
-- Safe to re-run.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.obligations (
    source         text NOT NULL CHECK (source IN ('exchange')),
    ask_id         text NOT NULL CHECK (length(ask_id) BETWEEN 1 AND 600),
    revision       integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    ask_ref        bigint NOT NULL REFERENCES guild.occurrences (no),
    goal           text NOT NULL CHECK (length(goal) <= 300),
    asked_by       text NOT NULL CHECK (length(asked_by) <= 64),
    owed_by        text NOT NULL CHECK (length(owed_by) <= 64),
    asked_at       timestamptz NOT NULL,
    accepted_at    timestamptz,
    accepted_by    text,
    accepted_ref   bigint REFERENCES guild.occurrences (no),
    expected_proof text NOT NULL DEFAULT 'a result on this request from who owes it',
    review_at      timestamptz,
    state          text NOT NULL DEFAULT 'open'
                   CHECK (state IN ('open', 'overdue', 'met', 'closed_without_result', 'withdrawn')),
    closing_ref    bigint REFERENCES guild.occurrences (no),
    closed_by      text,
    closed_at      timestamptz,
    readers        text[] NOT NULL,
    recorded_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (source, ask_id, revision),
    CHECK ((state IN ('open', 'overdue')) = (closing_ref IS NULL)),
    CHECK ((closing_ref IS NULL) = (closed_by IS NULL) AND (closing_ref IS NULL) = (closed_at IS NULL)),
    CHECK ((accepted_at IS NULL) = (accepted_ref IS NULL) AND (accepted_at IS NULL) = (accepted_by IS NULL))
);
CREATE INDEX IF NOT EXISTS obligations_owed ON guild.obligations (asked_at) WHERE state IN ('open', 'overdue');
CREATE TABLE IF NOT EXISTS guild.verifier_runs (
    run_id      bigserial PRIMARY KEY,
    started_at  timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    clean       boolean NOT NULL,
    findings    jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS guild.status_passes (
    id    bigserial PRIMARY KEY,
    as_of timestamptz NOT NULL,
    well  boolean,
    doc   jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS status_passes_newest ON guild.status_passes (as_of DESC);
COMMIT;
