-- Work threads, step 14 (specs/mm13-path2.md section 1, the correction): what waits is known before the list is counted.
-- An ask left for the owner after the third follow-up was only a flag on the ask, so the lists did not count it and could
-- leave it on a later page. The lists now count it with the conclusions, the proposals and the questions, and a named plan
-- that waits for its lead comes first in the lead's own list. No table changes. Safe to run again.

-- Whether an ask on this work is left for the owner now. An answer, a question, a new pickup, a correction, a cancellation,
-- a recipient who left or a reopening ends it, though the flag stays on the ask.
CREATE OR REPLACE FUNCTION work_threads.owner_waits(inst text, wid uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM ask_track t JOIN work w ON w.installation = t.installation AND w.id = t.work_id
                 WHERE t.installation = inst AND t.work_id = wid AND t.needs_owner AND w.state = 'open'
                   AND t.ask_no > coalesce(w.reopened_no, 0)
                   AND ask_state(inst, t) IN ('sent', 'not_picked_up', 'gone_quiet')) $$;

-- Whether a plan on this work waits for its lead: what plans_v1 says, asked only where steps were named.
CREATE OR REPLACE FUNCTION work_threads.lead_waits(inst text, wid uuid, actor text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT CASE WHEN EXISTS (SELECT 1 FROM next_step s WHERE s.installation = inst AND s.work_id = wid)
         THEN EXISTS (SELECT 1 FROM jsonb_array_elements(plans_v1(inst, wid, actor)) p WHERE jsonb_typeof(p->'for_lead') = 'object')
         ELSE false END $$;

CREATE OR REPLACE FUNCTION work_threads.list_v1(inst text, actor text, lim integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (SELECT coalesce(jsonb_agg(x.item ORDER BY x.waits DESC, x.touched DESC), '[]'::jsonb) FROM (
    SELECT last.at AS touched, w.state = 'open' AND (w.conclusion_no IS NOT NULL OR owner_waits(inst, w.id) OR EXISTS (SELECT 1 FROM guarded_effect g
            WHERE g.installation = inst AND g.work_id = w.id AND g.state = 'proposed')) AS waits, jsonb_build_object('work', w.id, 'ref', w.short_ref, 'title', w.title, 'state', w.state,
        'lead', w.lead, 'source_kind', w.source_kind, 'source_key', w.source_key, 'at', last.at,
        'decision', (SELECT d.body FROM message d WHERE (d.limited_to IS NULL OR actor=ANY(d.limited_to)) AND d.installation = inst AND d.work_id = w.id
                     AND d.no = w.decision_no AND w.state = 'concluded'),
        'needs_owner', w.state = 'open' AND (w.conclusion_no IS NOT NULL OR owner_waits(inst, w.id) OR EXISTS (SELECT 1 FROM guarded_effect g
            WHERE g.installation = inst AND g.work_id = w.id AND g.state = 'proposed'))) AS item
    FROM work w
    JOIN message last ON last.installation = w.installation AND last.work_id = w.id AND last.no = w.last_no
    WHERE w.installation = inst AND is_member(inst, w.id, actor)
    ORDER BY waits DESC, last.at DESC LIMIT greatest(1, least(coalesce(lim, 100), 200))) x);
END $$;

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
             w.state = 'open' AND (w.id = ANY(coalesce(questions, '{}'::uuid[])) OR w.conclusion_no IS NOT NULL OR owner_waits(inst, w.id) OR EXISTS (SELECT 1 FROM guarded_effect g
                  WHERE g.installation = inst AND g.work_id = w.id AND g.state = 'proposed')) AS waits,
             coalesce(w.lead = actor, false) AND lead_waits(inst, w.id, actor) AS for_lead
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
              OR EXISTS (SELECT 1 FROM message d WHERE (d.limited_to IS NULL OR actor=ANY(d.limited_to)) AND d.installation = inst AND d.work_id = x.id AND d.no = x.decision_no
                          AND x.state = 'concluded' AND position(needle IN lower(d.body)) > 0)
              OR EXISTS (SELECT 1 FROM message t WHERE (t.limited_to IS NULL OR actor=ANY(t.limited_to)) AND t.installation = inst AND t.work_id = x.id
                          AND position(needle IN lower(t.body)) > 0))),
    sel AS (
      SELECT * FROM (SELECT y.id FROM mine y WHERE y.waits ORDER BY y.touched DESC, y.id LIMIT 200) a
      UNION ALL
      SELECT * FROM (SELECT z.id FROM shown z WHERE NOT coalesce(only_waiting, false)
                      ORDER BY z.for_lead DESC, z.touched DESC, z.id LIMIT size OFFSET skip) b),
    item AS (
      SELECT s.waits, s.for_lead, s.touched, jsonb_build_object(
        'work', s.id, 'ref', s.short_ref, 'title', s.title, 'state', s.state, 'lead', s.lead,
        'source_kind', s.source_kind, 'source_key', s.source_key, 'at', s.touched, 'needs_owner', s.waits, 'for_lead', s.for_lead,
        'decision', (SELECT d.body FROM message d WHERE (d.limited_to IS NULL OR actor=ANY(d.limited_to)) AND d.installation = inst AND d.work_id = s.id
                      AND d.no = s.decision_no AND s.state = 'concluded'),
        'agents', coalesce((SELECT jsonb_agg(m.participant ORDER BY m.participant) FROM member m
                             WHERE m.installation = inst AND m.work_id = s.id AND m.until_no IS NULL
                               AND m.participant NOT IN (actor, s.lead)), '[]'::jsonb),
        'unread', (SELECT count(*) FROM message u WHERE (u.limited_to IS NULL OR actor=ANY(u.limited_to)) AND u.installation = inst AND u.work_id = s.id AND u.author <> actor
                    AND u.no > coalesce((SELECT max(c.through_no) FROM cursor c WHERE c.installation = inst
                                          AND c.work_id = s.id AND c.participant = actor), 0)),
        'pending', (SELECT count(*) FROM guarded_effect g WHERE g.installation = inst AND g.work_id = s.id
                     AND g.state = 'proposed') + CASE WHEN s.conclusion_no IS NOT NULL AND s.state = 'open' THEN 1 ELSE 0 END
      ) AS j
      FROM mine s WHERE s.id IN (SELECT id FROM sel))
    SELECT jsonb_build_object(
      'waiting', coalesce((SELECT jsonb_agg(i.j ORDER BY i.touched DESC, i.j->>'work') FROM item i WHERE i.waits), '[]'::jsonb),
      'rows', coalesce((SELECT jsonb_agg(i.j ORDER BY i.for_lead DESC, i.touched DESC, i.j->>'work') FROM item i WHERE NOT i.waits), '[]'::jsonb),
      'matched', (SELECT count(*) FROM shown),
      'counts', jsonb_build_object('all', (SELECT count(*) FROM mine), 'waiting', (SELECT count(*) FROM mine WHERE waits),
                 'for_lead', (SELECT count(*) FROM mine WHERE for_lead),
                 'open', (SELECT count(*) FROM mine WHERE state = 'open'),
                 'stopped', (SELECT count(*) FROM mine WHERE state = 'stopped'),
                 'concluded', (SELECT count(*) FROM mine WHERE state = 'concluded'))));
END $$;

-- The same list without questions: one function decides what waits.
CREATE OR REPLACE FUNCTION work_threads.list_page_v1(inst text, actor text, q text, st text, since_day date, until_day date,
                                                     only_waiting boolean, agent text, lim integer, off integer)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT list_page_v2(inst, actor, q, st, since_day, until_day, only_waiting, agent, lim, off, NULL) $$;

REVOKE ALL ON FUNCTION work_threads.owner_waits(text,uuid), work_threads.lead_waits(text,uuid,text) FROM PUBLIC;
