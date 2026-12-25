-- Work threads, step 18 (specs/mm13-path2.md section 12.9): follow the asks posted since a given time.
-- track_v1 (step 10) follows every unanswered ask. A portal that began following at a known time must leave the older ones
-- alone, and until now it could then follow none that post_v1 made. One new function, no table change; safe to run again.
-- Rollback: go back to the earlier portal, then DROP FUNCTION work_threads.track_v2(text,text,integer,timestamptz);

CREATE OR REPLACE FUNCTION work_threads.track_v2(inst text, actor text, pickup_within_s integer, since timestamptz)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; secs integer := coalesce(pickup_within_s, 120); made integer;
BEGIN
  who := may_act(inst, actor);
  IF secs NOT BETWEEN 5 AND 86400 OR since IS NULL THEN PERFORM fail('invalid'); END IF;
  WITH fresh AS (
    INSERT INTO ask_track (installation, work_id, ask_no, target, pickup_s, sent_at, due_at)
    SELECT m.installation, m.work_id, m.no, m.target, secs, m.at, m.at + make_interval(secs => secs)
      FROM message m JOIN work w ON w.installation = m.installation AND w.id = m.work_id
      WHERE m.installation = inst AND m.kind = 'ask' AND m.at >= since AND w.state = 'open' AND is_member(inst, w.id, actor)
        AND (w.lead = actor OR who = 'person') AND m.no > coalesce(w.reopened_no, 0)
        AND answer_of(inst, m.work_id, m.no) IS NULL
    ON CONFLICT DO NOTHING RETURNING installation, work_id, ask_no),
  noted AS (
    INSERT INTO ask_event (installation, work_id, ask_no, event, by, attempt, revision, at)
    SELECT f.installation, f.work_id, f.ask_no, 'sent', m.author, 1, m.no, m.at
      FROM fresh f JOIN message m ON (m.installation, m.work_id, m.no) = (f.installation, f.work_id, f.ask_no)
    RETURNING 1)
  SELECT count(*) INTO made FROM noted;
  RETURN made;
END $$;

REVOKE ALL ON FUNCTION work_threads.track_v2(text,text,integer,timestamptz) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.track_v2(text,text,integer,timestamptz) TO %I', who);
  END LOOP;
END $$;
