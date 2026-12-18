-- Isolated candidate only. Stop admission and drain workers before either direction.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE guild.mc_turn_ledger IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM guild.mc_turn_ledger WHERE state IN ('claimed', 'unknown')) THEN
        RAISE EXCEPTION 'resolve live and uncertain claims before changing admission';
    END IF;
END $$;

-- Protocol marker for accidental stale workers. Authorization remains in the host.
CREATE FUNCTION guild.require_split_writer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('minimoi.admission', true) IS DISTINCT FROM 'split_v1' THEN
        RAISE EXCEPTION 'stale admission writer';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER require_split_writer BEFORE INSERT OR UPDATE OR DELETE ON guild.mc_turn_ledger
    FOR EACH STATEMENT EXECUTE FUNCTION guild.require_split_writer();
CREATE TRIGGER require_split_writer BEFORE INSERT OR UPDATE OR DELETE ON guild.mc_turn_barrier
    FOR EACH STATEMENT EXECUTE FUNCTION guild.require_split_writer();

CREATE UNIQUE INDEX mc_one_chat_claim ON guild.mc_turn_ledger (principal, conversation_id)
    WHERE state = 'claimed';
CREATE UNIQUE INDEX mc_one_class_claim ON guild.mc_turn_ledger (principal, (kind = 'lead_review'))
    WHERE state = 'claimed';
DROP INDEX guild.mc_turn_ledger_one_claim_per_owner;
COMMIT;
