-- Pillar 2 cube, Phase 1 slice 6 (INIT-2026-0038; contracts section 7): what the owner was sent, and each time this
-- installation was not known to be well. Adds two tables; touches no other.
--
--   owner_notices   written BEFORE it is sent, as 'unknown'. A crash in between leaves 'unknown', which is never resent.
--   incidents       one open per cause. It stays after it is resolved.
-- Safe to re-run.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.owner_notices (
    id          bigserial PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    level       text NOT NULL CHECK (level IN ('test', 'fault')),
    reason_code text NOT NULL CHECK (reason_code ~ '^[a-z_]{1,64}$'),
    text        text NOT NULL CHECK (length(text) BETWEEN 1 AND 400),
    dedupe_key  text NOT NULL UNIQUE CHECK (length(dedupe_key) BETWEEN 1 AND 200),
    outcome     text NOT NULL DEFAULT 'unknown' CHECK (outcome IN ('sent', 'refused', 'unknown')),
    code        text NOT NULL DEFAULT '' CHECK (length(code) <= 64),
    attempts    integer NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS guild.incidents (
    id                bigserial PRIMARY KEY,
    cause             text NOT NULL CHECK (length(cause) BETWEEN 1 AND 64),
    first_detected_at timestamptz NOT NULL,
    impact            text NOT NULL CHECK (length(impact) <= 400),
    partners_told_at  timestamptz,
    resolved_at       timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS incidents_one_open ON guild.incidents (cause) WHERE resolved_at IS NULL;
COMMIT;
