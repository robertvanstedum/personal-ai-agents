-- Pillar 2 cube, Phase 1 slice 8 (INIT-2026-0038; build plan section 4): what was decided, judged or learned, what it rested
-- on, and what came of it. Each row names the note that says so and copies none of its words, so who may read a judgment is
-- who may read that note. Adds three tables; the notes register and guild.occurrences are untouched. Safe to re-run.
--
--   judgments         one row for each note whose writer marked it as a decision, an assessment or a lesson. said_by is the
--                     writer's claim. replaces: the ids of the notes it replaces, as its writer named them.
--   judgment_grounds  what its writer said it rests on: a note or a request, named by its own id. occurrence_id is filled in
--                     once that item is in this record; empty means it is not here, never that there was no ground.
--   outcomes          what a later note says came of it.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.judgments (
    id          bigserial PRIMARY KEY,
    source      text NOT NULL CHECK (source IN ('note')),
    source_id   text NOT NULL CHECK (length(source_id) BETWEEN 1 AND 600),
    kind        text NOT NULL CHECK (kind IN ('decision', 'assessment', 'lesson')),
    said_by     text NOT NULL CHECK (length(said_by) <= 64),
    recorded_by text NOT NULL CHECK (length(recorded_by) <= 64),
    happened_at timestamptz,
    arrived_at  timestamptz NOT NULL,
    stated_in   bigint NOT NULL UNIQUE REFERENCES guild.occurrences (no),
    replaces    text[] NOT NULL DEFAULT '{}',
    UNIQUE (source, source_id)
);
CREATE TABLE IF NOT EXISTS guild.judgment_grounds (
    judgment_id   bigint NOT NULL REFERENCES guild.judgments (id),
    ref           text NOT NULL CHECK (length(ref) BETWEEN 1 AND 64),
    occurrence_id bigint REFERENCES guild.occurrences (no),
    PRIMARY KEY (judgment_id, ref)
);
CREATE TABLE IF NOT EXISTS guild.outcomes (
    id            bigserial PRIMARY KEY,
    judgment_id   bigint NOT NULL REFERENCES guild.judgments (id),
    observed_at   timestamptz,
    arrived_at    timestamptz NOT NULL,
    occurrence_id bigint NOT NULL REFERENCES guild.occurrences (no),
    UNIQUE (occurrence_id)
);
CREATE INDEX IF NOT EXISTS outcomes_of ON guild.outcomes (judgment_id);
COMMIT;
