-- Work threads, step 16 (specs/mm13-path2.md section 9): escalations with a severity.
-- One row for each escalation and one dated event for each change, so what was raised, told and settled can be read
-- afterwards. Rows are never deleted and events never change. The portal's program raises by rule; the lead raises in his
-- own words; no other agent can. Sending is the portal's: the record only says what is due, once. Additions only. Safe to
-- run again.

CREATE TABLE IF NOT EXISTS work_threads.escalation (
  installation text NOT NULL, no bigint NOT NULL,
  key text NOT NULL,                      -- what it is about: the same matter is one row while it is open
  severity text NOT NULL CHECK (severity IN ('S1', 'S2', 'S3')),
  kind text NOT NULL CHECK (kind IN ('production', 'secret', 'rights', 'blocked', 'disagreement', 'spend', 'information',
                                     'no_answer', 'plan_waiting', 'workshop_offline', 'recovered', 'run_finished')),
  line text NOT NULL CHECK (btrim(line) <> '' AND char_length(line) <= 200),   -- the platform's fixed words; the only words that are sent
  words text CHECK (char_length(words) <= 600),                                 -- the lead's own; shown in MiniMoi, never sent
  work_id uuid,
  raised_by text NOT NULL,                -- 'platform', or the lead who raised it. Set here, never by a caller's words
  settles text NOT NULL CHECK (settles IN ('rule', 'hand', 'none')),   -- ends when its cause ends, when someone closes it, or at once
  state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'acknowledged', 'resolved')),
  raised_at timestamptz NOT NULL DEFAULT clock_timestamp(), changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  version integer NOT NULL DEFAULT 1, change text NOT NULL DEFAULT 'raised'
    CHECK (change IN ('raised', 'level', 'acknowledged', 'resolved')),          -- what the current version is
  told_version integer NOT NULL DEFAULT 0, told text, told_at timestamptz,      -- how far the owner's phone was told
  attempts integer NOT NULL DEFAULT 0, next_try timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (installation, no),
  FOREIGN KEY (installation, work_id) REFERENCES work_threads.work (installation, id));
CREATE UNIQUE INDEX IF NOT EXISTS escalation_open ON work_threads.escalation (installation, key) WHERE state <> 'resolved';
CREATE INDEX IF NOT EXISTS escalation_key ON work_threads.escalation (installation, key);

CREATE TABLE IF NOT EXISTS work_threads.escalation_event (
  installation text NOT NULL, no bigint NOT NULL, seq bigint GENERATED ALWAYS AS IDENTITY,
  event text NOT NULL, by text NOT NULL, severity text NOT NULL, state text NOT NULL, version integer NOT NULL,
  detail text, at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (installation, no, seq),
  FOREIGN KEY (installation, no) REFERENCES work_threads.escalation (installation, no));
CREATE INDEX IF NOT EXISTS escalation_event_at ON work_threads.escalation_event (installation, at);

REVOKE ALL ON work_threads.escalation, work_threads.escalation_event FROM PUBLIC;

-- A person, or the lead. An agent that is on work and leads none reports on its thread instead.
CREATE OR REPLACE FUNCTION work_threads.may_escalate(inst text, actor text) RETURNS text
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text;
BEGIN
  who := may_act(inst, actor);
  IF who = 'program' OR (who = 'agent' AND NOT EXISTS (SELECT 1 FROM work w WHERE w.installation = inst AND w.lead = actor)
      AND EXISTS (SELECT 1 FROM member m WHERE m.installation = inst AND m.participant = actor)) THEN
    PERFORM fail('forbidden'); END IF;
  RETURN who;
END $$;

CREATE OR REPLACE FUNCTION work_threads.escalation_note(e work_threads.escalation, what text, who text, words text) RETURNS void
LANGUAGE sql SET search_path = pg_catalog, work_threads, pg_temp AS $$
  INSERT INTO escalation_event (installation, no, event, by, severity, state, version, detail)
    VALUES (e.installation, e.no, what, who, e.severity, e.state, e.version, left(words, 600)) $$;

-- How often this lead raised something or changed a level in the last hour: what a loop would do.
CREATE OR REPLACE FUNCTION work_threads.escalations_by(inst text, who text) RETURNS bigint
LANGUAGE sql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT count(*) FROM escalation_event v WHERE v.installation = inst AND v.by = who AND v.event IN ('raised', 'level')
    AND v.at > clock_timestamp() - interval '1 hour' $$;

-- Raise one matter. While the same matter (``k``) is open this returns it and adds nothing, except that another level
-- from the lead changes the row; a rule never puts back a level that somebody changed. A rule's one-time event is raised once for ever, and the lead's same information once a day.
-- by_rule is the calling program's word for itself; the lead's tool always passes false. Refused with 'limit' when the
-- lead raised per_hour already.
CREATE OR REPLACE FUNCTION work_threads.escalate_v1(inst text, actor text, by_rule boolean, k text, sev text, knd text,
                                                    short text, own text, wid uuid, how text, per_hour integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE e escalation%ROWTYPE; author text := CASE WHEN by_rule THEN 'platform' ELSE actor END; done text;
BEGIN
  PERFORM may_escalate(inst, actor);
  IF by_rule IS NULL OR coalesce(k, '') = '' OR sev IS NULL OR sev NOT IN ('S1', 'S2', 'S3') OR how IS NULL
     OR how NOT IN ('rule', 'hand', 'none') OR (how = 'rule' AND NOT by_rule) THEN PERFORM fail('invalid'); END IF;
  IF wid IS NOT NULL AND NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('escalation:' || inst, 0));
  SELECT * INTO e FROM escalation x WHERE x.installation = inst AND x.key = k
    AND (x.state <> 'resolved' OR (by_rule AND how <> 'rule')
         OR (how = 'none' AND x.raised_at > clock_timestamp() - interval '1 day'))
    ORDER BY x.no DESC LIMIT 1;
  IF FOUND AND (e.state = 'resolved' OR e.severity = sev OR by_rule) THEN
    IF own IS NOT NULL AND own IS DISTINCT FROM e.words THEN      -- the newest words are shown; the events keep each
      UPDATE escalation SET words = own WHERE installation = inst AND no = e.no;
      PERFORM escalation_note(e, 'words', author, own); END IF;
    RETURN jsonb_build_object('no', e.no, 'severity', e.severity, 'state', e.state, 'created', false, 'changed', false);
  END IF;
  IF NOT by_rule AND escalations_by(inst, author) >= per_hour THEN PERFORM fail('limit'); END IF;
  IF e.no IS NOT NULL THEN
    UPDATE escalation SET severity = sev, version = version + 1, change = 'level', changed_at = clock_timestamp(),
        words = coalesce(own, words), attempts = 0, next_try = clock_timestamp()
      WHERE installation = inst AND no = e.no RETURNING * INTO e;
    PERFORM escalation_note(e, 'level', author, own);
    RETURN jsonb_build_object('no', e.no, 'severity', e.severity, 'state', e.state, 'created', false, 'changed', true);
  END IF;
  done := CASE WHEN how = 'none' THEN 'resolved' ELSE 'open' END;
  INSERT INTO escalation (installation, no, key, severity, kind, line, words, work_id, raised_by, settles, state)
    SELECT inst, coalesce(max(x.no), 0) + 1, k, sev, knd, short, own, wid, author, how, done
      FROM escalation x WHERE x.installation = inst RETURNING * INTO e;
  PERFORM escalation_note(e, 'raised', author, own);
  RETURN jsonb_build_object('no', e.no, 'severity', e.severity, 'state', e.state, 'created', true, 'changed', true);
END $$;

-- Someone takes it on, closes it, or changes its level. The lead takes on any, but closes and re-levels only what he
-- raised. What ends by rule is closed by nobody: it would be raised again at once. The owner's own change is not sent to
-- him.
CREATE OR REPLACE FUNCTION work_threads.escalation_change_v1(inst text, actor text, n bigint, becomes text, sev text,
                                                             per_hour integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; e escalation%ROWTYPE; was escalation%ROWTYPE; what text;
BEGIN
  who := may_escalate(inst, actor);
  PERFORM pg_advisory_xact_lock(hashtextextended('escalation:' || inst, 0));
  SELECT * INTO was FROM escalation x WHERE x.installation = inst AND x.no = n FOR UPDATE;
  IF NOT FOUND THEN PERFORM fail('not_found'); END IF;
  IF (becomes IS NULL AND sev IS NULL) OR becomes NOT IN ('acknowledged', 'resolved') OR sev NOT IN ('S1', 'S2', 'S3') THEN
    PERFORM fail('invalid'); END IF;
  IF was.state = 'resolved' THEN
    IF becomes = 'resolved' AND sev IS NULL THEN
      RETURN jsonb_build_object('no', n, 'severity', was.severity, 'state', was.state, 'changed', false); END IF;
    PERFORM fail('closed');
  END IF;
  IF becomes = 'resolved' AND was.settles <> 'hand' THEN PERFORM fail('by_rule'); END IF;
  IF who <> 'person' AND was.raised_by <> actor AND (becomes = 'resolved' OR sev IS NOT NULL) THEN PERFORM fail('forbidden'); END IF;
  what := CASE WHEN becomes IS NOT NULL AND becomes <> was.state THEN becomes WHEN sev <> was.severity THEN 'level' END;
  IF what IS NULL THEN
    RETURN jsonb_build_object('no', n, 'severity', was.severity, 'state', was.state, 'changed', false); END IF;
  IF who <> 'person' AND sev <> was.severity AND escalations_by(inst, actor) >= per_hour THEN PERFORM fail('limit'); END IF;
  UPDATE escalation SET state = coalesce(becomes, state), severity = coalesce(sev, severity), version = version + 1,
      change = what, changed_at = clock_timestamp(), attempts = 0, next_try = clock_timestamp(),
      told_version = CASE WHEN who = 'person' THEN version + 1 ELSE told_version END
    WHERE installation = inst AND no = n RETURNING * INTO e;
  IF sev <> was.severity AND what <> 'level' THEN PERFORM escalation_note(e, 'level', actor, NULL); END IF;
  PERFORM escalation_note(e, what, actor, NULL);
  RETURN jsonb_build_object('no', n, 'severity', e.severity, 'state', e.state, 'changed', true);
END $$;

-- One rule's matters as they are now: every open one of that rule (its keys start with ``prefix``) that is not in
-- ``current`` has ended. One the phone was never told of ends without a message.
CREATE OR REPLACE FUNCTION work_threads.escalation_settle_v1(inst text, actor text, prefix text, current_keys text[])
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE e escalation%ROWTYPE; n integer := 0;
BEGIN
  PERFORM may_escalate(inst, actor);
  IF coalesce(prefix, '') = '' OR current_keys IS NULL THEN PERFORM fail('invalid'); END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('escalation:' || inst, 0));
  FOR e IN UPDATE escalation x SET state = 'resolved', version = version + 1, change = 'resolved',
        changed_at = clock_timestamp(), attempts = 0, next_try = clock_timestamp(),
        told_version = CASE WHEN told_version = 0 THEN version + 1 ELSE told_version END
      WHERE x.installation = inst AND x.state <> 'resolved' AND x.settles = 'rule' AND starts_with(x.key, prefix)
        AND NOT x.key = ANY(current_keys) RETURNING * LOOP
    PERFORM escalation_note(e, 'resolved', 'platform', NULL);
    n := n + 1;
  END LOOP;
  RETURN n;
END $$;

-- One row as the readers and the sender get it.
CREATE OR REPLACE FUNCTION work_threads.escalation_row(e work_threads.escalation) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT jsonb_build_object('no', e.no, 'severity', e.severity, 'kind', e.kind, 'line', e.line, 'words', e.words,
    'work', e.work_id, 'ref', w.short_ref, 'conversation', CASE WHEN w.source_kind = 'conversation' THEN w.source_key END,
    'raised_by', e.raised_by, 'settles', e.settles, 'state', e.state, 'raised_at', e.raised_at, 'changed_at', e.changed_at,
    'version', e.version, 'change', e.change, 'told', e.told, 'told_at', e.told_at, 'pending', e.told_version < e.version,
    'attempts', e.attempts)
  FROM (SELECT 1) one LEFT JOIN work w ON w.installation = e.installation AND w.id = e.work_id $$;

-- The next change the phone has not been told of, taken for one sender: the highest level first, then the oldest. A change
-- at a level outside ``levels`` is marked silenced and never sent later; one that could not be sent for a day is given up.
-- Above per_hour messages in an hour only S1 goes; the rest wait. Taking it moves its next try, so two senders never have
-- it together, and one that died before told_v1 leaves it to be tried again.
CREATE OR REPLACE FUNCTION work_threads.escalation_claim_v1(inst text, actor text, levels text[], per_hour integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE e escalation%ROWTYPE; sent bigint;
BEGIN
  PERFORM may_escalate(inst, actor);
  PERFORM pg_advisory_xact_lock(hashtextextended('escalation:' || inst, 0));
  FOR e IN UPDATE escalation x SET told_version = version,
        told = CASE WHEN severity = ANY(levels) THEN 'given_up' ELSE 'silenced' END, told_at = clock_timestamp()
      WHERE x.installation = inst AND x.told_version < x.version
        AND (NOT x.severity = ANY(levels) OR x.changed_at < clock_timestamp() - interval '1 day') RETURNING * LOOP
    PERFORM escalation_note(e, e.told, 'platform', NULL);
  END LOOP;
  SELECT count(*) INTO sent FROM escalation_event v WHERE v.installation = inst AND v.event IN ('sent', 'unknown')
    AND v.at > clock_timestamp() - interval '1 hour';
  UPDATE escalation SET attempts = attempts + 1,
      next_try = clock_timestamp() + make_interval(mins => least(60, (2 ^ least(attempts + 1, 6))::integer))
    WHERE installation = inst AND no = (SELECT x.no FROM escalation x WHERE x.installation = inst
        AND x.told_version < x.version AND x.next_try <= clock_timestamp() AND (x.severity = 'S1' OR sent < per_hour)
        ORDER BY x.severity, x.changed_at, x.no LIMIT 1)
    RETURNING * INTO e;
  RETURN CASE WHEN e.no IS NULL THEN NULL ELSE escalation_row(e) END;
END $$;

-- What came of sending the version that was claimed. sent, and unknown (it may have gone), are not sent again; refused
-- (nothing went) is tried again at its next try.
CREATE OR REPLACE FUNCTION work_threads.escalation_told_v1(inst text, actor text, n bigint, ver integer, came text, code text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE e escalation%ROWTYPE;
BEGIN
  PERFORM may_escalate(inst, actor);
  IF came IS NULL OR came NOT IN ('sent', 'unknown', 'refused') THEN PERFORM fail('invalid'); END IF;
  UPDATE escalation SET told = came, told_at = clock_timestamp(),
      told_version = CASE WHEN came = 'refused' THEN told_version ELSE greatest(told_version, ver) END
    WHERE installation = inst AND no = n AND ver <= version RETURNING * INTO e;
  IF e.no IS NULL THEN PERFORM fail('not_found'); END IF;
  PERFORM escalation_note(e, came, 'platform', code);
END $$;

-- What is not settled (highest level first), and what was settled in the last ``hours``. Read-only.
CREATE OR REPLACE FUNCTION work_threads.escalations_v1(inst text, actor text, hours integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_escalate(inst, actor);
  RETURN jsonb_build_object(
    'open', (SELECT coalesce(jsonb_agg(escalation_row(x) ORDER BY x.severity, x.no), '[]'::jsonb) FROM escalation x
             WHERE x.installation = inst AND x.state <> 'resolved'),
    'settled', (SELECT coalesce(jsonb_agg(escalation_row(x) ORDER BY x.no DESC), '[]'::jsonb) FROM
             (SELECT * FROM escalation y WHERE y.installation = inst AND y.state = 'resolved'
              AND y.changed_at > clock_timestamp() - make_interval(hours => hours) ORDER BY y.no DESC LIMIT 200) x));
END $$;

-- What the portal's rules look at on the work this lead leads: plans that wait for him (and since when), asks answered
-- after a follow-up, and plans that ran to their end. The last two only when it happened in the last ``hours``.
CREATE OR REPLACE FUNCTION work_threads.escalation_facts_v1(inst text, actor text, hours integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE since timestamptz := clock_timestamp() - make_interval(hours => hours);
BEGIN
  PERFORM may_escalate(inst, actor);
  RETURN jsonb_build_object(
    'waits', (SELECT coalesce(jsonb_agg(jsonb_build_object('work', w.id, 'assignment', p.plan->'assignment',
          'step', p.plan->'for_lead'->'step', 'since', coalesce(
            (SELECT r.at FROM step_result r WHERE r.installation = inst AND r.work_id = w.id AND r.for_lead
              AND r.ask_no = (p.plan->>'assignment')::bigint AND r.step = (p.plan->'for_lead'->>'step')::integer),
            (SELECT max(v.at) FROM ask_event v WHERE v.installation = inst AND v.work_id = w.id
              AND v.ask_no = (p.plan->'for_lead'->>'message')::bigint),
            (SELECT m.at FROM message m WHERE m.installation = inst AND m.work_id = w.id
              AND m.no = (p.plan->'for_lead'->>'message')::bigint)))), '[]'::jsonb)
        FROM work w CROSS JOIN LATERAL jsonb_array_elements(plans_v1(inst, w.id, actor)) AS p(plan)
        WHERE w.installation = inst AND w.lead = actor AND w.state = 'open' AND is_member(inst, w.id, actor)
          AND EXISTS (SELECT 1 FROM next_step s WHERE s.installation = inst AND s.work_id = w.id)
          AND jsonb_typeof(p.plan->'for_lead') = 'object'),
    'recovered', (SELECT coalesce(jsonb_agg(jsonb_build_object('work', w.id, 'no', t.ask_no, 'target', t.target,
          'follow_ups', t.follow_ups)), '[]'::jsonb)
        FROM ask_track t JOIN work w ON w.installation = t.installation AND w.id = t.work_id
        JOIN message a ON a.installation = t.installation AND a.work_id = t.work_id AND a.kind = 'answer' AND a.reply_no = t.ask_no
        WHERE t.installation = inst AND w.lead = actor AND is_member(inst, w.id, actor) AND a.at > since AND a.author = t.target
          AND t.follow_ups > 0 AND NOT t.needs_owner AND t.state NOT IN ('superseded', 'cancelled', 'cancel_requested')),
    'finished', (SELECT coalesce(jsonb_agg(jsonb_build_object('work', f.work_id, 'assignment', f.assignment, 'steps', f.steps,
          'started', f.started, 'ended', f.ended)), '[]'::jsonb)
        FROM (SELECT w.id AS work_id, p.assignment, count(*) AS steps, min(m.at) AS started, max(r.at) AS ended
                FROM work w CROSS JOIN LATERAL plan_asks(inst, w.id) p
                JOIN message m ON m.installation = inst AND m.work_id = w.id AND m.no = p.no
                LEFT JOIN step_result r ON r.installation = inst AND r.work_id = w.id AND r.ask_no = p.assignment AND r.step = p.step
               WHERE w.installation = inst AND w.lead = actor AND is_member(inst, w.id, actor)
               GROUP BY w.id, p.assignment
              HAVING count(r.step) = count(*) AND count(*) > 1 AND NOT bool_or(r.for_lead)) f
        WHERE f.ended > since));
END $$;

-- The last ``hours`` on the work this lead leads, in numbers, for the morning record. Read-only.
CREATE OR REPLACE FUNCTION work_threads.report_v1(inst text, actor text, hours integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE since timestamptz := clock_timestamp() - make_interval(hours => hours);
BEGIN
  PERFORM may_escalate(inst, actor);
  RETURN (SELECT jsonb_build_object(
      'asked', count(*) FILTER (WHERE m.kind = 'ask' AND m.origin IS DISTINCT FROM 'rule_next_step'),
      'handed_on', count(*) FILTER (WHERE m.kind = 'ask' AND m.origin = 'rule_next_step'),
      'answered', count(*) FILTER (WHERE m.kind = 'answer'))
    FROM message m JOIN work w ON w.installation = m.installation AND w.id = m.work_id
    WHERE m.installation = inst AND w.lead = actor AND is_member(inst, w.id, actor) AND m.at > since);
END $$;

REVOKE ALL ON FUNCTION work_threads.may_escalate(text,text), work_threads.escalations_by(text,text),
  work_threads.escalation_note(work_threads.escalation,text,text,text), work_threads.escalation_row(work_threads.escalation),
  work_threads.escalate_v1(text,text,boolean,text,text,text,text,text,uuid,text,integer),
  work_threads.escalation_change_v1(text,text,bigint,text,text,integer),
  work_threads.escalation_settle_v1(text,text,text,text[]), work_threads.escalation_claim_v1(text,text,text[],integer),
  work_threads.escalation_told_v1(text,text,bigint,integer,text,text), work_threads.escalations_v1(text,text,integer),
  work_threads.escalation_facts_v1(text,text,integer), work_threads.report_v1(text,text,integer) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION '
                   'work_threads.escalate_v1(text,text,boolean,text,text,text,text,text,uuid,text,integer), '
                   'work_threads.escalation_change_v1(text,text,bigint,text,text,integer), '
                   'work_threads.escalation_settle_v1(text,text,text,text[]), '
                   'work_threads.escalation_claim_v1(text,text,text[],integer), '
                   'work_threads.escalation_told_v1(text,text,bigint,integer,text,text), '
                   'work_threads.escalations_v1(text,text,integer), work_threads.escalation_facts_v1(text,text,integer), '
                   'work_threads.report_v1(text,text,integer) TO %I', who);
  END LOOP;
END $$;
