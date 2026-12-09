-- Migration 011: Add snoozed_until to guest_requests.
-- A snoozed request is skipped by Loop G's nudge check until the snooze expires.
-- Apply on EC2:
--   docker exec postgres-ai-agents psql -U minimoi personal_agents \
--     < domains/guild/db/migrations/011_guest_requests_snoozed_until.sql

ALTER TABLE guild.guest_requests
  ADD COLUMN IF NOT EXISTS snoozed_until TIMESTAMPTZ;
