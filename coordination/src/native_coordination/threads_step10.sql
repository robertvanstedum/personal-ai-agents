-- Work threads, step 10 (MiniMoi 1.3 B16 and B17; Spec 60 sections 4 to 6): what became of each ask.
-- One brief can go to several recipients, and each ask is followed on its own: sent, picked up, waiting on a question,
-- answered, corrected, cancelled, gone quiet. It is all held here, so a worker or portal restart loses none of it.
-- Additions only, and safe to run again. One earlier function is replaced, with one case added: correction_pending.
-- post_v1, pending_v1 and read_v1 are left as they are. An answer is still one message per ask, posted with post_v1.

CREATE TABLE IF NOT EXISTS work_threads.ask_track (
  installation text NOT NULL, work_id uuid NOT NULL, ask_no bigint NOT NULL, target text NOT NULL,
  brief_id uuid,                          -- the asks of one brief share it
  state text NOT NULL DEFAULT 'sent'
    CHECK (state IN ('sent','picked_up','waiting','cancel_requested','cancelled','superseded')),
  attempt integer NOT NULL DEFAULT 1,     -- goes up each time a recipient that went quiet is offered the ask again
  pickup_s integer NOT NULL DEFAULT 120 CHECK (pickup_s BETWEEN 5 AND 86400),
  sent_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  due_at timestamptz NOT NULL,            -- picked up by then, or it is overdue
  picked_at timestamptz, picked_revision bigint, lease_until timestamptz,
  follow_ups integer NOT NULL DEFAULT 0, next_follow_up timestamptz, needs_owner boolean NOT NULL DEFAULT false,
  supersedes bigint, superseded_by bigint,
  waiting_no bigint,                      -- the recipient's question it waits on
  clarified_no bigint,                    -- the words that answered it
  resume_taken boolean NOT NULL DEFAULT true,   -- false from the clarification until the recipient has been told, once
  cancel_no bigint,
  PRIMARY KEY (installation, work_id, ask_no),
  FOREIGN KEY (installation, work_id, ask_no) REFERENCES work_threads.message (installation, work_id, no));
CREATE INDEX IF NOT EXISTS ask_track_brief ON work_threads.ask_track (installation, brief_id) WHERE brief_id IS NOT NULL;

-- Dated progress, one row per advance (Codex's note on Spec 60 section 4: a single latest state cannot say who received
-- which change when). It records what a client reported. It is not proof of anyone's attention.
CREATE TABLE IF NOT EXISTS work_threads.ask_event (
  installation text NOT NULL, work_id uuid NOT NULL, ask_no bigint NOT NULL, seq bigint GENERATED ALWAYS AS IDENTITY,
  event text NOT NULL, by text NOT NULL, attempt integer NOT NULL, revision bigint,
  at timestamptz NOT NULL DEFAULT clock_timestamp(), detail text,
  PRIMARY KEY (installation, work_id, ask_no, seq),
  FOREIGN KEY (installation, work_id, ask_no) REFERENCES work_threads.ask_track (installation, work_id, ask_no));

REVOKE ALL ON work_threads.ask_track, work_threads.ask_event FROM PUBLIC;

-- The tracking row of an ask, made on first use for an ask that was posted with post_v1. The caller holds the work row
-- lock, has checked membership, and gets a refusal if the number is not an ask.
CREATE OR REPLACE FUNCTION work_threads.track_of(inst text, wid uuid, n bigint) RETURNS work_threads.ask_track
LANGUAGE plpgsql SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE t ask_track%ROWTYPE; m message%ROWTYPE;
BEGIN
  SELECT * INTO t FROM ask_track x WHERE x.installation = inst AND x.work_id = wid AND x.ask_no = n;
  IF FOUND THEN RETURN t; END IF;
  SELECT * INTO m FROM message x WHERE x.installation = inst AND x.work_id = wid AND x.no = n AND x.kind = 'ask';
  IF NOT FOUND THEN PERFORM fail('invalid'); END IF;
  INSERT INTO ask_track (installation, work_id, ask_no, target, sent_at, due_at)
    VALUES (inst, wid, n, m.target, m.at, m.at + interval '120 seconds')
    ON CONFLICT DO NOTHING RETURNING * INTO t;
  IF FOUND THEN
    INSERT INTO ask_event (installation, work_id, ask_no, event, by, attempt, revision, at)
      VALUES (inst, wid, n, 'sent', m.author, 1, n, m.at);
  ELSE                                    -- track_v1 made it in the meantime
    SELECT * INTO t FROM ask_track x WHERE x.installation = inst AND x.work_id = wid AND x.ask_no = n;
  END IF;
  RETURN t;
END $$;

-- An ask posted with post_v1 has no tracking row until someone touches it, so it could never be overdue. The lead (or a
-- person) calls this before reading the overdue list: every unanswered ask on its open work is followed from the time
-- it was posted. Running it again adds nothing.
CREATE OR REPLACE FUNCTION work_threads.track_v1(inst text, actor text, pickup_within_s integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; secs integer := coalesce(pickup_within_s, 120); made integer;
BEGIN
  who := may_act(inst, actor);
  IF secs NOT BETWEEN 5 AND 86400 THEN PERFORM fail('invalid'); END IF;
  WITH fresh AS (
    INSERT INTO ask_track (installation, work_id, ask_no, target, pickup_s, sent_at, due_at)
    SELECT m.installation, m.work_id, m.no, m.target, secs, m.at, m.at + make_interval(secs => secs)
      FROM message m JOIN work w ON w.installation = m.installation AND w.id = m.work_id
      WHERE m.installation = inst AND m.kind = 'ask' AND w.state = 'open' AND is_member(inst, w.id, actor)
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

CREATE OR REPLACE FUNCTION work_threads.ask_note(inst text, wid uuid, n bigint, what text, who text, att integer,
                                                 rev bigint, words text) RETURNS void
LANGUAGE sql SET search_path = pg_catalog, work_threads, pg_temp AS $$
  INSERT INTO ask_event (installation, work_id, ask_no, event, by, attempt, revision, detail)
    VALUES (inst, wid, n, what, who, att, rev, left(words, 500)) $$;

CREATE OR REPLACE FUNCTION work_threads.answer_of(inst text, wid uuid, n bigint) RETURNS bigint
LANGUAGE sql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT a.no FROM message a WHERE a.installation = inst AND a.work_id = wid AND a.kind = 'answer' AND a.reply_no = n $$;

-- The message limit of step 3, for the functions here that post for an agent. Same rule, same words.
CREATE OR REPLACE FUNCTION work_threads.cap_after(inst text, wid uuid, actor text, who text, cap_from bigint, hash text)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  IF who <> 'person' AND (SELECT count(*) FROM message m WHERE m.installation = inst AND m.work_id = wid
        AND m.author = actor AND m.kind IN ('note', 'ask', 'answer', 'proposal') AND m.no > cap_from
        AND m.at > now() - interval '1 hour') >= 20 THEN
    PERFORM append(inst, wid, actor, 'system', actor || ' reached 20 messages in an hour; paused until the owner resumes',
                   NULL, NULL, gen_random_uuid(), hash);
    UPDATE work SET state = 'stopped' WHERE installation = inst AND id = wid;
  END IF;
END $$;

-- One command id per recipient or part, derived from the caller's, so a retry of the whole command repeats each part.
CREATE OR REPLACE FUNCTION work_threads.part_id(cid uuid, part text) RETURNS uuid
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT left(encode(sha256(convert_to(cid::text || ':' || part, 'UTF8')), 'hex'), 32)::uuid $$;

-- B16. One brief, the same words, to several members: all of the asks or none. The lead or a person sends it.
CREATE OR REPLACE FUNCTION work_threads.brief_v1(inst text, wid uuid, actor text, cid uuid, txt text, targets text[],
                                                 pickup_within_s integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; hash text; w work%ROWTYPE; tgt text; n bigint; made jsonb := '[]'::jsonb; old record;
        secs integer := coalesce(pickup_within_s, 120);
BEGIN
  who := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('brief', wid, txt, targets, secs)::text, 'UTF8')), 'hex');
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  -- A retry returns the asks the first call made. Changed words or recipients under the same command are refused.
  SELECT jsonb_agg(jsonb_build_object('target', t.target, 'no', t.ask_no) ORDER BY t.ask_no) AS asks,
         bool_and(m.input_hash = hash) AS same INTO old
    FROM ask_track t JOIN message m ON (m.installation, m.work_id, m.no) = (t.installation, t.work_id, t.ask_no)
    WHERE t.installation = inst AND t.work_id = wid AND t.brief_id = cid AND m.author = actor;
  IF old.asks IS NOT NULL THEN
    IF NOT old.same THEN PERFORM fail('key_conflict'); END IF;
    RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'brief', cid, 'asks', old.asks, 'created', false);
  END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  IF actor <> w.lead AND who <> 'person' THEN PERFORM fail('forbidden'); END IF;
  IF txt IS NULL OR btrim(txt) = '' OR char_length(txt) > 16000 OR targets IS NULL
     OR cardinality(targets) NOT BETWEEN 1 AND 8 OR secs NOT BETWEEN 5 AND 86400
     OR cardinality(targets) <> (SELECT count(DISTINCT x) FROM unnest(targets) x WHERE x IS NOT NULL)
     THEN PERFORM fail('invalid'); END IF;
  FOREACH tgt IN ARRAY targets LOOP
    IF tgt = actor OR NOT is_member(inst, wid, tgt) THEN PERFORM fail('invalid'); END IF;
  END LOOP;
  FOREACH tgt IN ARRAY targets LOOP
    n := append(inst, wid, actor, 'ask', txt, tgt, NULL, part_id(cid, tgt), hash);
    INSERT INTO ask_track (installation, work_id, ask_no, target, brief_id, pickup_s, due_at)
      VALUES (inst, wid, n, tgt, cid, secs, clock_timestamp() + make_interval(secs => secs));
    PERFORM ask_note(inst, wid, n, 'sent', actor, 1, n, NULL);
    made := made || jsonb_build_object('target', tgt, 'no', n);
  END LOOP;
  PERFORM cap_after(inst, wid, actor, who, w.cap_from, hash);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'brief', cid, 'asks', made, 'created', true);
END $$;

-- The recipient's client says it has the ask, and is told the thread number it was handed up to. Saying it again
-- (a lost reply, a reconnect, a sign of life) changes nothing but the lease, so nothing is ever done twice.
-- Stopped work hands out nothing new. A clarification that arrived is passed on here, once.
CREATE OR REPLACE FUNCTION work_threads.pickup_v1(inst text, wid uuid, actor text, n bigint, lease_s integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; t ask_track%ROWTYPE; first boolean := false; resume jsonb; secs integer := coalesce(lease_s, 300);
BEGIN
  PERFORM may_act(inst, actor);
  IF secs NOT BETWEEN 5 AND 86400 THEN PERFORM fail('invalid'); END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  t := track_of(inst, wid, n);
  IF t.target <> actor THEN PERFORM fail('not_found'); END IF;
  IF answer_of(inst, wid, n) IS NOT NULL THEN
    RETURN jsonb_build_object('no', n, 'state', 'answered', 'first', false, 'attempt', t.attempt);
  END IF;
  IF t.state IN ('superseded', 'cancelled', 'cancel_requested') THEN
    RETURN jsonb_build_object('no', n, 'state', t.state, 'first', false, 'attempt', t.attempt,
                              'superseded_by', t.superseded_by);
  END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  IF t.state = 'sent' THEN
    first := true;
    UPDATE ask_track SET state = 'picked_up', picked_at = clock_timestamp(), picked_revision = w.last_no,
        lease_until = clock_timestamp() + make_interval(secs => secs), next_follow_up = NULL
      WHERE installation = inst AND work_id = wid AND ask_no = n RETURNING * INTO t;
    PERFORM ask_note(inst, wid, n, 'picked_up', actor, t.attempt, w.last_no, NULL);
  ELSIF t.state = 'picked_up' THEN
    UPDATE ask_track SET lease_until = clock_timestamp() + make_interval(secs => secs)
      WHERE installation = inst AND work_id = wid AND ask_no = n RETURNING * INTO t;
  END IF;
  IF NOT t.resume_taken THEN
    resume := jsonb_build_object('question', t.waiting_no, 'clarification', t.clarified_no);
    UPDATE ask_track SET resume_taken = true WHERE installation = inst AND work_id = wid AND ask_no = n;
    PERFORM ask_note(inst, wid, n, 'resumed', actor, t.attempt, w.last_no, NULL);
  END IF;
  RETURN jsonb_build_object('no', n, 'state', t.state, 'first', first, 'attempt', t.attempt,
                            'revision', t.picked_revision, 'supersedes', t.supersedes, 'resume', resume);
END $$;

-- The recipient asks something back and waits. Its note replies to the ask; the ask stays open and is not overdue
-- while it waits.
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
  IF t.state <> 'picked_up' THEN PERFORM fail('invalid'); END IF;
  q := append(inst, wid, actor, 'note', txt, NULL, n, cid, hash);
  UPDATE ask_track SET state = 'waiting', waiting_no = q, clarified_no = NULL, resume_taken = true
    WHERE installation = inst AND work_id = wid AND ask_no = n;
  PERFORM ask_note(inst, wid, n, 'waiting', actor, t.attempt, q, NULL);
  PERFORM cap_after(inst, wid, actor, who, w.cap_from, hash);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', q, 'created', true);
END $$;

-- The question is answered, by a person or by the lead (who may be passing on the owner's words). The recipient is
-- told once, at its next pickup. A second clarification for the same question is refused: the first one stands.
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
  c := append(inst, wid, actor, 'note', txt, NULL, t.waiting_no, cid, hash);
  UPDATE ask_track SET state = 'picked_up', clarified_no = c, resume_taken = false,
      lease_until = clock_timestamp() + make_interval(secs => t.pickup_s), next_follow_up = NULL
    WHERE installation = inst AND work_id = wid AND ask_no = n;
  PERFORM ask_note(inst, wid, n, 'clarified', actor, t.attempt, c, NULL);
  PERFORM cap_after(inst, wid, actor, who, w.cap_from, hash);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', c, 'created', true);
END $$;

-- B17. The instruction changes after it was sent. The new words are a new ask to the same recipient; the old ask is
-- superseded and is not handed out again. An answer to the old ask is still kept, and cannot close the work.
CREATE OR REPLACE FUNCTION work_threads.correct_v1(inst text, wid uuid, actor text, cid uuid, n bigint, txt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; hash text; again jsonb; w work%ROWTYPE; t ask_track%ROWTYPE; fresh bigint;
BEGIN
  who := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('correct', wid, n, txt)::text, 'UTF8')), 'hex');
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  IF actor <> w.lead AND who <> 'person' THEN PERFORM fail('forbidden'); END IF;
  IF txt IS NULL OR btrim(txt) = '' OR char_length(txt) > 16000 THEN PERFORM fail('invalid'); END IF;
  t := track_of(inst, wid, n);
  -- An answered ask is corrected the existing way: a new ask that replies to the answer (post_v1).
  IF answer_of(inst, wid, n) IS NOT NULL THEN PERFORM fail('answered'); END IF;
  IF t.state IN ('superseded', 'cancelled', 'cancel_requested') OR NOT is_member(inst, wid, t.target) THEN
    PERFORM fail('invalid'); END IF;
  fresh := append(inst, wid, actor, 'ask', txt, t.target, n, cid, hash);
  UPDATE ask_track SET state = 'superseded', superseded_by = fresh
    WHERE installation = inst AND work_id = wid AND ask_no = n;
  INSERT INTO ask_track (installation, work_id, ask_no, target, brief_id, pickup_s, due_at, supersedes)
    VALUES (inst, wid, fresh, t.target, t.brief_id, t.pickup_s,
            clock_timestamp() + make_interval(secs => t.pickup_s), n);
  PERFORM ask_note(inst, wid, n, 'superseded', actor, t.attempt, fresh, NULL);
  PERFORM ask_note(inst, wid, fresh, 'sent', actor, 1, fresh, NULL);
  PERFORM cap_after(inst, wid, actor, who, w.cap_from, hash);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', fresh, 'supersedes', n, 'created', true);
END $$;

-- One ask is called off, apart from stopping the whole work. Nobody had picked it up: it is cancelled. Somebody had:
-- it is "cancel requested" until that recipient says it stopped. The record never claims a stop it was not told of.
CREATE OR REPLACE FUNCTION work_threads.cancel_v1(inst text, wid uuid, actor text, cid uuid, n bigint, reason text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; hash text; again jsonb; w work%ROWTYPE; t ask_track%ROWTYPE; c bigint; becomes text;
BEGIN
  who := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('cancel', wid, n, reason)::text, 'UTF8')), 'hex');
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state = 'concluded' THEN PERFORM fail('closed'); END IF;
  IF actor <> w.lead AND who <> 'person' THEN PERFORM fail('forbidden'); END IF;
  t := track_of(inst, wid, n);
  IF answer_of(inst, wid, n) IS NOT NULL THEN PERFORM fail('answered'); END IF;
  IF t.state IN ('superseded', 'cancelled', 'cancel_requested') THEN PERFORM fail('invalid'); END IF;
  becomes := CASE WHEN t.state = 'sent' THEN 'cancelled' ELSE 'cancel_requested' END;
  c := append(inst, wid, actor, 'system', actor || ' cancelled ask ' || n || ' to ' || t.target
              || CASE WHEN becomes = 'cancel_requested' THEN ' (requested; ' || t.target || ' had picked it up)' ELSE '' END
              || coalesce(': ' || left(nullif(btrim(reason), ''), 500), ''), NULL, n, cid, hash);
  UPDATE ask_track SET state = becomes, cancel_no = c WHERE installation = inst AND work_id = wid AND ask_no = n;
  PERFORM ask_note(inst, wid, n, becomes, actor, t.attempt, c, reason);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', c, 'state', becomes, 'created', true);
END $$;

-- The recipient confirms it stopped. Said twice, it stays cancelled.
CREATE OR REPLACE FUNCTION work_threads.cancelled_v1(inst text, wid uuid, actor text, n bigint)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; t ask_track%ROWTYPE;
BEGIN
  PERFORM may_act(inst, actor);
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  t := track_of(inst, wid, n);
  IF t.target <> actor THEN PERFORM fail('not_found'); END IF;
  IF t.state = 'cancelled' THEN RETURN jsonb_build_object('no', n, 'state', 'cancelled', 'created', false); END IF;
  IF t.state <> 'cancel_requested' THEN PERFORM fail('invalid'); END IF;
  UPDATE ask_track SET state = 'cancelled' WHERE installation = inst AND work_id = wid AND ask_no = n;
  PERFORM ask_note(inst, wid, n, 'cancelled', actor, t.attempt, w.last_no, NULL);
  RETURN jsonb_build_object('no', n, 'state', 'cancelled', 'created', true);
END $$;

-- What an ask is doing now, in one word, from the row and the thread. Read-only.
CREATE OR REPLACE FUNCTION work_threads.ask_state(inst text, t work_threads.ask_track) RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT CASE
    WHEN answer_of(inst, t.work_id, t.ask_no) IS NOT NULL THEN
      CASE WHEN t.state = 'superseded' THEN 'answered_stale'
           WHEN t.state IN ('cancel_requested', 'cancelled') THEN 'answered_late' ELSE 'answered' END
    WHEN t.state IN ('superseded', 'cancelled', 'cancel_requested') THEN t.state
    WHEN NOT is_member(inst, t.work_id, t.target) THEN 'revoked'
    WHEN t.state = 'waiting' THEN 'waiting'
    WHEN t.state = 'sent' AND t.due_at <= clock_timestamp() THEN 'not_picked_up'
    WHEN t.state = 'picked_up' AND t.lease_until <= clock_timestamp() THEN 'gone_quiet'
    ELSE t.state END $$;

-- Every ask on a work and where it stands, for any member: the lead's "where is it at now", and the owner's.
CREATE OR REPLACE FUNCTION work_threads.asks_v1(inst text, wid uuid, actor text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  IF NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object(
      'no', m.no, 'target', m.target, 'by', m.author, 'brief', t.brief_id,
      'state', CASE WHEN t.ask_no IS NULL THEN
                 CASE WHEN answer_of(inst, wid, m.no) IS NOT NULL THEN 'answered'
                      WHEN NOT is_member(inst, wid, m.target) THEN 'revoked' ELSE 'sent' END
               ELSE ask_state(inst, t) END,
      'attempt', coalesce(t.attempt, 1), 'sent_at', coalesce(t.sent_at, m.at), 'due_at', t.due_at,
      'picked_at', t.picked_at, 'revision', t.picked_revision, 'lease_until', t.lease_until,
      'follow_ups', coalesce(t.follow_ups, 0), 'needs_owner', coalesce(t.needs_owner, false),
      'supersedes', t.supersedes, 'superseded_by', t.superseded_by, 'waiting_on', t.waiting_no,
      'clarified_by', t.clarified_no, 'answer', answer_of(inst, wid, m.no),
      'events', (SELECT coalesce(jsonb_agg(jsonb_build_object('event', e.event, 'by', e.by, 'at', e.at,
                   'attempt', e.attempt, 'revision', e.revision) ORDER BY e.seq), '[]'::jsonb)
                 FROM ask_event e WHERE (e.installation, e.work_id, e.ask_no) = (inst, wid, m.no))
    ) ORDER BY m.no), '[]'::jsonb)
    FROM message m LEFT JOIN ask_track t ON (t.installation, t.work_id, t.ask_no) = (m.installation, m.work_id, m.no)
    WHERE m.installation = inst AND m.work_id = wid AND m.kind = 'ask');
END $$;

-- The asks that need the lead's attention across its open work: never picked up, gone quiet after pickup, or out of
-- follow-ups. Only the work's lead and its people see them. An ask waiting on a question is not overdue.
CREATE OR REPLACE FUNCTION work_threads.overdue_v1(inst text, actor text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text;
BEGIN
  who := may_act(inst, actor);
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('work', w.id, 'ref', w.short_ref, 'no', t.ask_no,
      'target', t.target, 'state', ask_state(inst, t), 'attempt', t.attempt, 'since',
      CASE WHEN t.state = 'sent' THEN t.due_at ELSE t.lease_until END, 'follow_ups', t.follow_ups,
      'needs_owner', t.needs_owner,
      'due', NOT t.needs_owner AND coalesce(t.next_follow_up, '-infinity') <= clock_timestamp()
    ) ORDER BY t.sent_at, t.ask_no), '[]'::jsonb)
    FROM ask_track t JOIN work w ON w.installation = t.installation AND w.id = t.work_id
    WHERE t.installation = inst AND w.state = 'open' AND is_member(inst, w.id, actor)
      AND (w.lead = actor OR who = 'person') AND t.ask_no > coalesce(w.reopened_no, 0)
      AND ask_state(inst, t) IN ('not_picked_up', 'gone_quiet'));
END $$;

-- The lead follows up an overdue ask without being asked to: a dated line on the thread, at most three per ask, each
-- later than the last. A recipient that picked up and went quiet is offered the ask again, as the next attempt. After
-- the third the ask is marked for the owner and nothing more is sent. It is never given to someone else from here.
CREATE OR REPLACE FUNCTION work_threads.follow_up_v1(inst text, wid uuid, actor text, cid uuid, n bigint)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; hash text; again jsonb; w work%ROWTYPE; t ask_track%ROWTYPE; now_is text; c bigint; wait integer;
        becomes_owner boolean; att integer;
BEGIN
  who := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('follow_up', wid, n)::text, 'UTF8')), 'hex');
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  IF actor <> w.lead AND who <> 'person' THEN PERFORM fail('forbidden'); END IF;
  t := track_of(inst, wid, n);
  now_is := ask_state(inst, t);
  IF now_is NOT IN ('not_picked_up', 'gone_quiet') THEN
    RETURN jsonb_build_object('work', wid, 'no', NULL, 'created', false, 'reason', 'not_overdue', 'state', now_is);
  END IF;
  IF t.needs_owner THEN
    RETURN jsonb_build_object('work', wid, 'no', NULL, 'created', false, 'reason', 'needs_owner', 'state', now_is);
  END IF;
  IF t.next_follow_up IS NOT NULL AND t.next_follow_up > clock_timestamp() THEN
    RETURN jsonb_build_object('work', wid, 'no', NULL, 'created', false, 'reason', 'not_due', 'state', now_is);
  END IF;
  becomes_owner := t.follow_ups >= 2;
  att := t.attempt + CASE WHEN now_is = 'gone_quiet' THEN 1 ELSE 0 END;
  wait := t.pickup_s * (2 ^ (t.follow_ups + 1))::integer;
  c := append(inst, wid, actor, 'system',
              CASE WHEN now_is = 'gone_quiet'
                   THEN t.target || ' picked up ask ' || n || ' and has not been heard from since; offered again (attempt ' || att || ')'
                   ELSE t.target || ' has not picked up ask ' || n END
              || '; follow-up ' || (t.follow_ups + 1) || ' of 3'
              || CASE WHEN becomes_owner THEN '. Nothing more is sent: this needs the owner' ELSE '' END,
              NULL, n, cid, hash);
  UPDATE ask_track SET follow_ups = follow_ups + 1, needs_owner = becomes_owner, attempt = att,
      next_follow_up = clock_timestamp() + make_interval(secs => wait),
      state = 'sent', picked_at = CASE WHEN now_is = 'gone_quiet' THEN NULL ELSE picked_at END,
      lease_until = CASE WHEN now_is = 'gone_quiet' THEN NULL ELSE lease_until END,
      due_at = CASE WHEN now_is = 'gone_quiet' THEN clock_timestamp() + make_interval(secs => t.pickup_s) ELSE due_at END
    WHERE installation = inst AND work_id = wid AND ask_no = n;
  PERFORM ask_note(inst, wid, n, CASE WHEN now_is = 'gone_quiet' THEN 'reoffered' ELSE 'followed_up' END, actor, att, c, NULL);
  PERFORM cap_after(inst, wid, actor, who, w.cap_from, hash);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', c, 'created', true, 'state', now_is,
                            'attempt', att, 'needs_owner', becomes_owner);
END $$;

-- What is waiting to be handed out, as pending_v1 gives it, with three differences: a superseded or cancelled ask is
-- left out, a recipient that lost access gets nothing, and each row says which attempt it is, what it replaces, and
-- whether the recipient is being asked to stop or has a clarification to collect.
CREATE OR REPLACE FUNCTION work_threads.pending_v2(inst text, actor text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('work', w.id, 'ref', w.short_ref, 'no', m.no,
            'target', m.target, 'body', m.body, 'source_key', w.source_key, 'attempt', coalesce(t.attempt, 1),
            'state', coalesce(t.state, 'sent'), 'supersedes', t.supersedes, 'brief', t.brief_id,
            'cancel', coalesce(t.state = 'cancel_requested', false),
            'resume', CASE WHEN t.ask_no IS NOT NULL AND NOT t.resume_taken
                           THEN jsonb_build_object('question', t.waiting_no, 'clarification', t.clarified_no) END
          ) ORDER BY m.at, m.no), '[]'::jsonb)
    FROM message m JOIN work w ON w.installation = m.installation AND w.id = m.work_id
    LEFT JOIN ask_track t ON (t.installation, t.work_id, t.ask_no) = (m.installation, m.work_id, m.no)
    WHERE m.installation = inst AND (m.limited_to IS NULL OR actor = ANY(m.limited_to)) AND m.kind = 'ask'
      AND w.state = 'open' AND is_member(inst, w.id, actor) AND is_member(inst, w.id, m.target)
      AND m.no > coalesce(w.reopened_no, 0)
      AND coalesce(t.state, 'sent') NOT IN ('superseded', 'cancelled')
      AND NOT EXISTS (SELECT 1 FROM message a WHERE a.installation = m.installation AND a.work_id = m.work_id
                      AND a.kind = 'answer' AND a.reply_no = m.no));
END $$;

-- Replaced, with the two cases it had kept as they were and one added: a corrected instruction (correct_v1) that has no
-- answer yet. So an answer to the old words can be on the thread and the work still cannot be concluded from it.
CREATE OR REPLACE FUNCTION work_threads.correction_pending(inst text, wid uuid, reopened bigint)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT EXISTS (
    SELECT 1 FROM message q JOIN message held
      ON (held.installation, held.work_id, held.reply_no) = (q.installation, q.work_id, q.no)
    WHERE q.installation = inst AND q.work_id = wid AND q.kind = 'ask'
      AND q.no > coalesce(reopened, 0) AND held.kind = 'note' AND held.author = q.target
      AND held.command_id = left(encode(sha256(convert_to(
          'cap-hold:' || wid::text || ':' || q.no::text || ':' || held.no::text, 'UTF8')), 'hex'), 32)::uuid
      AND EXISTS (SELECT 1 FROM message pause WHERE pause.installation = inst AND pause.work_id = wid
                  AND pause.no = held.no + 1 AND pause.kind = 'system' AND pause.author = q.target)
      AND NOT EXISTS (SELECT 1 FROM message r WHERE r.installation = inst AND r.work_id = wid
                      AND r.kind = 'answer' AND r.reply_no = q.no)
  ) OR EXISTS (
    SELECT 1 FROM message q JOIN message old_answer
      ON (old_answer.installation, old_answer.work_id, old_answer.no) = (q.installation, q.work_id, q.reply_no)
    WHERE q.installation = inst AND q.work_id = wid AND q.kind = 'ask'
      AND q.no > coalesce(reopened, 0) AND old_answer.kind = 'answer'
      AND q.target = old_answer.author
      AND NOT EXISTS (SELECT 1 FROM message r WHERE r.installation = inst AND r.work_id = wid
                      AND r.kind = 'answer' AND r.reply_no = q.no)
  ) OR EXISTS (
    SELECT 1 FROM ask_track t
    WHERE t.installation = inst AND t.work_id = wid AND t.supersedes IS NOT NULL
      AND t.ask_no > coalesce(reopened, 0) AND t.state NOT IN ('superseded', 'cancelled', 'cancel_requested')
      AND is_member(inst, wid, t.target)
      AND NOT EXISTS (SELECT 1 FROM message r WHERE r.installation = inst AND r.work_id = wid
                      AND r.kind = 'answer' AND r.reply_no = t.ask_no))
$$;

REVOKE ALL ON FUNCTION work_threads.track_of(text,uuid,bigint),
  work_threads.ask_note(text,uuid,bigint,text,text,integer,bigint,text), work_threads.answer_of(text,uuid,bigint),
  work_threads.cap_after(text,uuid,text,text,bigint,text), work_threads.part_id(uuid,text),
  work_threads.ask_state(text,work_threads.ask_track), work_threads.correction_pending(text,uuid,bigint),
  work_threads.brief_v1(text,uuid,text,uuid,text,text[],integer), work_threads.pickup_v1(text,uuid,text,bigint,integer),
  work_threads.await_v1(text,uuid,text,uuid,bigint,text), work_threads.clarify_v1(text,uuid,text,uuid,bigint,text),
  work_threads.correct_v1(text,uuid,text,uuid,bigint,text), work_threads.cancel_v1(text,uuid,text,uuid,bigint,text),
  work_threads.cancelled_v1(text,uuid,text,bigint), work_threads.asks_v1(text,uuid,text),
  work_threads.overdue_v1(text,text), work_threads.follow_up_v1(text,uuid,text,uuid,bigint),
  work_threads.pending_v2(text,text), work_threads.track_v1(text,text,integer) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.brief_v1(text,uuid,text,uuid,text,text[],integer), '
                   'work_threads.pickup_v1(text,uuid,text,bigint,integer), '
                   'work_threads.await_v1(text,uuid,text,uuid,bigint,text), '
                   'work_threads.clarify_v1(text,uuid,text,uuid,bigint,text), '
                   'work_threads.correct_v1(text,uuid,text,uuid,bigint,text), '
                   'work_threads.cancel_v1(text,uuid,text,uuid,bigint,text), '
                   'work_threads.cancelled_v1(text,uuid,text,bigint), work_threads.asks_v1(text,uuid,text), '
                   'work_threads.overdue_v1(text,text), work_threads.follow_up_v1(text,uuid,text,uuid,bigint), '
                   'work_threads.pending_v2(text,text), work_threads.track_v1(text,text,integer) TO %I', who);
  END LOOP;
END $$;
