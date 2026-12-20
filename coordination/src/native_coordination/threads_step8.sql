-- Owner waiting list. The caller can pin open work it can already see.
-- Apply before switching the portal. Existing clients keep the original function.
CREATE OR REPLACE FUNCTION work_threads.list_page_v2(inst text, actor text, q text, st text, since_day date, until_day date,
                                                     only_waiting boolean, agent text, lim integer, off integer, questions uuid[])
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE needle text := lower(btrim(coalesce(q, '')));
        size integer := greatest(1, least(coalesce(lim, 50), 200));
        skip integer := greatest(0, coalesce(off, 0));
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (
    WITH mine AS (
      SELECT w.id, w.short_ref, w.title, w.state, w.lead, w.source_kind, w.source_key, w.last_no, w.decision_no, w.conclusion_no,
             last.at AS touched,
             w.state = 'open' AND (w.id = ANY(coalesce(questions, '{}'::uuid[])) OR w.conclusion_no IS NOT NULL OR EXISTS (SELECT 1 FROM guarded_effect g
                  WHERE g.installation = inst AND g.work_id = w.id AND g.state = 'proposed')) AS waits
        FROM work w
        JOIN message last ON last.installation = w.installation AND last.work_id = w.id AND last.no = w.last_no
       WHERE w.installation = inst AND is_member(inst, w.id, actor)),
    shown AS (
      SELECT x.* FROM mine x
       WHERE NOT x.waits
         AND (coalesce(st, '') = '' OR x.state = st)
         AND (since_day IS NULL OR (x.touched AT TIME ZONE 'UTC')::date >= since_day)
         AND (until_day IS NULL OR (x.touched AT TIME ZONE 'UTC')::date <= until_day)
         AND (coalesce(agent, '') = '' OR is_member(inst, x.id, agent))
         AND (needle = ''
              OR position(needle IN lower(x.short_ref || ' ' || x.title)) > 0
              OR EXISTS (SELECT 1 FROM message d WHERE d.installation = inst AND d.work_id = x.id AND d.no = x.decision_no
                          AND x.state = 'concluded' AND position(needle IN lower(d.body)) > 0)
              OR EXISTS (SELECT 1 FROM message t WHERE t.installation = inst AND t.work_id = x.id
                          AND position(needle IN lower(t.body)) > 0))),
    sel AS (
      SELECT * FROM (SELECT y.id FROM mine y WHERE y.waits ORDER BY y.touched DESC, y.id LIMIT 200) a
      UNION ALL
      SELECT * FROM (SELECT z.id FROM shown z WHERE NOT coalesce(only_waiting, false)
                      ORDER BY z.touched DESC, z.id LIMIT size OFFSET skip) b),
    item AS (
      SELECT s.waits, s.touched, jsonb_build_object(
        'work', s.id, 'ref', s.short_ref, 'title', s.title, 'state', s.state, 'lead', s.lead,
        'source_kind', s.source_kind, 'source_key', s.source_key, 'at', s.touched, 'needs_owner', s.waits,
        'decision', (SELECT d.body FROM message d WHERE d.installation = inst AND d.work_id = s.id
                      AND d.no = s.decision_no AND s.state = 'concluded'),
        'agents', coalesce((SELECT jsonb_agg(m.participant ORDER BY m.participant) FROM member m
                             WHERE m.installation = inst AND m.work_id = s.id AND m.until_no IS NULL
                               AND m.participant NOT IN (actor, s.lead)), '[]'::jsonb),
        'unread', (SELECT count(*) FROM message u WHERE u.installation = inst AND u.work_id = s.id AND u.author <> actor
                    AND u.no > coalesce((SELECT max(c.through_no) FROM cursor c WHERE c.installation = inst
                                          AND c.work_id = s.id AND c.participant = actor), 0)),
        'pending', (SELECT count(*) FROM guarded_effect g WHERE g.installation = inst AND g.work_id = s.id
                     AND g.state = 'proposed') + CASE WHEN s.conclusion_no IS NOT NULL AND s.state = 'open' THEN 1 ELSE 0 END
      ) AS j
      FROM mine s WHERE s.id IN (SELECT id FROM sel))
    SELECT jsonb_build_object(
      'waiting', coalesce((SELECT jsonb_agg(i.j ORDER BY i.touched DESC, i.j->>'work') FROM item i WHERE i.waits), '[]'::jsonb),
      'rows', coalesce((SELECT jsonb_agg(i.j ORDER BY i.touched DESC, i.j->>'work') FROM item i WHERE NOT i.waits), '[]'::jsonb),
      'matched', (SELECT count(*) FROM shown),
      'counts', jsonb_build_object('all', (SELECT count(*) FROM mine), 'waiting', (SELECT count(*) FROM mine WHERE waits),
                 'open', (SELECT count(*) FROM mine WHERE state = 'open'),
                 'stopped', (SELECT count(*) FROM mine WHERE state = 'stopped'),
                 'concluded', (SELECT count(*) FROM mine WHERE state = 'concluded'))));
END $$;

REVOKE ALL ON FUNCTION work_threads.list_page_v2(text,text,text,text,date,date,boolean,text,integer,integer,uuid[]) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.list_page_v2(text,text,text,text,date,date,boolean,text,integer,integer,uuid[]) TO %I', who);
  END LOOP;
END $$;
