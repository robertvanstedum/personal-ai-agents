-- Migration 011: Add snoozed_until to guild.guest_requests (#821).
-- Idempotent: safe to run more than once.
-- A snoozed request is skipped by the Loop G nudge until the timestamp passes.

ALTER TABLE guild.guest_requests ADD COLUMN IF NOT EXISTS snoozed_until TIMESTAMPTZ;
