-- Work threads step 4 (Spec 60 section 8): conclusions and the list of work. The lead proposes a conclusion, only the
-- work's owner settles it, and finished work can be found again. Additions only, and safe to run again.

ALTER TABLE work_threads.work ADD COLUMN IF NOT EXISTS conclusion_no bigint;     -- the proposal waiting for the owner
ALTER TABLE work_threads.work ADD COLUMN IF NOT EXISTS reopened_no bigint;       -- asks before this one are not sent again

CREATE OR REPLACE FUNCTION work_threads.pending_v1(inst text, actor text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('work', w.id, 'ref', w.short_ref, 'no', m.no,
            'target', m.target, 'body', m.body, 'source_key', w.source_key) ORDER BY m.at, m.no), '[]'::jsonb)
    FROM message m JOIN work w ON w.installation = m.installation AND w.id = m.work_id
    WHERE m.installation = inst AND m.kind = 'ask' AND w.state = 'open' AND is_member(inst, w.id, actor)
      AND is_member(inst, w.id, m.target) AND m.no > coalesce(w.reopened_no, 0)
      AND NOT EXISTS (SELECT 1 FROM message a WHERE a.installation = m.installation AND a.work_id = m.work_id
                      AND a.kind = 'answer' AND a.reply_no = m.no));
END $$;

-- A concluded work, like a stopped one, takes back every yes that nothing has started on.
DROP TRIGGER IF EXISTS withdraw_on_stop ON work_threads.work;
CREATE TRIGGER withdraw_on_stop AFTER UPDATE OF state ON work_threads.work FOR EACH ROW
  WHEN (NEW.state IN ('stopped', 'concluded')) EXECUTE FUNCTION work_threads.withdraw_on_stop();

CREATE OR REPLACE FUNCTION work_threads.owns(inst text, wid uuid, actor text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM member m WHERE m.installation = inst AND m.work_id = wid AND m.participant = actor
                 AND m.role = 'owner' AND m.until_no IS NULL) $$;

-- The lead says what the work came to. It is a proposal: nothing changes until the owner says so.
-- An explicit follow-up ask to the same reviewer blocks conclusion. Unlinked asks
-- retain the existing owner policy. Called by the two locked paths below.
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
                      AND r.kind = 'answer' AND r.reply_no = q.no))
$$;
REVOKE ALL ON FUNCTION work_threads.correction_pending(text,uuid,bigint) FROM PUBLIC;

CREATE OR REPLACE FUNCTION work_threads.conclude_propose_v1(inst text, wid uuid, actor text, cid uuid, txt text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; n bigint;
BEGIN
  PERFORM may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('conclude_propose', wid, txt)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF actor <> w.lead THEN PERFORM fail('forbidden'); END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  IF txt IS NULL OR btrim(txt) = '' OR char_length(txt) > 2000 THEN PERFORM fail('invalid'); END IF;
  IF correction_pending(inst, wid, w.reopened_no) THEN PERFORM fail('invalid'); END IF;
  -- Nothing to conclude from until somebody has answered.
  IF NOT EXISTS (SELECT 1 FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.kind = 'answer') THEN
    PERFORM fail('invalid'); END IF;
  n := append(inst, wid, actor, 'proposal', 'Proposed conclusion: ' || btrim(txt), NULL, NULL, cid, hash);
  UPDATE work SET conclusion_no = n WHERE installation = inst AND id = wid;
  IF may_act(inst, actor) <> 'person' AND (SELECT count(*) FROM message m WHERE m.installation = inst AND m.work_id = wid
        AND m.author = actor AND m.kind IN ('note', 'ask', 'answer', 'proposal') AND m.no > w.cap_from
        AND m.at > now() - interval '1 hour') >= 20 THEN
    PERFORM append(inst, wid, actor, 'system', actor || ' reached 20 messages in an hour; paused until the owner resumes',
                   NULL, NULL, gen_random_uuid(), hash);
    UPDATE work SET state = 'stopped' WHERE installation = inst AND id = wid;
  END IF;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- The owner settles it: confirms the lead's proposal (pno), turns it down (pno, yes false), or concludes in their own
-- words (no pno), which overrides any proposal.
CREATE OR REPLACE FUNCTION work_threads.conclude_v1(inst text, wid uuid, actor text, cid uuid, pno bigint, yes boolean,
                                                    words text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; said text; n bigint; own text := nullif(btrim(coalesce(words, '')), '');
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  hash := encode(sha256(convert_to(jsonb_build_array('conclude', wid, pno, yes, words)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  IF NOT owns(inst, wid, actor) THEN PERFORM fail('forbidden'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state = 'concluded' THEN PERFORM fail('closed'); END IF;
  IF char_length(coalesce(own, '')) > 2000 THEN PERFORM fail('invalid'); END IF;
  -- What is settled must be what the owner was shown.
  IF pno IS NOT NULL AND pno IS DISTINCT FROM w.conclusion_no THEN PERFORM fail('key_conflict'); END IF;
  IF pno IS NULL AND (own IS NULL OR NOT yes) THEN PERFORM fail('invalid'); END IF;
  IF NOT yes THEN
    n := append(inst, wid, actor, 'decision', 'Not concluded' || coalesce(': ' || own, ''), NULL, pno, cid, hash);
    UPDATE work SET conclusion_no = NULL WHERE installation = inst AND id = wid;
    RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
  END IF;
  IF correction_pending(inst, wid, w.reopened_no) THEN PERFORM fail('invalid'); END IF;
  SELECT regexp_replace(m.body, '^Proposed conclusion: ', '') INTO said FROM message m
    WHERE m.installation = inst AND m.work_id = wid AND m.no = pno;
  n := append(inst, wid, actor, 'decision', 'Concluded: ' || coalesce(own, said), NULL, pno, cid, hash);
  UPDATE message SET evidence_nos = (SELECT array_agg(a.no ORDER BY a.no) FROM message a
      WHERE a.installation = inst AND a.work_id = wid AND a.kind = 'answer')
    WHERE installation = inst AND work_id = wid AND no = n;
  UPDATE work SET state = 'concluded', decision_no = n, conclusion_no = NULL WHERE installation = inst AND id = wid;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- Only the owner reopens finished work, and says why.
CREATE OR REPLACE FUNCTION work_threads.reopen_v1(inst text, wid uuid, actor text, cid uuid, reason text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; n bigint;
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  hash := encode(sha256(convert_to(jsonb_build_array('reopen', wid, reason)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  IF NOT owns(inst, wid, actor) THEN PERFORM fail('forbidden'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF nullif(btrim(coalesce(reason, '')), '') IS NULL THEN PERFORM fail('invalid'); END IF;
  IF w.state <> 'concluded' THEN RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', NULL, 'created', false); END IF;
  n := append(inst, wid, actor, 'system', actor || ' reopened the work: ' || left(btrim(reason), 500), NULL, NULL, cid, hash);
  UPDATE work SET state = 'open', decision_no = NULL, cap_from = n, reopened_no = n WHERE installation = inst AND id = wid;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- What one work came to, or is waiting to hear.
CREATE OR REPLACE FUNCTION work_threads.outcome_v1(inst text, wid uuid, actor text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE;
BEGIN
  PERFORM may_act(inst, actor);
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  RETURN jsonb_build_object('state', w.state, 'reopened_no', coalesce(w.reopened_no, 0),
    'proposed', (SELECT jsonb_build_object('no', m.no, 'body', m.body, 'by', m.author) FROM message m
                 WHERE m.installation = inst AND m.work_id = wid AND m.no = w.conclusion_no),
    'decision', (SELECT jsonb_build_object('no', m.no, 'body', m.body, 'at', m.at, 'rests_on', m.evidence_nos) FROM message m
                 WHERE m.installation = inst AND m.work_id = wid AND m.no = w.decision_no AND w.state = 'concluded'));
END $$;

-- The work this participant is on, the most recently touched first.
CREATE OR REPLACE FUNCTION work_threads.list_v1(inst text, actor text, lim integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (SELECT coalesce(jsonb_agg(x.item ORDER BY x.waits DESC, x.touched DESC), '[]'::jsonb) FROM (
    SELECT last.at AS touched, w.state = 'open' AND (w.conclusion_no IS NOT NULL OR EXISTS (SELECT 1 FROM guarded_effect g
            WHERE g.installation = inst AND g.work_id = w.id AND g.state = 'proposed')) AS waits, jsonb_build_object('work', w.id, 'ref', w.short_ref, 'title', w.title, 'state', w.state,
        'lead', w.lead, 'source_kind', w.source_kind, 'source_key', w.source_key, 'at', last.at,
        'decision', (SELECT d.body FROM message d WHERE d.installation = inst AND d.work_id = w.id
                     AND d.no = w.decision_no AND w.state = 'concluded'),
        'needs_owner', w.state = 'open' AND (w.conclusion_no IS NOT NULL OR EXISTS (SELECT 1 FROM guarded_effect g
            WHERE g.installation = inst AND g.work_id = w.id AND g.state = 'proposed'))) AS item
    FROM work w
    JOIN message last ON last.installation = w.installation AND last.work_id = w.id AND last.no = w.last_no
    WHERE w.installation = inst AND is_member(inst, w.id, actor)
    ORDER BY waits DESC, last.at DESC LIMIT greatest(1, least(coalesce(lim, 100), 200))) x);
END $$;

-- A merge whose commit was looked up later. The lock makes the check and the proposal one step, so a conclusion and a
-- reopening can't fall between them: nothing asked before a reopening is proposed after it.
CREATE OR REPLACE FUNCTION work_threads.propose_looked_up_v1(inst text, wid uuid, actor text, cid uuid, tgt text,
                                                             asked bigint)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; p text[];
BEGIN
  PERFORM may_act(inst, actor);
  -- The same locks in the same order as propose_v1 (the change first, then the work), so two proposals can't deadlock.
  p := regexp_match(tgt, '^([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})#([1-9][0-9]{0,6})@([0-9a-f]{40})>([A-Za-z0-9_][A-Za-z0-9._/-]{0,99})$');
  IF p IS NOT NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended(inst || ':effect:' || lower(p[1]) || '>' || p[4] || '@' || p[3], 0));
  END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  IF coalesce(w.reopened_no, 0) > asked THEN RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'over', true); END IF;
  RETURN propose_v1(inst, wid, actor, cid, tgt);
END $$;

REVOKE ALL ON FUNCTION work_threads.propose_looked_up_v1(text,uuid,text,uuid,text,bigint),
  work_threads.owns(text,uuid,text), work_threads.conclude_propose_v1(text,uuid,text,uuid,text),
  work_threads.conclude_v1(text,uuid,text,uuid,bigint,boolean,text), work_threads.reopen_v1(text,uuid,text,uuid,text),
  work_threads.outcome_v1(text,uuid,text), work_threads.list_v1(text,text,integer) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.propose_looked_up_v1(text,uuid,text,uuid,text,bigint), '
                   'work_threads.conclude_propose_v1(text,uuid,text,uuid,text), '
                   'work_threads.conclude_v1(text,uuid,text,uuid,bigint,boolean,text), '
                   'work_threads.reopen_v1(text,uuid,text,uuid,text), work_threads.outcome_v1(text,uuid,text), '
                   'work_threads.list_v1(text,text,integer) TO %I', who);
  END LOOP;
END $$;
