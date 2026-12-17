-- Work threads step 3, second part (Spec 60 section 6): the guard. An agent proposes one exact action, only a person
-- approves it, a registered program carries it out once. One kind so far: merging a pull request into a branch that is
-- not main. Additions only, and safe to run again. A target is  owner/repo#number@<40-hex commit>>branch

ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'merge';
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS proposed_by text;
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS expires_at timestamptz;
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS claimed_by text;
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS claimed_at timestamptz;
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS started_at timestamptz;
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS execution uuid;
-- What would actually happen (repository, branch, commit), whichever pull request number it is put under.
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS action_key text;
ALTER TABLE work_threads.guarded_effect DROP CONSTRAINT IF EXISTS guarded_effect_state_check;
ALTER TABLE work_threads.guarded_effect ADD CONSTRAINT guarded_effect_state_check
  CHECK (state IN ('proposed','approved','running','done','failed','held','declined','withdrawn'));

-- Where an effect really stands now. A yes that lapsed before anything started reads 'expired'; something started with no
-- word for 15 minutes reads 'held'.
CREATE OR REPLACE FUNCTION work_threads.effect_state(g work_threads.guarded_effect) RETURNS text LANGUAGE sql STABLE
SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT CASE
    WHEN g.state = 'approved' AND g.expires_at <= clock_timestamp() THEN 'expired'
    WHEN g.state = 'running' AND g.started_at IS NULL
         AND (g.expires_at <= clock_timestamp() OR g.claimed_at <= clock_timestamp() - interval '15 minutes') THEN 'expired'
    WHEN g.state = 'running' AND g.started_at <= clock_timestamp() - interval '15 minutes' THEN 'held'
    ELSE g.state END $$;

-- However the work comes to a stop (the owner, the lead, or the message limit), every yes nothing has started on is
-- taken back.
CREATE OR REPLACE FUNCTION work_threads.withdraw_on_stop() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  UPDATE guarded_effect SET state = 'withdrawn' WHERE installation = NEW.installation AND work_id = NEW.id
    AND (state = 'approved' OR (state = 'running' AND started_at IS NULL));
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS withdraw_on_stop ON work_threads.work;
CREATE TRIGGER withdraw_on_stop AFTER UPDATE OF state ON work_threads.work FOR EACH ROW
  WHEN (NEW.state = 'stopped') EXECUTE FUNCTION work_threads.withdraw_on_stop();

CREATE OR REPLACE FUNCTION work_threads.propose_v1(inst text, wid uuid, actor text, cid uuid, tgt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; p text[]; dig text; akey text; txt text; n bigint;
BEGIN
  PERFORM may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('propose', wid, tgt)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  p := regexp_match(tgt, '^([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})#([1-9][0-9]{0,6})@([0-9a-f]{40})>([A-Za-z0-9_][A-Za-z0-9._/-]{0,99})$');
  IF p IS NULL OR p[4] ~ '^(refs|heads)/' THEN PERFORM fail('invalid'); END IF;
  dig := encode(sha256(convert_to(jsonb_build_array('merge', tgt)::text, 'UTF8')), 'hex');
  akey := lower(p[1]) || '>' || p[4] || '@' || p[3];
  PERFORM pg_advisory_xact_lock(hashtextextended(inst || ':effect:' || akey, 0));
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  SELECT g.proposal_no INTO n FROM guarded_effect g WHERE g.installation = inst AND g.work_id = wid
    AND g.content_digest = dig AND effect_state(g) NOT IN ('failed', 'declined') LIMIT 1;
  IF FOUND THEN RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', false); END IF;
  -- The same action approved, under way, unknown or done on another piece of work is not offered a second time.
  IF EXISTS (SELECT 1 FROM guarded_effect g WHERE g.installation = inst AND g.action_key = akey
             AND effect_state(g) IN ('approved', 'running', 'held', 'done')) THEN PERFORM fail('answered'); END IF;
  IF (SELECT count(*) FROM guarded_effect g WHERE g.installation = inst AND g.work_id = wid
      AND effect_state(g) IN ('proposed', 'approved', 'running')) >= 5 THEN PERFORM fail('invalid'); END IF;
  -- The words the owner reads are made from the target, so they cannot say anything else than what would run.
  txt := format('Merge %s#%s at commit %s into %s', p[1], p[2], p[3], p[4]);
  n := append(inst, wid, actor, 'proposal', txt, NULL, NULL, cid, hash);
  INSERT INTO guarded_effect (installation, work_id, proposal_no, target, content_digest, state, proposed_by, action_key)
    VALUES (inst, wid, n, tgt, dig, 'proposed', actor, akey);
  -- A proposal is one of an agent's messages, so the cap counts it (see post_v1).
  IF may_act(inst, actor) <> 'person' AND (SELECT count(*) FROM message m WHERE m.installation = inst AND m.work_id = wid
        AND m.author = actor AND m.kind IN ('note', 'ask', 'answer', 'proposal') AND m.no > w.cap_from
        AND m.at > now() - interval '1 hour') >= 20 THEN
    PERFORM append(inst, wid, actor, 'system', actor || ' reached 20 messages in an hour; paused until the owner resumes',
                   NULL, NULL, gen_random_uuid(), hash);
    UPDATE work SET state = 'stopped' WHERE installation = inst AND id = wid;
  END IF;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- Only the work's owner, a person, says yes or no. A yes is for this digest, once, and lapses after 24 hours.
CREATE OR REPLACE FUNCTION work_threads.decide_v1(inst text, wid uuid, actor text, cid uuid, pno bigint, dig text,
                                                  yes boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; g guarded_effect%ROWTYPE; txt text; n bigint; now_is text; akey text;
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  hash := encode(sha256(convert_to(jsonb_build_array('decide', wid, pno, dig, yes)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT x.action_key INTO akey FROM guarded_effect x WHERE x.installation = inst AND x.work_id = wid AND x.proposal_no = pno;
  PERFORM pg_advisory_xact_lock(hashtextextended(inst || ':effect:' || coalesce(akey, ''), 0));
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  IF NOT EXISTS (SELECT 1 FROM member m WHERE m.installation = inst AND m.work_id = wid AND m.participant = actor
                 AND m.role = 'owner' AND m.until_no IS NULL) THEN PERFORM fail('forbidden'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO g FROM guarded_effect x WHERE x.installation = inst AND x.work_id = wid AND x.proposal_no = pno FOR UPDATE;
  IF NOT FOUND THEN PERFORM fail('not_found'); END IF;
  IF g.content_digest IS DISTINCT FROM dig THEN PERFORM fail('key_conflict'); END IF;
  SELECT m.body INTO txt FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.no = pno;
  now_is := effect_state(g);
  IF yes THEN
    IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
    IF now_is NOT IN ('proposed', 'withdrawn', 'expired') THEN PERFORM fail('answered'); END IF;
    -- Only a merge has a program that can carry it out. Money and outside publishing are the owner's own to do.
    IF g.kind <> 'merge' OR split_part(g.target, '>', 2) IN ('main', 'master') THEN PERFORM fail('not_enabled'); END IF;
    IF EXISTS (SELECT 1 FROM guarded_effect o WHERE o.installation = inst AND o.action_key = g.action_key
               AND (o.work_id, o.proposal_no) <> (wid, pno)
               AND effect_state(o) IN ('approved', 'running', 'held', 'done')) THEN
      PERFORM fail('answered'); END IF;
    n := append(inst, wid, actor, 'approval', 'Approved, once, for 24 hours: ' || txt, NULL, pno, cid, hash);
    UPDATE guarded_effect SET state = 'approved', approver = actor, approval_no = n,
      expires_at = clock_timestamp() + interval '24 hours', claimed_by = NULL, claimed_at = NULL, started_at = NULL,
      execution = NULL WHERE installation = inst AND work_id = wid AND proposal_no = pno;
  ELSE
    IF NOT (now_is IN ('proposed', 'approved', 'withdrawn', 'expired') OR (now_is = 'running' AND g.started_at IS NULL)) THEN
      PERFORM fail('answered'); END IF;
    n := append(inst, wid, actor, 'approval', 'Declined: ' || txt, NULL, pno, cid, hash);
    UPDATE guarded_effect SET state = 'declined', approver = actor, approval_no = n
      WHERE installation = inst AND work_id = wid AND proposal_no = pno;
  END IF;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- The program that carries it out takes one approved action. Asked again before it has started, it gets the same one
-- back, in case the first reply was lost.
CREATE OR REPLACE FUNCTION work_threads.claim_v1(inst text, actor text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE c record; w work%ROWTYPE; g guarded_effect%ROWTYPE; now_is text;
BEGIN
  IF may_act(inst, actor) <> 'program' THEN PERFORM fail('forbidden'); END IF;
  FOR c IN SELECT x.work_id, x.proposal_no FROM guarded_effect x
      JOIN work y ON y.installation = x.installation AND y.id = x.work_id AND y.state = 'open'
      WHERE x.installation = inst AND x.kind = 'merge' AND (effect_state(x) = 'approved'
        OR (effect_state(x) = 'running' AND x.started_at IS NULL AND x.claimed_by = actor))
      ORDER BY (x.state <> 'running'), x.expires_at
  LOOP
    SELECT * INTO w FROM work y WHERE y.installation = inst AND y.id = c.work_id FOR UPDATE;
    CONTINUE WHEN w.state <> 'open';
    SELECT * INTO g FROM guarded_effect x WHERE x.installation = inst AND x.work_id = c.work_id
      AND x.proposal_no = c.proposal_no FOR UPDATE;
    now_is := effect_state(g);
    IF now_is = 'approved' THEN
      UPDATE guarded_effect SET state = 'running', claimed_by = actor, claimed_at = clock_timestamp()
        WHERE installation = inst AND work_id = g.work_id AND proposal_no = g.proposal_no;
    ELSIF NOT (now_is = 'running' AND g.started_at IS NULL AND g.claimed_by = actor) THEN
      CONTINUE;
    END IF;
    RETURN jsonb_build_object('work', g.work_id, 'ref', w.short_ref, 'no', g.proposal_no, 'target', g.target,
                              'digest', g.content_digest, 'approval_no', g.approval_no);
  END LOOP;
  RETURN NULL;
END $$;

-- Asked immediately before the action. The go-ahead is given once, for the approved target, while the yes stands. From
-- that moment Stop can no longer recall it. A lost reply is not given again.
CREATE OR REPLACE FUNCTION work_threads.start_v1(inst text, wid uuid, actor text, pno bigint, approval bigint, run uuid,
                                                 tgt text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; g guarded_effect%ROWTYPE;
BEGIN
  IF may_act(inst, actor) <> 'program' THEN PERFORM fail('forbidden'); END IF;
  IF run IS NULL OR run = '00000000-0000-0000-0000-000000000000'::uuid THEN PERFORM fail('invalid'); END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR w.state <> 'open' THEN RETURN false; END IF;
  SELECT * INTO g FROM guarded_effect x WHERE x.installation = inst AND x.work_id = wid AND x.proposal_no = pno FOR UPDATE;
  IF NOT FOUND OR g.claimed_by IS DISTINCT FROM actor OR g.approval_no IS DISTINCT FROM approval
     OR g.target IS DISTINCT FROM tgt OR g.started_at IS NOT NULL
     OR g.expires_at <= clock_timestamp() OR effect_state(g) <> 'running' THEN RETURN false; END IF;
  UPDATE guarded_effect SET started_at = clock_timestamp(), execution = run
    WHERE installation = inst AND work_id = wid AND proposal_no = pno;
  RETURN true;
END $$;

-- What happened. 'held' means nobody knows; it is never handed out again, and only a confirmed merge closes it.
CREATE OR REPLACE FUNCTION work_threads.finish_v1(inst text, wid uuid, actor text, pno bigint, run uuid, outcome text,
                                                  detail text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; g guarded_effect%ROWTYPE; txt text; said text; n bigint; now_is text;
BEGIN
  IF may_act(inst, actor) <> 'program' THEN PERFORM fail('forbidden'); END IF;
  IF outcome NOT IN ('done', 'failed', 'held') THEN PERFORM fail('invalid'); END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND THEN PERFORM fail('not_found'); END IF;
  SELECT * INTO g FROM guarded_effect x WHERE x.installation = inst AND x.work_id = wid AND x.proposal_no = pno FOR UPDATE;
  IF NOT FOUND OR g.claimed_by IS DISTINCT FROM actor THEN PERFORM fail('not_found'); END IF;
  IF g.started_at IS NULL THEN
    -- Nothing was started, so the only thing that can be said is that it was not done.
    IF g.state = 'failed' AND outcome = 'failed' THEN
      RETURN jsonb_build_object('work', wid, 'no', g.result_no, 'created', false); END IF;
    IF g.state <> 'running' OR outcome <> 'failed' THEN PERFORM fail('answered'); END IF;
  ELSE
    IF g.execution IS DISTINCT FROM run THEN PERFORM fail('not_found'); END IF;
    IF g.state = outcome THEN RETURN jsonb_build_object('work', wid, 'no', g.result_no, 'created', false); END IF;
    -- Once it reads 'held' (stored, or by the 15 minutes), only a confirmed result changes that.
    now_is := effect_state(g);
    IF NOT (now_is = 'running' OR (now_is = 'held' AND outcome IN ('done', 'held'))) THEN PERFORM fail('answered'); END IF;
  END IF;
  SELECT m.body INTO txt FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.no = pno;
  said := CASE outcome WHEN 'done' THEN 'Done: ' || txt
            WHEN 'failed' THEN 'Not done: ' || txt
            ELSE 'Unknown whether this happened, so it will not be tried again: ' || txt END
          || coalesce('. ' || left(nullif(btrim(detail), ''), 500), '');
  n := append(inst, wid, actor, 'result', said, NULL, pno, gen_random_uuid(), g.content_digest);
  UPDATE guarded_effect SET state = outcome, result_no = n
    WHERE installation = inst AND work_id = wid AND proposal_no = pno;
  RETURN jsonb_build_object('work', wid, 'no', n, 'created', true);
END $$;

CREATE OR REPLACE FUNCTION work_threads.effects_v1(inst text, wid uuid, actor text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  IF NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('no', g.proposal_no, 'kind', g.kind, 'target', g.target,
            'digest', g.content_digest, 'proposed_by', g.proposed_by, 'expires_at', g.expires_at,
            'state', effect_state(g)) ORDER BY g.proposal_no), '[]'::jsonb)
    FROM guarded_effect g WHERE g.installation = inst AND g.work_id = wid);
END $$;

REVOKE ALL ON FUNCTION work_threads.effect_state(work_threads.guarded_effect), work_threads.withdraw_on_stop(),
  work_threads.propose_v1(text,uuid,text,uuid,text),
  work_threads.decide_v1(text,uuid,text,uuid,bigint,text,boolean), work_threads.claim_v1(text,text),
  work_threads.start_v1(text,uuid,text,bigint,bigint,uuid,text),
  work_threads.finish_v1(text,uuid,text,bigint,uuid,text,text), work_threads.effects_v1(text,uuid,text) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.propose_v1(text,uuid,text,uuid,text), '
                   'work_threads.decide_v1(text,uuid,text,uuid,bigint,text,boolean), work_threads.claim_v1(text,text), '
                   'work_threads.start_v1(text,uuid,text,bigint,bigint,uuid,text), '
                   'work_threads.finish_v1(text,uuid,text,bigint,uuid,text,text), '
                   'work_threads.effects_v1(text,uuid,text) TO %I', who);
  END LOOP;
END $$;
