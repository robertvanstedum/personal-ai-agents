-- Work threads, step 11: two changes to step 10 so the portal's existing question-and-reply route can use it as it is.
-- Both functions are replaced whole; nothing else changes. Safe to run again.
--
-- await_v1: a recipient that is already waiting may ask again. The newest question is the one waited on. (The portal's
--           agents can put a second question before the first is answered.)
-- clarify_v1: the clarification replies to the ask, not to the question. The portal's hand-over finds the lead's link by
--           the ask it replies to; the question it answers is still kept on the ask (waiting_on, clarified_by).

CREATE OR REPLACE FUNCTION work_threads.await_v1(inst text, wid uuid, actor text, cid uuid, n bigint, txt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; hash text; again jsonb; w work%ROWTYPE; t ask_track%ROWTYPE; q bigint;
BEGIN
  who := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('await', wid, n, txt)::text, 'UTF8')), 'hex');
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  IF txt IS NULL OR btrim(txt) = '' OR char_length(txt) > 16000 THEN PERFORM fail('invalid'); END IF;
  t := track_of(inst, wid, n);
  IF t.target <> actor THEN PERFORM fail('not_found'); END IF;
  IF answer_of(inst, wid, n) IS NOT NULL THEN PERFORM fail('answered'); END IF;
  IF t.state NOT IN ('picked_up', 'waiting') THEN PERFORM fail('invalid'); END IF;   -- a newer question replaces the one waited on
  q := append(inst, wid, actor, 'note', txt, NULL, n, cid, hash);
  UPDATE ask_track SET state = 'waiting', waiting_no = q, clarified_no = NULL, resume_taken = true
    WHERE installation = inst AND work_id = wid AND ask_no = n;
  PERFORM ask_note(inst, wid, n, 'waiting', actor, t.attempt, q, NULL);
  PERFORM cap_after(inst, wid, actor, who, w.cap_from, hash);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', q, 'created', true);
END $$;

CREATE OR REPLACE FUNCTION work_threads.clarify_v1(inst text, wid uuid, actor text, cid uuid, n bigint, txt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; hash text; again jsonb; w work%ROWTYPE; t ask_track%ROWTYPE; c bigint;
BEGIN
  who := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('clarify', wid, n, txt)::text, 'UTF8')), 'hex');
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state = 'concluded' OR (w.state <> 'open' AND who <> 'person') THEN PERFORM fail('closed'); END IF;
  IF actor <> w.lead AND who <> 'person' THEN PERFORM fail('forbidden'); END IF;
  IF txt IS NULL OR btrim(txt) = '' OR char_length(txt) > 16000 THEN PERFORM fail('invalid'); END IF;
  t := track_of(inst, wid, n);
  IF t.state <> 'waiting' THEN PERFORM fail('invalid'); END IF;
  c := append(inst, wid, actor, 'note', txt, NULL, n, cid, hash);
  UPDATE ask_track SET state = 'picked_up', clarified_no = c, resume_taken = false,
      lease_until = clock_timestamp() + make_interval(secs => t.pickup_s), next_follow_up = NULL
    WHERE installation = inst AND work_id = wid AND ask_no = n;
  PERFORM ask_note(inst, wid, n, 'clarified', actor, t.attempt, c, NULL);
  PERFORM cap_after(inst, wid, actor, who, w.cap_from, hash);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', c, 'created', true);
END $$;
