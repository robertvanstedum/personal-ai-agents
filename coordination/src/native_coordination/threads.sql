-- Work threads (Spec 60, annex 60A), step 1: open, post, join, leave, set lead, read.
-- The thread is the record. Logins call these functions and hold no table access.
-- Every function puts pg_temp last, so a caller's temporary table can never stand in for one of these.
CREATE SCHEMA work_threads;
REVOKE ALL ON SCHEMA work_threads FROM PUBLIC;

-- Sixth table: which database login may act for which participant has to be held where that login cannot write it.
CREATE TABLE work_threads.acts_for (
  installation text NOT NULL, login name NOT NULL, participant text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('person','agent','program')),
  PRIMARY KEY (installation, login, participant));

CREATE TABLE work_threads.work (
  installation text NOT NULL, id uuid NOT NULL, short_ref text NOT NULL, domain text NOT NULL,
  title text NOT NULL, subject text, parent_id uuid, source_kind text NOT NULL, source_key text NOT NULL,
  lead text NOT NULL, state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','concluded','stopped')),
  decision_no bigint, budget_json jsonb, last_no bigint NOT NULL DEFAULT 0,
  opened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (installation, id), UNIQUE (installation, short_ref),
  UNIQUE (installation, source_kind, source_key));

CREATE TABLE work_threads.message (
  installation text NOT NULL, work_id uuid NOT NULL, no bigint NOT NULL,
  author text NOT NULL, via text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('request','note','ask','answer','decision','proposal','approval','result','system')),
  body text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 16000), digest text NOT NULL,
  target text, reply_no bigint, limited_to text[], evidence_nos bigint[],
  command_id uuid NOT NULL, input_hash text NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (installation, work_id, no), UNIQUE (installation, author, command_id),
  FOREIGN KEY (installation, work_id) REFERENCES work_threads.work (installation, id),
  FOREIGN KEY (installation, work_id, reply_no) REFERENCES work_threads.message (installation, work_id, no));
CREATE UNIQUE INDEX one_answer_per_ask ON work_threads.message (installation, work_id, reply_no) WHERE kind = 'answer';

CREATE TABLE work_threads.member (
  installation text NOT NULL, work_id uuid NOT NULL, participant text NOT NULL, from_no bigint NOT NULL,
  role text NOT NULL CHECK (role IN ('owner','lead','contributor')), until_no bigint,
  PRIMARY KEY (installation, work_id, participant, from_no),
  FOREIGN KEY (installation, work_id) REFERENCES work_threads.work (installation, id));
CREATE UNIQUE INDEX one_active_membership ON work_threads.member (installation, work_id, participant) WHERE until_no IS NULL;

-- Step 2 writes the cursor, step 3 the guarded effect. Neither has an operation yet.
CREATE TABLE work_threads.cursor (
  installation text NOT NULL, work_id uuid NOT NULL, participant text NOT NULL, from_no bigint NOT NULL,
  through_no bigint NOT NULL, acknowledged_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (installation, work_id, participant, from_no, through_no));
CREATE TABLE work_threads.guarded_effect (
  installation text NOT NULL, work_id uuid NOT NULL, proposal_no bigint NOT NULL, target text NOT NULL,
  content_digest text NOT NULL, state text NOT NULL CHECK (state IN ('proposed','approved','done','held')),
  approver text, approval_no bigint, result_no bigint,
  PRIMARY KEY (installation, work_id, proposal_no));

CREATE FUNCTION work_threads.fail(code text) RETURNS void LANGUAGE plpgsql
SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'work_threads:' || code; END $$;

-- The kind of the participant this login may act for, or a refusal.
CREATE FUNCTION work_threads.may_act(inst text, actor text) RETURNS text LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE k text;
BEGIN
  SELECT a.kind INTO k FROM acts_for a WHERE a.installation = inst AND a.login = session_user AND a.participant = actor;
  IF k IS NULL THEN PERFORM fail('forbidden'); END IF;
  RETURN k;
END $$;

CREATE FUNCTION work_threads.is_member(inst text, wid uuid, who text) RETURNS boolean LANGUAGE sql STABLE
SET search_path = pg_catalog, work_threads, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM member m WHERE m.installation = inst AND m.work_id = wid
                 AND m.participant = who AND m.until_no IS NULL) $$;

-- The original result of a command already committed, or null. Changed input under the same command is refused.
CREATE FUNCTION work_threads.replay(inst text, actor text, cid uuid, hash text) RETURNS jsonb LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE r record;
BEGIN
  SELECT m.work_id, m.no, m.input_hash, w.short_ref INTO r FROM message m
    JOIN work w ON w.installation = m.installation AND w.id = m.work_id
    WHERE m.installation = inst AND m.author = actor AND m.command_id = cid;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF r.input_hash <> hash THEN PERFORM fail('key_conflict'); END IF;
  IF NOT is_member(inst, r.work_id, actor) THEN PERFORM fail('not_found'); END IF;
  RETURN jsonb_build_object('work', r.work_id, 'ref', r.short_ref, 'no', r.no, 'created', false);
END $$;

-- The caller holds the work row lock.
CREATE FUNCTION work_threads.append(inst text, wid uuid, actor text, k text, txt text, tgt text, reply bigint,
                                    cid uuid, hash text) RETURNS bigint LANGUAGE plpgsql
SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE n bigint;
BEGIN
  UPDATE work SET last_no = last_no + 1 WHERE installation = inst AND id = wid RETURNING last_no INTO n;
  INSERT INTO message (installation, work_id, no, author, via, kind, body, digest, target, reply_no, command_id, input_hash)
    VALUES (inst, wid, n, actor, session_user, k, txt,
            encode(sha256(convert_to(txt, 'UTF8')), 'hex'), tgt, reply, cid, hash);
  PERFORM pg_notify('work_threads', inst || ':' || wid);
  RETURN n;
END $$;

CREATE FUNCTION work_threads.open_v1(inst text, actor text, cid uuid, skind text, skey text, ttl text, dom text,
                                     leader text, txt text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE wid uuid; ref text; hash text; again jsonb; old record;
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  PERFORM may_act(inst, leader);
  IF dom = 'career' THEN PERFORM fail('not_enabled'); END IF;
  IF txt IS NULL OR btrim(txt) = '' OR char_length(txt) > 16000 OR coalesce(btrim(ttl), '') = ''
     OR coalesce(skind, '') = '' OR coalesce(skey, '') = '' THEN PERFORM fail('invalid'); END IF;
  hash := encode(sha256(convert_to(jsonb_build_array('open', skind, skey, dom, leader, txt)::text, 'UTF8')), 'hex');
  PERFORM pg_advisory_xact_lock(hashtextextended(inst || ':' || skind || ':' || skey, 0));
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT w.id, w.short_ref, m.body INTO old FROM work w
    JOIN message m ON m.installation = w.installation AND m.work_id = w.id AND m.no = 1
    WHERE w.installation = inst AND w.source_kind = skind AND w.source_key = skey;
  IF FOUND THEN
    IF old.body <> txt THEN PERFORM fail('key_conflict'); END IF;
    IF NOT is_member(inst, old.id, actor) THEN PERFORM fail('not_found'); END IF;
    RETURN jsonb_build_object('work', old.id, 'ref', old.short_ref, 'no', 1, 'created', false);
  END IF;
  wid := gen_random_uuid();
  ref := 'T-' || left(replace(wid::text, '-', ''), 8);
  INSERT INTO work (installation, id, short_ref, domain, title, source_kind, source_key, lead)
    VALUES (inst, wid, ref, dom, left(ttl, 200), skind, skey, leader);
  INSERT INTO member (installation, work_id, participant, from_no, role) VALUES (inst, wid, actor, 1, 'owner');
  IF leader <> actor THEN
    INSERT INTO member (installation, work_id, participant, from_no, role) VALUES (inst, wid, leader, 1, 'lead');
  END IF;
  PERFORM append(inst, wid, actor, 'request', txt, NULL, NULL, cid, hash);
  RETURN jsonb_build_object('work', wid, 'ref', ref, 'no', 1, 'created', true);
END $$;

CREATE FUNCTION work_threads.post_v1(inst text, wid uuid, actor text, cid uuid, k text, txt text, tgt text,
                                     reply bigint, limited text[]) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE who text; hash text; again jsonb; w work%ROWTYPE; prior message%ROWTYPE; n bigint;
BEGIN
  who := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array('post', wid, k, txt, tgt, reply, limited)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  IF k NOT IN ('note', 'ask', 'answer') OR limited IS NOT NULL THEN PERFORM fail('not_enabled'); END IF;
  IF txt IS NULL OR btrim(txt) = '' OR char_length(txt) > 16000 THEN PERFORM fail('invalid'); END IF;
  IF reply IS NOT NULL THEN
    SELECT * INTO prior FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.no = reply;
    IF NOT FOUND THEN PERFORM fail('invalid'); END IF;
  END IF;
  IF k = 'ask' THEN
    IF actor <> w.lead AND who <> 'person' THEN PERFORM fail('forbidden'); END IF;
    IF tgt IS NULL OR tgt = actor OR NOT is_member(inst, wid, tgt)
       OR (reply IS NOT NULL AND prior.kind <> 'answer') THEN PERFORM fail('invalid'); END IF;
  ELSIF k = 'answer' THEN
    IF tgt IS NOT NULL OR reply IS NULL OR prior.kind <> 'ask' OR prior.target IS DISTINCT FROM actor THEN
      PERFORM fail('invalid'); END IF;
    IF EXISTS (SELECT 1 FROM message m WHERE m.installation = inst AND m.work_id = wid AND m.reply_no = reply
               AND m.kind = 'answer') THEN PERFORM fail('answered'); END IF;
  ELSIF tgt IS NOT NULL THEN
    PERFORM fail('invalid');
  END IF;
  n := append(inst, wid, actor, k, txt, tgt, reply, cid, hash);
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

CREATE FUNCTION work_threads.member_v1(inst text, wid uuid, actor text, cid uuid, op text, who text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE akind text; hash text; again jsonb; w work%ROWTYPE; n bigint; held text;
BEGIN
  akind := may_act(inst, actor);
  hash := encode(sha256(convert_to(jsonb_build_array(op, wid, who)::text, 'UTF8')), 'hex');
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF w.state <> 'open' THEN PERFORM fail('closed'); END IF;
  SELECT m.role INTO held FROM member m WHERE m.installation = inst AND m.work_id = wid AND m.participant = who
    AND m.until_no IS NULL;
  IF op = 'join' THEN
    IF actor <> w.lead AND akind <> 'person' THEN PERFORM fail('forbidden'); END IF;
    IF NOT EXISTS (SELECT 1 FROM acts_for a WHERE a.installation = inst AND a.participant = who) THEN
      PERFORM fail('invalid'); END IF;
    IF held IS NOT NULL THEN
      RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', NULL, 'created', false); END IF;
    n := append(inst, wid, actor, 'system', who || ' joined', NULL, NULL, cid, hash);
    INSERT INTO member (installation, work_id, participant, from_no, role) VALUES (inst, wid, who, n, 'contributor');
  ELSIF op = 'leave' THEN
    IF actor <> who AND akind <> 'person' THEN PERFORM fail('forbidden'); END IF;
    IF held IS DISTINCT FROM 'contributor' THEN PERFORM fail('invalid'); END IF;
    n := append(inst, wid, actor, 'system', who || ' left', NULL, NULL, cid, hash);
    UPDATE member SET until_no = n WHERE installation = inst AND work_id = wid AND participant = who AND until_no IS NULL;
  ELSIF op = 'set_lead' THEN
    IF akind <> 'person' THEN PERFORM fail('forbidden'); END IF;
    IF held IS DISTINCT FROM 'contributor' THEN PERFORM fail('invalid'); END IF;
    n := append(inst, wid, actor, 'system', who || ' leads', NULL, NULL, cid, hash);
    UPDATE member SET until_no = n WHERE installation = inst AND work_id = wid AND participant IN (who, w.lead)
      AND until_no IS NULL;
    INSERT INTO member (installation, work_id, participant, from_no, role)
      VALUES (inst, wid, w.lead, n, 'contributor'), (inst, wid, who, n, 'lead');
    UPDATE work SET lead = who WHERE installation = inst AND id = wid;
  ELSE
    PERFORM fail('not_enabled');
  END IF;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

-- Current membership gives the history from number 1. No read changes anything.
CREATE FUNCTION work_threads.read_v1(inst text, wid uuid, actor text, after_no bigint, lim integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE w work%ROWTYPE; rows jsonb; upto bigint;
BEGIN
  PERFORM may_act(inst, actor);
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object('no', s.no, 'author', s.author, 'kind', s.kind, 'body', s.body,
           'target', s.target, 'reply_no', s.reply_no, 'at', s.at) ORDER BY s.no), '[]'::jsonb), max(s.no)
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

CREATE FUNCTION work_threads.find_v1(inst text, actor text, skind text, skey text) RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (SELECT w.id FROM work w WHERE w.installation = inst AND w.source_kind = skind AND w.source_key = skey
          AND is_member(inst, w.id, actor));
END $$;

-- Asks in open works that nobody has answered, oldest first, for works this participant is on.
CREATE FUNCTION work_threads.pending_v1(inst text, actor text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
BEGIN
  PERFORM may_act(inst, actor);
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('work', w.id, 'ref', w.short_ref, 'no', m.no,
            'target', m.target, 'body', m.body, 'source_key', w.source_key) ORDER BY m.at, m.no), '[]'::jsonb)
    FROM message m JOIN work w ON w.installation = m.installation AND w.id = m.work_id
    WHERE m.installation = inst AND m.kind = 'ask' AND w.state = 'open' AND is_member(inst, w.id, actor)
      AND is_member(inst, w.id, m.target)
      AND NOT EXISTS (SELECT 1 FROM message a WHERE a.installation = m.installation AND a.work_id = m.work_id
                      AND a.kind = 'answer' AND a.reply_no = m.no));
END $$;

REVOKE ALL ON ALL TABLES IN SCHEMA work_threads FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA work_threads FROM PUBLIC;
