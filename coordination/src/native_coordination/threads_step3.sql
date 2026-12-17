-- Work threads step 3, first part (Spec 60 section 6): Stop, and a cap on how fast agents may post. The guards on money,
-- outside publishing and systems of record are not here. Additions only, and safe to run again.

ALTER TABLE work_threads.work ADD COLUMN IF NOT EXISTS cap_from bigint NOT NULL DEFAULT 0;

CREATE OR REPLACE FUNCTION work_threads.post_v1(inst text, wid uuid, actor text, cid uuid, k text, txt text, tgt text,
                                                reply bigint, limited text[]) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; hash text; again jsonb; w work%ROWTYPE; prior message%ROWTYPE; n bigint;
BEGIN
  who := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('post', wid, k, txt, tgt, reply, limited)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  -- A stop or the cap holds back agents and new asks. It never refuses a person's own note.
  IF w.state = 'concluded' OR (w.state <> 'open' AND NOT (who = 'person' AND k = 'note')) THEN PERFORM fail('closed'); END IF;
  IF k NOT IN ('note', 'ask', 'answer') OR limited IS NOT NULL THEN PERFORM fail('not_enabled'); END IF;
  IF txt IS NULL OR btrim(txt) = '' OR char_length(txt) > 16000 THEN PERFORM fail('invalid'); END IF;
  IF reply IS NOT NULL THEN
    SELECT * INTO prior FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.no = reply;
    IF NOT FOUND THEN PERFORM fail('invalid'); END IF;
  END IF;
  IF k = 'ask' THEN
    IF actor <> w.lead AND who <> 'person' THEN PERFORM fail('forbidden'); END IF;
    IF tgt IS NULL OR tgt = actor OR NOT is_member(inst, wid, tgt)
       OR (reply IS NOT NULL AND prior.kind <> 'answer') THEN PERFORM fail('invalid'); END IF;
  ELSIF k = 'answer' THEN
    IF tgt IS NOT NULL OR reply IS NULL OR prior.kind <> 'ask' OR prior.target IS DISTINCT FROM actor THEN
      PERFORM fail('invalid'); END IF;
    IF EXISTS (SELECT 1 FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.reply_no = reply
               AND m.kind = 'answer') THEN PERFORM fail('answered'); END IF;
  ELSIF tgt IS NOT NULL THEN
    PERFORM fail('invalid');
  END IF;
  n := append(inst, wid, actor, k, txt, tgt, reply, cid, hash);
  -- The cap: the twentieth message an agent posts on one work within an hour is kept, and the work then pauses.
  IF who <> 'person' AND (SELECT count(*) FROM message m WHERE m.installation = inst AND m.work_id = wid
        AND m.author = actor AND m.kind IN ('note', 'ask', 'answer', 'proposal') AND m.no > w.cap_from
        AND m.at > now() - interval '1 hour') >= 20 THEN
    PERFORM append(inst, wid, actor, 'system', actor || ' reached 20 messages in an hour; paused until the owner resumes',
                   NULL, NULL, gen_random_uuid(), hash);
    UPDATE work SET state = 'stopped' WHERE installation = inst AND id = wid;
  END IF;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- Stop: a person, or the work's lead (which then waits for a person). Nothing new is handed out while stopped.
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
  IF w.state = 'stopped' THEN RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', NULL, 'created', false); END IF;
  n := append(inst, wid, actor, 'system',
              actor || ' stopped the work' || coalesce(': ' || left(nullif(btrim(reason), ''), 500), ''),
              NULL, NULL, cid, hash);
  UPDATE work SET state = 'stopped' WHERE installation = inst AND id = wid;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- Only the work's owner, a person, starts stopped work again. The cap counts afresh from here.
CREATE OR REPLACE FUNCTION work_threads.resume_v1(inst text, wid uuid, actor text, cid uuid, reason text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; n bigint;
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  hash := encode(sha256(convert_to(jsonb_build_array('resume', wid, reason)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  IF NOT EXISTS (SELECT 1 FROM member m WHERE m.installation = inst AND m.work_id = wid AND m.participant = actor
                 AND m.role = 'owner' AND m.until_no IS NULL) THEN PERFORM fail('forbidden'); END IF;
  IF w.state = 'concluded' THEN PERFORM fail('closed'); END IF;
  IF w.state = 'open' THEN RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', NULL, 'created', false); END IF;
  n := append(inst, wid, actor, 'system',
              actor || ' resumed the work' || coalesce(': ' || left(nullif(btrim(reason), ''), 500), ''),
              NULL, NULL, cid, hash);
  UPDATE work SET state = 'open', cap_from = n WHERE installation = inst AND id = wid;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

REVOKE ALL ON FUNCTION work_threads.stop_v1(text,uuid,text,uuid,text), work_threads.resume_v1(text,uuid,text,uuid,text)
  FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.stop_v1(text,uuid,text,uuid,text), '
                   'work_threads.resume_v1(text,uuid,text,uuid,text) TO %I', who);
  END LOOP;
END $$;
