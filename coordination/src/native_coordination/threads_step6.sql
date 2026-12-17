-- Work threads, the other two guards (Spec 60 section 6): spending money, and publishing to someone who is not a member.
-- An agent writes down exactly what it would take; no program here can do either; the owner does it and says so, or
-- turns it down. Additions only, and safe to run again.

CREATE OR REPLACE FUNCTION work_threads.propose_manual_v1(inst text, wid uuid, actor text, cid uuid, what text, content text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; dig text; txt text; n bigint;
BEGIN
  PERFORM may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('propose_manual', wid, what, content)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF what NOT IN ('spend', 'publish') OR content IS NULL OR btrim(content) = '' OR char_length(content) > 1800 THEN
    PERFORM fail('invalid'); END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  dig := encode(sha256(convert_to(jsonb_build_array(what, btrim(content))::text, 'UTF8')), 'hex');
  SELECT g.proposal_no INTO n FROM guarded_effect g WHERE g.installation = inst AND g.work_id = wid
    AND g.content_digest = dig AND effect_state(g) <> 'declined' LIMIT 1;
  IF FOUND THEN RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', false); END IF;
  IF (SELECT count(*) FROM guarded_effect g WHERE g.installation = inst AND g.work_id = wid
      AND effect_state(g) IN ('proposed', 'approved', 'running')) >= 5 THEN PERFORM fail('invalid'); END IF;
  txt := CASE what WHEN 'spend' THEN 'Spend money: ' ELSE 'Publish outside: ' END || btrim(content);
  n := append(inst, wid, actor, 'proposal', txt, NULL, NULL, cid, hash);
  INSERT INTO guarded_effect (installation, work_id, proposal_no, target, content_digest, state, proposed_by, kind, action_key)
    VALUES (inst, wid, n, btrim(content), dig, 'proposed', actor, what, what || ':' || dig);
  IF may_act(inst, actor) <> 'person' AND (SELECT count(*) FROM message m WHERE m.installation = inst AND m.work_id = wid
        AND m.author = actor AND m.kind IN ('note', 'ask', 'answer', 'proposal') AND m.no > w.cap_from
        AND m.at > now() - interval '1 hour') >= 20 THEN
    PERFORM append(inst, wid, actor, 'system', actor || ' reached 20 messages in an hour; paused until the owner resumes',
                   NULL, NULL, gen_random_uuid(), hash);
    UPDATE work SET state = 'stopped' WHERE installation = inst AND id = wid;
  END IF;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- The owner's own record: they did it, outside this system. (Turning it down is decide_v1, as for any proposal.)
CREATE OR REPLACE FUNCTION work_threads.done_by_owner_v1(inst text, wid uuid, actor text, cid uuid, pno bigint, dig text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; g guarded_effect%ROWTYPE; txt text; n bigint;
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  hash := encode(sha256(convert_to(jsonb_build_array('done_by_owner', wid, pno, dig)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  IF NOT owns(inst, wid, actor) THEN PERFORM fail('forbidden'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO g FROM guarded_effect x WHERE x.installation = inst AND x.work_id = wid AND x.proposal_no = pno FOR UPDATE;
  IF NOT FOUND THEN PERFORM fail('not_found'); END IF;
  IF g.content_digest IS DISTINCT FROM dig THEN PERFORM fail('key_conflict'); END IF;
  IF g.kind = 'merge' THEN PERFORM fail('not_enabled'); END IF;
  IF g.state <> 'proposed' THEN PERFORM fail('answered'); END IF;
  SELECT m.body INTO txt FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.no = pno;
  n := append(inst, wid, actor, 'result', 'Done by the owner: ' || txt, NULL, pno, cid, hash);
  UPDATE guarded_effect SET state = 'done', approver = actor, result_no = n
    WHERE installation = inst AND work_id = wid AND proposal_no = pno;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

REVOKE ALL ON FUNCTION work_threads.propose_manual_v1(text,uuid,text,uuid,text,text),
  work_threads.done_by_owner_v1(text,uuid,text,uuid,bigint,text) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.propose_manual_v1(text,uuid,text,uuid,text,text), '
                   'work_threads.done_by_owner_v1(text,uuid,text,uuid,bigint,text) TO %I', who);
  END LOOP;
END $$;
