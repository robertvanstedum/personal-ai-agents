-- Work threads step 2 (annex 60A "Step 2"): how far each member has been served and has acknowledged. Only additions,
-- so it can be run over a step 1 installation, and run again.

-- What the participant's client says it received, up to a number that exists on the thread. The database cannot
-- check what was served, and it is not proof of attention.
CREATE OR REPLACE FUNCTION work_threads.ack_v1(inst text, wid uuid, actor text, through bigint)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; start bigint; reached bigint;
BEGIN
  PERFORM may_act(inst, actor);
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  SELECT m.from_no INTO start FROM member m WHERE m.installation = inst AND m.work_id = wid AND m.participant = actor
    AND m.until_no IS NULL;
  IF w.id IS NULL OR start IS NULL THEN PERFORM fail('not_found'); END IF;
  IF through IS NULL OR through < 1 OR through > w.last_no THEN PERFORM fail('invalid'); END IF;
  SELECT max(c.through_no) INTO reached FROM cursor c WHERE c.installation = inst AND c.work_id = wid
    AND c.participant = actor AND c.from_no = start;
  IF reached IS NOT NULL AND reached >= through THEN RETURN jsonb_build_object('through', reached, 'created', false); END IF;
  INSERT INTO cursor (installation, work_id, participant, from_no, through_no) VALUES (inst, wid, actor, start, through);
  RETURN jsonb_build_object('through', through, 'created', true);
END $$;

-- The latest acknowledgement of each current member, and when it was recorded.
CREATE OR REPLACE FUNCTION work_threads.cursors_v1(inst text, wid uuid, actor text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  IF NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('participant', m.participant, 'through', c.through_no,
            'at', c.acknowledged_at) ORDER BY m.participant), '[]'::jsonb)
    FROM member m
    LEFT JOIN LATERAL (SELECT through_no, acknowledged_at FROM cursor c WHERE c.installation = m.installation
      AND c.work_id = m.work_id AND c.participant = m.participant AND c.from_no = m.from_no
      ORDER BY c.through_no DESC LIMIT 1) c ON true
    WHERE m.installation = inst AND m.work_id = wid AND m.until_no IS NULL);
END $$;

REVOKE ALL ON FUNCTION work_threads.ack_v1(text,uuid,text,bigint), work_threads.cursors_v1(text,uuid,text) FROM PUBLIC;

-- A login that already uses the record gets the new functions with them.
DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.ack_v1(text,uuid,text,bigint), '
                   'work_threads.cursors_v1(text,uuid,text) TO %I', who);
  END LOOP;
END $$;
