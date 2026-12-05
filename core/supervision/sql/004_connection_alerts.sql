-- Build supervision, #778: Master Craftsman is the first line for agent connection failures. Additive and idempotent:
-- two new tables and one widened check, nothing dropped but that check, no row rewritten. Applying 001-003 and this
-- again changes nothing. Needs 003 (the supervisor's outbox).
-- * supervision_connection_alerts: each change to or from failing a Mac connection manager recorded
--   (core/agent_requests/connection.py, alerts.jsonl), carried up by the Mac sync. Written once per (agent, alert,
--   status) together with its Telegram in the outbox (one transaction). Master Craftsman's note in its chat is recorded
--   once read back (note_kept_at); the acknowledgement goes down to the Mac only after the note is kept and the Telegram
--   went out (acked_to_mac_at), so the Mac's own 5-minute Telegram stands down only then.
-- * supervision_connections: each agent's latest health as the Mac sync last carried it, with when it arrived, so
--   Master Craftsman answers "is it working?" from a record with an age, never from a guess.
-- * the outbox's channel check gains 'connection'.
-- Lock: widening the check takes ACCESS EXCLUSIVE on guild.supervision_outbox for a moment; SET LOCAL bounds the wait.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS guild.supervision_connection_alerts (
    agent            text NOT NULL CHECK (agent IN ('claude-code', 'codex')),
    alert_id         text NOT NULL CHECK (alert_id ~ '^[0-9a-f]{12}$'),
    status           text NOT NULL CHECK (status IN ('failing', 'recovered')),
    reason           text NOT NULL CHECK (length(reason) <= 600),
    text             text NOT NULL CHECK (length(text) <= 600),
    at               timestamptz NOT NULL,
    mac_sent         text NOT NULL DEFAULT '' CHECK (mac_sent ~ '^[a-z_]{0,20}$'),
    detail           jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(detail) = 'object'),
    received_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    note_key         text NOT NULL CHECK (length(note_key) BETWEEN 1 AND 200),
    note_kept_at     timestamptz,
    note_conversation text CHECK (note_conversation IS NULL OR length(note_conversation) <= 64),
    telegram_key     text CHECK (telegram_key IS NULL OR length(telegram_key) BETWEEN 1 AND 200),
    acked_to_mac_at  timestamptz,
    PRIMARY KEY (agent, alert_id, status)
);
CREATE INDEX IF NOT EXISTS supervision_connection_alerts_unkept
    ON guild.supervision_connection_alerts (received_at) WHERE note_kept_at IS NULL;
CREATE INDEX IF NOT EXISTS supervision_connection_alerts_unacked
    ON guild.supervision_connection_alerts (received_at) WHERE acked_to_mac_at IS NULL;
CREATE INDEX IF NOT EXISTS supervision_connection_alerts_latest
    ON guild.supervision_connection_alerts (agent, at DESC);

CREATE TABLE IF NOT EXISTS guild.supervision_connections (
    agent        text PRIMARY KEY CHECK (agent IN ('claude-code', 'codex')),
    doc          jsonb NOT NULL CHECK (jsonb_typeof(doc) = 'object'),
    received_at  timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- 003's channel check, widened. The old check is dropped only while it lacks 'connection', so a second run finds the
-- wide one and does nothing.
DO $$
DECLARE c record;
BEGIN
  FOR c IN SELECT k.conname FROM pg_constraint k
           JOIN pg_attribute a ON a.attrelid = k.conrelid AND k.conkey = ARRAY[a.attnum]
           WHERE k.conrelid = 'guild.supervision_outbox'::regclass AND k.contype = 'c' AND a.attname = 'channel'
             AND pg_get_constraintdef(k.oid) NOT LIKE '%''connection''%'
  LOOP
    EXECUTE format('ALTER TABLE guild.supervision_outbox DROP CONSTRAINT %I', c.conname);
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'guild.supervision_outbox'::regclass
                 AND conname = 'supervision_outbox_channel_check') THEN
    ALTER TABLE guild.supervision_outbox ADD CONSTRAINT supervision_outbox_channel_check
      CHECK (channel IN ('staging_watch', 'runtime_link', 'connection'));
  END IF;
END $$;
COMMIT;
