-- Pillar 2 cube, Phase 1 slice 3 (INIT-2026-0038; contracts section 4): each time a partner asks for an original, what was
-- asked and what came of it. Beside the record; no partner tool reads it. To the partner, 'absent' and 'denied' are the
-- same answer; here they are told apart. No words of the original are kept. Adds one table. Safe to re-run.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.read_audit (
    id      bigserial PRIMARY KEY,
    reader  text NOT NULL CHECK (reader IN ('mc', 'cos')),
    ref     text NOT NULL CHECK (length(ref) BETWEEN 1 AND 64),
    page    integer NOT NULL CHECK (page > 0),
    outcome text NOT NULL CHECK (outcome IN ('served', 'absent', 'denied')),
    at      timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS read_audit_at ON guild.read_audit (at DESC);
COMMIT;
