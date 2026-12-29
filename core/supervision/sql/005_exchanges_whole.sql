-- Central information flow, step A (INIT-2026-0038, spec v0.2 sections 4 and 12): the agents' exchanges are kept whole.
-- Before this the Mac cut each ask and reply to 600 characters and this table refused anything longer, so a partner
-- could never recover the rest. Now the text is the whole original, with its length and digest as the Mac measured
-- them; ``cut`` is true only when the original was longer than one call may carry, and the row then says so.
-- ``rel`` holds the request's own links (work thread, conversation), as the ledger wrote them: no meaning is added.
-- Safe to re-run. Rows stored before this keep sha256 NULL: their text may be a 600-character cut.
BEGIN;
ALTER TABLE guild.supervision_exchanges DROP CONSTRAINT IF EXISTS supervision_exchanges_text_check;
ALTER TABLE guild.supervision_exchanges ADD CONSTRAINT supervision_exchanges_text_check CHECK (length(text) <= 64000);
ALTER TABLE guild.supervision_exchanges ADD COLUMN IF NOT EXISTS chars integer CHECK (chars IS NULL OR chars >= 0);
ALTER TABLE guild.supervision_exchanges ADD COLUMN IF NOT EXISTS sha256 text CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$');
ALTER TABLE guild.supervision_exchanges ADD COLUMN IF NOT EXISTS cut boolean;
ALTER TABLE guild.supervision_exchanges ADD COLUMN IF NOT EXISTS rel jsonb;
COMMIT;
