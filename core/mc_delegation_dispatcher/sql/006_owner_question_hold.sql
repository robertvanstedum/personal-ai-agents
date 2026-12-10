-- Existing operation ledger and item only; no new task/effect authority.
SET LOCAL lock_timeout='5s';
ALTER TABLE guild.mc_task_operations DROP CONSTRAINT IF EXISTS mc_task_operations_kind_check;
ALTER TABLE guild.mc_task_operations ADD CONSTRAINT mc_task_operations_kind_check
 CHECK(kind IN ('admit_bundle','set_fence','question_park','question_resume_prepare','question_resume_activate'));
ALTER TABLE guild.mc_task_operations ADD COLUMN IF NOT EXISTS context jsonb;
ALTER TABLE guild.mc_task_operations DROP CONSTRAINT IF EXISTS mc_question_context_bound;
ALTER TABLE guild.mc_task_operations ADD CONSTRAINT mc_question_context_bound
 CHECK(context IS NULL OR (jsonb_typeof(context)='object' AND octet_length(context::text)<=16384));
CREATE OR REPLACE FUNCTION guild.mc_question_operation_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.kind LIKE 'question_%' AND OLD.applied AND NEW IS DISTINCT FROM OLD THEN
   RAISE EXCEPTION 'question_operation_immutable';
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS mc_question_operation_immutable ON guild.mc_task_operations;
CREATE TRIGGER mc_question_operation_immutable BEFORE UPDATE ON guild.mc_task_operations
 FOR EACH ROW EXECUTE FUNCTION guild.mc_question_operation_immutable();
CREATE OR REPLACE FUNCTION guild.mc_question_hold_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE q jsonb; oldq jsonb;
BEGIN
 q=NEW.facts->'owner_question';
 IF TG_OP='UPDATE' THEN oldq=OLD.facts->'owner_question'; END IF;
 IF oldq IS NOT NULL AND (q IS NULL OR q->>'question_id' IS DISTINCT FROM oldq->>'question_id'
    OR q->>'park_operation_id' IS DISTINCT FROM oldq->>'park_operation_id'
    OR (q->>'observation_ref' IS DISTINCT FROM oldq->>'observation_ref'
        AND NOT (oldq->>'phase'='parking' AND oldq->>'observation_ref' IS NULL AND q->>'phase'='parked'))) THEN
   RAISE EXCEPTION 'question_hold_downgrade';
 END IF;
 IF q IS NOT NULL THEN
   IF q->>'schema' IS DISTINCT FROM 'dispatcher.owner_question/1'
      OR COALESCE(q->>'phase','') NOT IN ('parking','parked','resume_pending','resume_ready','closed')
      OR octet_length(q::text)>8192 THEN RAISE EXCEPTION 'question_hold_invalid'; END IF;
   IF q->>'phase' IN ('parking','parked','resume_pending') THEN
     IF NEW.lease_until IS NOT NULL OR NEW.state NOT IN ('paused','cancelled','expired','timed_out','interrupted')
        OR (oldq IS NOT NULL AND NEW.generation<>OLD.generation) THEN
       RAISE EXCEPTION 'question_execution_held';
     END IF;
   END IF;
   IF oldq IS NOT NULL AND q->>'phase'='resume_ready' AND oldq->>'phase'<>'resume_ready' THEN
     IF oldq->>'phase'<>'resume_pending' OR NEW.generation<>OLD.generation+1
        OR NEW.state<>'queued' OR NEW.lease_until IS NOT NULL
        OR NOT EXISTS(SELECT 1 FROM guild.mc_task_operations o WHERE o.principal=NEW.principal_id
          AND o.environment=NEW.environment AND o.kind='question_resume_activate' AND o.applied
          AND o.digest=q->>'activation_digest' AND o.context->>'request_id'=NEW.request_id::text
          AND (o.context->>'target_generation')::bigint=NEW.generation) THEN
       RAISE EXCEPTION 'question_activation_missing';
     END IF;
   END IF;
   IF oldq IS NOT NULL AND q->>'phase'='closed' AND NEW.state IN ('queued','claimed','running','lapsed','paused') THEN
     RAISE EXCEPTION 'question_close_not_terminal';
   END IF;
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS mc_question_hold_guard ON guild.mc_delegations;
CREATE TRIGGER mc_question_hold_guard BEFORE INSERT OR UPDATE ON guild.mc_delegations
 FOR EACH ROW EXECUTE FUNCTION guild.mc_question_hold_guard();
