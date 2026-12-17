-- Work threads step 3, second part (Spec 60 section 6): the guard. An agent proposes one exact action, only a person
-- approves it, a registered program carries it out once. One kind so far: merging a pull request into a branch that is
-- not main. Additions only, and safe to run again. A target is  owner/repo#number@<40-hex commit>>branch

ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'merge';
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS proposed_by text;
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS expires_at timestamptz;
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS claimed_by text;
ALTER TABLE work_threads.guarded_effect ADD COLUMN IF NOT EXISTS claimed_at timestamptz;
ALTER TABLE work_threads.guarded_effect DROP CONSTRAINT IF EXISTS guarded_effect_state_check;
ALTER TABLE work_threads.guarded_effect ADD CONSTRAINT guarded_effect_state_check
  CHECK (state IN ('proposed','approved','running','done','failed','held','declined','withdrawn'));

CREATE OR REPLACE FUNCTION work_threads.propose_v1(inst text, wid uuid, actor text, cid uuid, tgt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; p text[]; dig text; txt text; n bigint;
BEGIN
  PERFORM may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('propose', wid, tgt)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  p := regexp_match(tgt, '^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]{0,6})@([0-9a-f]{40})>([A-Za-z0-9_][A-Za-z0-9._/-]{0,99})$');
  IF p IS NULL THEN PERFORM fail('invalid'); END IF;
  dig := encode(sha256(convert_to(jsonb_build_array('merge', tgt)::text, 'UTF8')), 'hex');
  SELECT g.proposal_no INTO n FROM guarded_effect g WHERE g.installation = inst AND g.work_id = wid
    AND g.content_digest = dig AND g.state NOT IN ('failed', 'declined') LIMIT 1;
  IF FOUND THEN RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', false); END IF;
  IF (SELECT count(*) FROM guarded_effect g WHERE g.installation = inst AND g.work_id = wid
      AND g.state IN ('proposed', 'approved', 'running')) >= 5 THEN PERFORM fail('invalid'); END IF;
  -- The words the owner reads are made from the target, so they cannot say anything else than what would run.
  txt := format('Merge %s#%s at commit %s into %s', p[1], p[2], p[3], p[4]);
  n := append(inst, wid, actor, 'proposal', txt, NULL, NULL, cid, hash);
  INSERT INTO guarded_effect (installation, work_id, proposal_no, target, content_digest, state, proposed_by)
    VALUES (inst, wid, n, tgt, dig, 'proposed', actor);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- Only a person says yes or no. A yes is for this digest, once, and lapses after 24 hours.
CREATE OR REPLACE FUNCTION work_threads.decide_v1(inst text, wid uuid, actor text, cid uuid, pno bigint, dig text,
                                                  yes boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; g guarded_effect%ROWTYPE; txt text; n bigint;
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  hash := encode(sha256(convert_to(jsonb_build_array('decide', wid, pno, dig, yes)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO g FROM guarded_effect x WHERE x.installation = inst AND x.work_id = wid AND x.proposal_no = pno FOR UPDATE;
  IF NOT FOUND THEN PERFORM fail('not_found'); END IF;
  IF g.content_digest IS DISTINCT FROM dig THEN PERFORM fail('key_conflict'); END IF;
  SELECT m.body INTO txt FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.no = pno;
  IF yes THEN
    IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
    IF NOT (g.state IN ('proposed', 'withdrawn') OR (g.state = 'approved' AND g.expires_at <= clock_timestamp())) THEN
      PERFORM fail('answered'); END IF;
    IF split_part(g.target, '>', 2) IN ('main', 'master') THEN PERFORM fail('not_enabled'); END IF;
    n := append(inst, wid, actor, 'approval', 'Approved, once, for 24 hours: ' || txt, NULL, pno, cid, hash);
    UPDATE guarded_effect SET state = 'approved', approver = actor, approval_no = n,
      expires_at = clock_timestamp() + interval '24 hours', claimed_by = NULL, claimed_at = NULL
      WHERE installation = inst AND work_id = wid AND proposal_no = pno;
  ELSE
    IF g.state NOT IN ('proposed', 'approved', 'withdrawn') THEN PERFORM fail('answered'); END IF;
    n := append(inst, wid, actor, 'approval', 'Declined: ' || txt, NULL, pno, cid, hash);
    UPDATE guarded_effect SET state = 'declined', approver = actor, approval_no = n
      WHERE installation = inst AND work_id = wid AND proposal_no = pno;
  END IF;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- The program that carries it out takes one approved action. Asked again, it gets the same one back for a while, in
-- case the first reply was lost; it keeps its own note of what it has started.
CREATE OR REPLACE FUNCTION work_threads.claim_v1(inst text, actor text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE c record; w work%ROWTYPE; g guarded_effect%ROWTYPE;
BEGIN
  IF may_act(inst, actor) <> 'program' THEN PERFORM fail('forbidden'); END IF;
  FOR c IN SELECT x.work_id, x.proposal_no FROM guarded_effect x
      JOIN work y ON y.installation = x.installation AND y.id = x.work_id AND y.state = 'open'
      WHERE x.installation = inst AND ((x.state = 'approved' AND x.expires_at > clock_timestamp())
        OR (x.state = 'running' AND x.claimed_by = actor AND x.claimed_at > clock_timestamp() - interval '15 minutes'))
      ORDER BY (x.state <> 'running'), x.expires_at
  LOOP
    SELECT * INTO w FROM work y WHERE y.installation = inst AND y.id = c.work_id FOR UPDATE;
    CONTINUE WHEN w.state <> 'open';
    SELECT * INTO g FROM guarded_effect x WHERE x.installation = inst AND x.work_id = c.work_id
      AND x.proposal_no = c.proposal_no FOR UPDATE;
    IF g.state = 'approved' AND g.expires_at > clock_timestamp() THEN
      UPDATE guarded_effect SET state = 'running', claimed_by = actor, claimed_at = clock_timestamp()
        WHERE installation = inst AND work_id = g.work_id AND proposal_no = g.proposal_no;
    ELSIF NOT (g.state = 'running' AND g.claimed_by = actor) THEN
      CONTINUE;
    END IF;
    RETURN jsonb_build_object('work', g.work_id, 'ref', w.short_ref, 'no', g.proposal_no, 'target', g.target,
                              'digest', g.content_digest, 'approval_no', g.approval_no);
  END LOOP;
  RETURN NULL;
END $$;

-- What happened. 'held' means nobody knows; it is never handed out again.
CREATE OR REPLACE FUNCTION work_threads.finish_v1(inst text, wid uuid, actor text, pno bigint, outcome text, detail text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; g guarded_effect%ROWTYPE; txt text; said text; n bigint;
BEGIN
  IF may_act(inst, actor) <> 'program' THEN PERFORM fail('forbidden'); END IF;
  IF outcome NOT IN ('done', 'failed', 'held') THEN PERFORM fail('invalid'); END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND THEN PERFORM fail('not_found'); END IF;
  SELECT * INTO g FROM guarded_effect x WHERE x.installation = inst AND x.work_id = wid AND x.proposal_no = pno FOR UPDATE;
  IF NOT FOUND OR g.claimed_by IS DISTINCT FROM actor THEN PERFORM fail('not_found'); END IF;
  IF g.state = outcome THEN RETURN jsonb_build_object('work', wid, 'no', g.result_no, 'created', false); END IF;
  IF g.state NOT IN ('running', 'held') THEN PERFORM fail('answered'); END IF;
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

-- For members: each proposal as it stands now. A lapsed yes reads 'expired'; a claim with no word for 15 minutes, 'held'.
CREATE OR REPLACE FUNCTION work_threads.effects_v1(inst text, wid uuid, actor text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  IF NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('no', g.proposal_no, 'kind', g.kind, 'target', g.target,
            'digest', g.content_digest, 'proposed_by', g.proposed_by, 'expires_at', g.expires_at,
            'state', CASE WHEN g.state = 'approved' AND g.expires_at <= clock_timestamp() THEN 'expired'
                          WHEN g.state = 'running' AND g.claimed_at <= clock_timestamp() - interval '15 minutes' THEN 'held'
                          ELSE g.state END) ORDER BY g.proposal_no), '[]'::jsonb)
    FROM guarded_effect g WHERE g.installation = inst AND g.work_id = wid);
END $$;

-- Stop also takes back every yes that nothing has started on.
CREATE OR REPLACE FUNCTION work_threads.stop_v1(inst text, wid uuid, actor text, cid uuid, reason text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE akind text; hash text; again jsonb; w work%ROWTYPE; n bigint;
BEGIN
  akind := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('stop', wid, reason)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  IF akind <> 'person' AND actor <> w.lead THEN PERFORM fail('forbidden'); END IF;
  IF w.state = 'concluded' THEN PERFORM fail('closed'); END IF;
  UPDATE guarded_effect SET state = 'withdrawn' WHERE installation = inst AND work_id = wid AND state = 'approved';
  IF w.state = 'stopped' THEN RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', NULL, 'created', false); END IF;
  n := append(inst, wid, actor, 'system',
              actor || ' stopped the work' || coalesce(': ' || left(nullif(btrim(reason), ''), 500), ''),
              NULL, NULL, cid, hash);
  UPDATE work SET state = 'stopped' WHERE installation = inst AND id = wid;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

REVOKE ALL ON FUNCTION work_threads.propose_v1(text,uuid,text,uuid,text),
  work_threads.decide_v1(text,uuid,text,uuid,bigint,text,boolean), work_threads.claim_v1(text,text),
  work_threads.finish_v1(text,uuid,text,bigint,text,text), work_threads.effects_v1(text,uuid,text) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.propose_v1(text,uuid,text,uuid,text), '
                   'work_threads.decide_v1(text,uuid,text,uuid,bigint,text,boolean), work_threads.claim_v1(text,text), '
                   'work_threads.finish_v1(text,uuid,text,bigint,text,text), '
                   'work_threads.effects_v1(text,uuid,text) TO %I', who);
  END LOOP;
END $$;
