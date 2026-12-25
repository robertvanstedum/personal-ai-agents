-- Disposable standby trial from the unsplit ledger. Do not stack on 011.
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE guild.mc_turn_ledger, guild.mc_turn_barrier IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM guild.mc_turn_ledger WHERE state IN ('claimed','unknown'))
       OR EXISTS (SELECT FROM guild.mc_turn_barrier)
       OR to_regclass('guild.mc_turn_ledger_one_claim_per_owner') IS NULL THEN
        RAISE EXCEPTION 'drain and reconcile before trial';
    END IF;
END $$;

-- A pause for each uncertain or failed turn. Continue acknowledges only one.
ALTER TABLE guild.mc_turn_barrier DROP CONSTRAINT mc_turn_barrier_pkey,
    ADD PRIMARY KEY (principal, ledger_id);
CREATE FUNCTION guild.require_pair_writer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('minimoi.admission',true) IS DISTINCT FROM 'chat_pair_v1' THEN
        RAISE EXCEPTION 'stale admission writer';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER require_pair_writer BEFORE INSERT OR UPDATE OR DELETE ON guild.mc_turn_ledger
    FOR EACH STATEMENT EXECUTE FUNCTION guild.require_pair_writer();
CREATE TRIGGER require_pair_writer BEFORE INSERT OR UPDATE OR DELETE ON guild.mc_turn_barrier
    FOR EACH STATEMENT EXECUTE FUNCTION guild.require_pair_writer();

-- Independent unique indexes make races fail closed even outside the scheduler.
-- Non-typed work holds both slots. A claim never changes slots on heartbeat.
ALTER TABLE guild.mc_turn_ledger ADD COLUMN pair_slot smallint,
    ADD CONSTRAINT mc_valid_slot CHECK (
      CASE WHEN state='claimed' AND kind='typed'
        THEN pair_slot IS NOT NULL AND pair_slot IN (1,2)
        ELSE pair_slot IS NULL END);
CREATE FUNCTION guild.mc_assign_pair_slot() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.state <> 'claimed' OR NEW.kind <> 'typed' THEN
        NEW.pair_slot := NULL;
    ELSIF TG_OP = 'UPDATE' AND OLD.state='claimed' AND OLD.kind='typed' THEN
        NEW.pair_slot := OLD.pair_slot;
    ELSE
        NEW.pair_slot := CASE WHEN EXISTS (
          SELECT FROM guild.mc_turn_ledger WHERE principal=NEW.principal AND pair_slot=1
        ) THEN 2 ELSE 1 END;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER mc_assign_pair_slot BEFORE INSERT OR UPDATE ON guild.mc_turn_ledger
    FOR EACH ROW EXECUTE FUNCTION guild.mc_assign_pair_slot();
CREATE UNIQUE INDEX mc_one_chat_claim ON guild.mc_turn_ledger (principal,conversation_id) WHERE state='claimed';
CREATE UNIQUE INDEX mc_pair_first ON guild.mc_turn_ledger (principal)
    WHERE state='claimed' AND (kind<>'typed' OR pair_slot=1);
CREATE UNIQUE INDEX mc_pair_second ON guild.mc_turn_ledger (principal)
    WHERE state='claimed' AND (kind<>'typed' OR pair_slot=2);
DROP INDEX guild.mc_turn_ledger_one_claim_per_owner;
COMMIT;
