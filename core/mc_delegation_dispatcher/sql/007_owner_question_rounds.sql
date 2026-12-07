-- Owner-question rounds on one item (INIT-0024 finding 4). Applies after 006.
-- Adds the consumption receipt kind and the 'consumed' item phase, and lets a
-- consumed round be archived, append-only, when the same item asks again.
-- Existing operation ledger and item only; no new task/effect authority.
SET LOCAL lock_timeout='5s';
ALTER TABLE guild.mc_task_operations DROP CONSTRAINT IF EXISTS mc_task_operations_kind_check;
ALTER TABLE guild.mc_task_operations ADD CONSTRAINT mc_task_operations_kind_check
 CHECK(kind IN ('admit_bundle','set_fence','question_park','question_resume_prepare','question_resume_activate',
                'question_resume_consume'));
CREATE OR REPLACE FUNCTION guild.mc_question_hold_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE q jsonb; oldq jsonb; rounds jsonb; oldrounds jsonb; archived boolean=false;
BEGIN
 q=NEW.facts->'owner_question';
 rounds=COALESCE(NEW.facts->'owner_question_rounds','[]'::jsonb);
 IF TG_OP='UPDATE' THEN
   oldq=OLD.facts->'owner_question';
   oldrounds=COALESCE(OLD.facts->'owner_question_rounds','[]'::jsonb);
 ELSE
   oldrounds='[]'::jsonb;
 END IF;
 IF jsonb_typeof(rounds)<>'array' OR jsonb_array_length(rounds)>16 OR octet_length(rounds::text)>65536 THEN
   RAISE EXCEPTION 'question_rounds_invalid';
 END IF;
 -- A consumed round is archived only by a new question on the same item: the
 -- history gains exactly that round and the new hold starts at 'parking'
 -- (or 'parked' when the park lands without a separate begin).
 IF oldq IS NOT NULL AND oldq->>'phase'='consumed' AND q IS NOT NULL
    AND q->>'question_id' IS DISTINCT FROM oldq->>'question_id' THEN
   IF rounds<>(oldrounds||jsonb_build_array(oldq)) OR COALESCE(q->>'phase','') NOT IN ('parking','parked')
      OR (q->>'phase'='parking' AND q->>'observation_ref' IS NOT NULL) THEN
     RAISE EXCEPTION 'question_round_archive_invalid';
   END IF;
   archived=true;
 ELSIF rounds<>oldrounds THEN
   RAISE EXCEPTION 'question_rounds_immutable';
 END IF;
 IF NOT archived AND oldq IS NOT NULL AND (q IS NULL OR q->>'question_id' IS DISTINCT FROM oldq->>'question_id'
    OR q->>'park_operation_id' IS DISTINCT FROM oldq->>'park_operation_id'
    OR (q->>'observation_ref' IS DISTINCT FROM oldq->>'observation_ref'
        AND NOT (oldq->>'phase'='parking' AND oldq->>'observation_ref' IS NULL AND q->>'phase'='parked'))) THEN
   RAISE EXCEPTION 'question_hold_downgrade';
 END IF;
 IF q IS NOT NULL THEN
   IF q->>'schema' IS DISTINCT FROM 'dispatcher.owner_question/1'
      OR COALESCE(q->>'phase','') NOT IN ('parking','parked','resume_pending','resume_ready','consumed','closed')
      OR octet_length(q::text)>8192 THEN RAISE EXCEPTION 'question_hold_invalid'; END IF;
   IF q->>'phase' IN ('parking','parked','resume_pending') THEN
     IF NEW.lease_until IS NOT NULL OR NEW.state NOT IN ('paused','cancelled','expired','timed_out','interrupted')
        OR (oldq IS NOT NULL AND NEW.generation<>OLD.generation) THEN
       RAISE EXCEPTION 'question_execution_held';
     END IF;
   END IF;
   IF NOT archived AND oldq IS NOT NULL AND oldq->>'phase'='consumed'
      AND q->>'phase' NOT IN ('consumed','closed') THEN
     RAISE EXCEPTION 'question_hold_downgrade';
   END IF;
   -- An activated resume is never taken back: it is consumed or closed.
   IF oldq IS NOT NULL AND oldq->>'phase'='resume_ready' AND q->>'phase' NOT IN ('resume_ready','consumed','closed') THEN
     RAISE EXCEPTION 'question_hold_downgrade';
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
   -- The resumed step was handed out and its canonical resume barrier cleared:
   -- only an applied consumption receipt for this item and generation.
   IF oldq IS NOT NULL AND q->>'phase'='consumed' AND oldq->>'phase'<>'consumed' THEN
     IF oldq->>'phase'<>'resume_ready' OR NEW.generation<>OLD.generation
        OR NOT EXISTS(SELECT 1 FROM guild.mc_task_operations o WHERE o.principal=NEW.principal_id
          AND o.environment=NEW.environment AND o.kind='question_resume_consume' AND o.applied
          AND o.digest=q->>'consume_digest' AND o.context->>'request_id'=NEW.request_id::text
          AND o.context->>'activation_digest'=oldq->>'activation_digest'
          AND (o.context->>'generation')::bigint=NEW.generation) THEN
       RAISE EXCEPTION 'question_consumption_missing';
     END IF;
   END IF;
   IF oldq IS NOT NULL AND q->>'phase'='closed' AND NEW.state IN ('queued','claimed','running','lapsed','paused') THEN
     RAISE EXCEPTION 'question_close_not_terminal';
   END IF;
 END IF;
 RETURN NEW;
END $$;
