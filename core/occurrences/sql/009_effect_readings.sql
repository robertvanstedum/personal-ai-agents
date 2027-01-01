-- Pillar 2 cube, Phase 1 (INIT-2026-0038; contracts section 6): what an approval system whose own record is outside this
-- database last answered about its unconfirmed effects. One row for each system, replaced at every reading. Counts and
-- times only. Adds one table. Safe to re-run.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.effect_readings (
    system      text PRIMARY KEY CHECK (length(system) BETWEEN 1 AND 64),
    read_at     timestamptz NOT NULL,
    complete    boolean NOT NULL,                                 -- false: it holds entries it did not count for this caller
    unconfirmed integer NOT NULL CHECK (unconfirmed >= 0),
    oldest_at   timestamptz,
    CHECK ((unconfirmed = 0) = (oldest_at IS NULL))
);
COMMIT;
