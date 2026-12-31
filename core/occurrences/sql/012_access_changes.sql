-- Pillar 2 cube, Phase 1 slice 9 (INIT-2026-0038; contracts section 10): every change of who may read or do something is
-- numbered here, each number sealed with the one before it, so that a database restored to an earlier moment can be told from
-- the one that was lost. A copy is kept outside the database (core/cube/restore.py). Adds one table and triggers. Safe to
-- re-run; run it again where guild.mc_action_grants is made later.
-- The functions run as their owner: whoever may withdraw access need not be able to write, or change, this record of it.
BEGIN;
CREATE TABLE IF NOT EXISTS guild.access_changes (
    no    bigint PRIMARY KEY,                                      -- without gaps: one more than the last
    at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind  text NOT NULL CHECK (kind IN ('readers', 'revoked')),
    key   text NOT NULL,                                           -- names the entry or the grant; never its words
    chain text NOT NULL CHECK (chain ~ '^[0-9a-f]{64}$')
);
CREATE INDEX IF NOT EXISTS access_changes_entry
    ON guild.access_changes ((key::jsonb->>'source'), (key::jsonb->>'id'), (key::jsonb->>'revision'), no DESC) WHERE kind = 'readers';

CREATE OR REPLACE FUNCTION guild.access_changed(p_kind text, p_key text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp AS $$
DECLARE last_no bigint; last_chain text;
BEGIN
    PERFORM pg_advisory_xact_lock(731241939);
    SELECT no, chain INTO last_no, last_chain FROM guild.access_changes ORDER BY no DESC LIMIT 1;
    INSERT INTO guild.access_changes (no, kind, key, chain) VALUES (COALESCE(last_no, 0) + 1, p_kind, p_key,
        encode(sha256(convert_to(COALESCE(last_chain, '') || E'\n' || p_kind || E'\n' || p_key, 'UTF8')), 'hex'));
END $$;

CREATE OR REPLACE FUNCTION guild.readers_changed() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.readers IS NOT DISTINCT FROM OLD.readers THEN RETURN NULL; END IF;
    PERFORM guild.access_changed('readers', jsonb_build_object('source', OLD.source, 'id', OLD.source_id, 'revision', OLD.revision,
        'readers', CASE WHEN TG_OP = 'UPDATE' THEN to_jsonb(NEW.readers) ELSE '[]'::jsonb END)::text);
    RETURN NULL;
END $$;

-- An entry that comes in again, after a restore or a deletion, has the readers it was last given: a sync does not know them.
CREATE OR REPLACE FUNCTION guild.readers_remembered() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp AS $$
DECLARE last_key text;
BEGIN
    SELECT key INTO last_key FROM guild.access_changes WHERE kind = 'readers' AND key::jsonb->>'source' = NEW.source
        AND key::jsonb->>'id' = NEW.source_id AND key::jsonb->>'revision' = NEW.revision ORDER BY no DESC LIMIT 1;
    IF last_key IS NOT NULL THEN
        NEW.readers := ARRAY(SELECT r FROM unnest(NEW.readers) r WHERE last_key::jsonb->'readers' ? r);
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION guild.grant_revoked() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.revoked_at IS NOT NULL AND OLD.revoked_at IS NULL THEN
        PERFORM guild.access_changed('revoked', jsonb_build_object('grant', NEW.grant_id)::text);
    END IF;
    RETURN NULL;
END $$;

REVOKE ALL ON FUNCTION guild.access_changed(text, text) FROM PUBLIC;

DROP TRIGGER IF EXISTS access_readers ON guild.occurrences;
CREATE TRIGGER access_readers AFTER UPDATE OF readers OR DELETE ON guild.occurrences
    FOR EACH ROW EXECUTE FUNCTION guild.readers_changed();
DROP TRIGGER IF EXISTS access_remembered ON guild.occurrences;
CREATE TRIGGER access_remembered BEFORE INSERT ON guild.occurrences
    FOR EACH ROW EXECUTE FUNCTION guild.readers_remembered();
DO $$ BEGIN
    IF to_regclass('guild.mc_action_grants') IS NOT NULL THEN
        DROP TRIGGER IF EXISTS access_revoked ON guild.mc_action_grants;
        CREATE TRIGGER access_revoked AFTER UPDATE OF revoked_at ON guild.mc_action_grants
            FOR EACH ROW EXECUTE FUNCTION guild.grant_revoked();
    END IF;
END $$;
COMMIT;
