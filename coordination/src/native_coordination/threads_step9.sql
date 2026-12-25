CREATE OR REPLACE FUNCTION work_threads.read_v1(inst text, wid uuid, actor text, after_no bigint, lim integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; rows jsonb; upto bigint;
BEGIN
  PERFORM may_act(inst, actor);
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object('no', s.no, 'author', s.author, 'kind', s.kind, 'body', CASE WHEN (s.limited_to IS NULL OR actor=ANY(s.limited_to)) THEN s.body ELSE '[restricted]' END,
           'target', CASE WHEN (s.limited_to IS NULL OR actor=ANY(s.limited_to)) THEN s.target END, 'reply_no', CASE WHEN (s.limited_to IS NULL OR actor=ANY(s.limited_to)) THEN s.reply_no END, 'at', s.at) ORDER BY s.no), '[]'::jsonb), max(s.no)
    INTO rows, upto
    FROM (SELECT * FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.no > coalesce(after_no, 0)
          ORDER BY m.no LIMIT greatest(1, least(coalesce(lim, 100), 200))) s;
  RETURN jsonb_build_object(
    'work', jsonb_build_object('id', w.id, 'ref', w.short_ref, 'title', w.title, 'state', w.state, 'lead', w.lead,
                               'head', w.last_no, 'source_key', w.source_key),
    'members', (SELECT jsonb_agg(jsonb_build_object('participant', m.participant, 'role', m.role, 'from', m.from_no)
                                 ORDER BY m.from_no, m.participant)
                FROM member m WHERE m.installation = inst AND m.work_id = wid AND m.until_no IS NULL),
    'messages', rows, 'next', coalesce(upto, coalesce(after_no, 0)));
END $$;

CREATE OR REPLACE FUNCTION work_threads.pending_v1(inst text, actor text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('work', w.id, 'ref', w.short_ref, 'no', m.no,
            'target', m.target, 'body', m.body, 'source_key', w.source_key) ORDER BY m.at, m.no), '[]'::jsonb)
    FROM message m JOIN work w ON w.installation = m.installation AND w.id = m.work_id
    WHERE m.installation = inst AND (m.limited_to IS NULL OR actor=ANY(m.limited_to)) AND m.kind = 'ask' AND w.state = 'open' AND is_member(inst, w.id, actor)
      AND is_member(inst, w.id, m.target) AND m.no > coalesce(w.reopened_no, 0)
      AND NOT EXISTS (SELECT 1 FROM message a WHERE a.installation = m.installation AND a.work_id = m.work_id
                      AND a.kind = 'answer' AND a.reply_no = m.no));
END $$;

CREATE OR REPLACE FUNCTION work_threads.outcome_v1(inst text, wid uuid, actor text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE;
BEGIN
  PERFORM may_act(inst, actor);
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  RETURN jsonb_build_object('state', w.state, 'reopened_no', coalesce(w.reopened_no, 0),
    'proposed', (SELECT jsonb_build_object('no', m.no, 'body', m.body, 'by', m.author) FROM message m
                 WHERE m.installation = inst AND m.work_id = wid AND (m.limited_to IS NULL OR actor=ANY(m.limited_to)) AND m.no = w.conclusion_no),
    'decision', (SELECT jsonb_build_object('no', m.no, 'body', m.body, 'at', m.at, 'rests_on', CASE WHEN m.evidence_nos IS NOT NULL THEN ARRAY(SELECT e.no FROM unnest(m.evidence_nos) WITH ORDINALITY r(num,ord) JOIN message e ON e.installation=inst AND e.work_id=wid AND e.no=r.num WHERE (e.limited_to IS NULL OR actor=ANY(e.limited_to)) ORDER BY r.ord) END) FROM message m
                 WHERE m.installation = inst AND m.work_id = wid AND (m.limited_to IS NULL OR actor=ANY(m.limited_to)) AND m.no = w.decision_no AND w.state = 'concluded'));
END $$;

CREATE OR REPLACE FUNCTION work_threads.list_v1(inst text, actor text, lim integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (SELECT coalesce(jsonb_agg(x.item ORDER BY x.waits DESC, x.touched DESC), '[]'::jsonb) FROM (
    SELECT last.at AS touched, w.state = 'open' AND (w.conclusion_no IS NOT NULL OR EXISTS (SELECT 1 FROM guarded_effect g
            WHERE g.installation = inst AND g.work_id = w.id AND g.state = 'proposed')) AS waits, jsonb_build_object('work', w.id, 'ref', w.short_ref, 'title', w.title, 'state', w.state,
        'lead', w.lead, 'source_kind', w.source_kind, 'source_key', w.source_key, 'at', last.at,
        'decision', (SELECT d.body FROM message d WHERE (d.limited_to IS NULL OR actor=ANY(d.limited_to)) AND d.installation = inst AND d.work_id = w.id
                     AND d.no = w.decision_no AND w.state = 'concluded'),
        'needs_owner', w.state = 'open' AND (w.conclusion_no IS NOT NULL OR EXISTS (SELECT 1 FROM guarded_effect g
            WHERE g.installation = inst AND g.work_id = w.id AND g.state = 'proposed'))) AS item
    FROM work w
    JOIN message last ON last.installation = w.installation AND last.work_id = w.id AND last.no = w.last_no
    WHERE w.installation = inst AND is_member(inst, w.id, actor)
    ORDER BY waits DESC, last.at DESC LIMIT greatest(1, least(coalesce(lim, 100), 200))) x);
END $$;

CREATE OR REPLACE FUNCTION work_threads.list_page_v1(inst text, actor text, q text, st text, since_day date, until_day date,
                                                     only_waiting boolean, agent text, lim integer, off integer)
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
             w.state = 'open' AND (w.conclusion_no IS NOT NULL OR EXISTS (SELECT 1 FROM guarded_effect g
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
              OR EXISTS (SELECT 1 FROM message d WHERE (d.limited_to IS NULL OR actor=ANY(d.limited_to)) AND d.installation = inst AND d.work_id = x.id AND d.no = x.decision_no
                          AND x.state = 'concluded' AND position(needle IN lower(d.body)) > 0)
              OR EXISTS (SELECT 1 FROM message t WHERE (t.limited_to IS NULL OR actor=ANY(t.limited_to)) AND t.installation = inst AND t.work_id = x.id
                          AND position(needle IN lower(t.body)) > 0))),
    sel AS (
      SELECT * FROM (SELECT y.id FROM mine y WHERE y.waits ORDER BY y.touched DESC LIMIT 200) a
      UNION ALL
      SELECT * FROM (SELECT z.id FROM shown z WHERE NOT coalesce(only_waiting, false)
                      ORDER BY z.touched DESC LIMIT size OFFSET skip) b),
    item AS (
      SELECT s.waits, s.touched, jsonb_build_object(
        'work', s.id, 'ref', s.short_ref, 'title', s.title, 'state', s.state, 'lead', s.lead,
        'source_kind', s.source_kind, 'source_key', s.source_key, 'at', s.touched, 'needs_owner', s.waits,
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
      'waiting', coalesce((SELECT jsonb_agg(i.j ORDER BY i.touched DESC) FROM item i WHERE i.waits), '[]'::jsonb),
      'rows', coalesce((SELECT jsonb_agg(i.j ORDER BY i.touched DESC) FROM item i WHERE NOT i.waits), '[]'::jsonb),
      'matched', (SELECT count(*) FROM shown),
      'counts', jsonb_build_object('all', (SELECT count(*) FROM mine), 'waiting', (SELECT count(*) FROM mine WHERE waits),
                 'open', (SELECT count(*) FROM mine WHERE state = 'open'),
                 'stopped', (SELECT count(*) FROM mine WHERE state = 'stopped'),
                 'concluded', (SELECT count(*) FROM mine WHERE state = 'concluded'))));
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
              OR EXISTS (SELECT 1 FROM message d WHERE (d.limited_to IS NULL OR actor=ANY(d.limited_to)) AND d.installation = inst AND d.work_id = x.id AND d.no = x.decision_no
                          AND x.state = 'concluded' AND position(needle IN lower(d.body)) > 0)
              OR EXISTS (SELECT 1 FROM message t WHERE (t.limited_to IS NULL OR actor=ANY(t.limited_to)) AND t.installation = inst AND t.work_id = x.id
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
      'rows', coalesce((SELECT jsonb_agg(i.j ORDER BY i.touched DESC, i.j->>'work') FROM item i WHERE NOT i.waits), '[]'::jsonb),
      'matched', (SELECT count(*) FROM shown),
      'counts', jsonb_build_object('all', (SELECT count(*) FROM mine), 'waiting', (SELECT count(*) FROM mine WHERE waits),
                 'open', (SELECT count(*) FROM mine WHERE state = 'open'),
                 'stopped', (SELECT count(*) FROM mine WHERE state = 'stopped'),
                 'concluded', (SELECT count(*) FROM mine WHERE state = 'concluded'))));
END $$;
