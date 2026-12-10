-- Metadata on the existing admission authority, not a second budget ledger.
-- No runtime writer is supplied by this slice. Trusted task-journal integration
-- must verify immutable root lineage/scope before binding; NULL fails closed.
ALTER TABLE guild.mc_task_operations ADD COLUMN IF NOT EXISTS budget_root_task_id text;
ALTER TABLE guild.mc_task_operations ADD COLUMN IF NOT EXISTS budget_lineage_ref text;
CREATE OR REPLACE FUNCTION guild.mc_budget_reference_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN
  IF OLD.budget_root_task_id IS NOT NULL OR OLD.budget_lineage_ref IS NOT NULL THEN
   RAISE EXCEPTION 'paid root reference is immutable';
  END IF;
  RETURN OLD;
 END IF;
 IF OLD.budget_root_task_id IS NOT NULL OR OLD.budget_lineage_ref IS NOT NULL THEN
  IF (NEW.principal,NEW.environment,NEW.operation_id,NEW.kind,NEW.applied,NEW.card_id,NEW.task_id,
      NEW.budget_root_task_id,NEW.budget_lineage_ref) IS DISTINCT FROM
     (OLD.principal,OLD.environment,OLD.operation_id,OLD.kind,OLD.applied,OLD.card_id,OLD.task_id,
      OLD.budget_root_task_id,OLD.budget_lineage_ref) THEN
   RAISE EXCEPTION 'paid root reference is immutable';
  END IF;
 END IF;
 IF NEW.budget_root_task_id IS NOT NULL OR NEW.budget_lineage_ref IS NOT NULL THEN
  IF NEW.budget_root_task_id IS DISTINCT FROM NEW.task_id OR
     NEW.budget_root_task_id IS NULL OR NEW.budget_root_task_id='' OR
     NEW.budget_lineage_ref IS NULL OR NEW.budget_lineage_ref='' OR
     NEW.kind<>'admit_bundle' OR NOT NEW.applied OR NEW.card_id IS NULL THEN
   RAISE EXCEPTION 'only verified root admissions may carry budget reference';
  END IF;
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS mc_budget_reference_immutable ON guild.mc_task_operations;
CREATE TRIGGER mc_budget_reference_immutable BEFORE INSERT OR UPDATE OR DELETE ON guild.mc_task_operations
 FOR EACH ROW EXECUTE FUNCTION guild.mc_budget_reference_immutable();
