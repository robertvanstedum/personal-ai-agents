-- Migration 011: guild.guest_requests.snoozed_until (#821).
-- The owner can snooze a pending guest request on /guild/operate; Chief of Staff's hourly
-- guest reminder (Loop G) skips it until this time passes. NULL = not snoozed.
-- Idempotent: safe to run more than once. The code works before it is applied (no snooze).
ALTER TABLE guild.guest_requests ADD COLUMN IF NOT EXISTS snoozed_until TIMESTAMPTZ;
