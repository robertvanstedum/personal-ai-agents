-- Work threads, step 12 (specs/mm13-path2.md section 4): an ask Master Craftsman wrote himself is marked as his.
-- The mark is a column the database sets, so nothing in the words of an ask can add it, fake it or take it away.
-- Additions, and one function replaced whole: read_v1 (step 9) also returns the mark. Safe to run again.

-- Null: a message as before (an ask of the lead then passes on the owner's words). The check is set by name, so a later
-- step can widen it.
ALTER TABLE work_threads.message ADD COLUMN IF NOT EXISTS origin text
  CONSTRAINT message_origin CHECK (origin IS NULL OR (kind = 'ask' AND origin IN ('lead_own_words')));

-- The lead asks in his own words: the same ask to one or several members, all or none, through brief_v1, so its limits
-- (1 to 8 recipients, 16000 characters, twenty messages an hour) apply unchanged. Refused: anyone but the work's lead,
-- a lead that is a person, a work no person opened, the career domain, and work that is not open. It never opens a work.
CREATE OR REPLACE FUNCTION work_threads.lead_ask_v1(inst text, wid uuid, actor text, cid uuid, txt text, targets text[],
                                                    pickup_within_s integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; w work%ROWTYPE; made jsonb; nos bigint[];
BEGIN
  who := may_act(inst, actor);
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  IF actor <> w.lead OR who <> 'agent' THEN PERFORM fail('forbidden'); END IF;
  IF w.domain = 'career' THEN PERFORM fail('not_enabled'); END IF;
  IF NOT EXISTS (SELECT 1 FROM message m JOIN acts_for a ON a.installation = m.installation AND a.participant = m.author
                 WHERE m.installation = inst AND m.work_id = wid AND m.no = 1 AND m.kind = 'request' AND a.kind = 'person')
    THEN PERFORM fail('forbidden'); END IF;
  made := brief_v1(inst, wid, actor, cid, txt, targets, pickup_within_s);
  SELECT array_agg((x->>'no')::bigint) INTO nos FROM jsonb_array_elements(made->'asks') x;
  IF (made->>'created')::boolean THEN
    UPDATE message SET origin = 'lead_own_words' WHERE installation = inst AND work_id = wid AND no = ANY(nos);
  ELSIF EXISTS (SELECT 1 FROM message WHERE installation = inst AND work_id = wid AND no = ANY(nos)
                AND origin IS DISTINCT FROM 'lead_own_words') THEN
    PERFORM fail('key_conflict');          -- the command already carried someone else's words: never relabelled
  END IF;
  RETURN made;
END $$;

CREATE OR REPLACE FUNCTION work_threads.read_v1(inst text, wid uuid, actor text, after_no bigint, lim integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; rows jsonb; upto bigint;
BEGIN
  PERFORM may_act(inst, actor);
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object('no', s.no, 'author', s.author, 'kind', s.kind, 'body', CASE WHEN (s.limited_to IS NULL OR actor=ANY(s.limited_to)) THEN s.body ELSE '[restricted]' END,
           'target', CASE WHEN (s.limited_to IS NULL OR actor=ANY(s.limited_to)) THEN s.target END, 'reply_no', CASE WHEN (s.limited_to IS NULL OR actor=ANY(s.limited_to)) THEN s.reply_no END, 'at', s.at, 'origin', s.origin) ORDER BY s.no), '[]'::jsonb), max(s.no)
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

REVOKE ALL ON FUNCTION work_threads.lead_ask_v1(text,uuid,text,uuid,text,text[],integer) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.lead_ask_v1(text,uuid,text,uuid,text,text[],integer) TO %I', who);
  END LOOP;
END $$;
