-- Separate, opt-in staging migration. The installer owns the transaction.
-- No pre-existing work, budget, membership, correction logic or login changes.
CREATE TABLE work_threads.planning_reader (
    login name PRIMARY KEY, actor text UNIQUE NOT NULL CHECK(actor IN ('mc','cos'))
);
REVOKE ALL ON work_threads.planning_reader FROM PUBLIC;

CREATE TABLE work_threads.planning_grant (
    installation text NOT NULL CHECK (installation='staging'),
    work_id uuid NOT NULL, actor text NOT NULL CHECK(actor IN ('mc','cos')),
    request_id uuid NOT NULL, request_data jsonb NOT NULL,
    bound_micros bigint NOT NULL CHECK(bound_micros>0),
    epoch bigint NOT NULL, joined_no bigint NOT NULL,
    PRIMARY KEY (installation,work_id,actor),
    UNIQUE (installation,request_id),
    FOREIGN KEY (installation,work_id) REFERENCES work_threads.work(installation,id),
    CHECK ((request_data->>'environment'='dev' AND request_data->>'lead'=actor) IS TRUE)
);
REVOKE ALL ON work_threads.planning_grant FROM PUBLIC;

-- Only the deployment owner writes grants. Check the live thread and the
-- precise membership at every read, reservation, execution and publication.
CREATE FUNCTION work_threads.planning_grants(inst text, actor_id text)
RETURNS SETOF work_threads.planning_grant LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,work_threads,pg_temp AS $$
 SELECT g.* FROM planning_grant g
 JOIN work w ON w.installation=g.installation AND w.id=g.work_id
 JOIN member m ON m.installation=g.installation AND m.work_id=g.work_id
              AND m.participant=g.actor AND m.from_no=g.joined_no AND m.until_no IS NULL
 WHERE inst='staging' AND g.installation=inst AND g.actor=actor_id
   AND may_act(inst,actor_id)='agent'
   AND EXISTS (SELECT FROM planning_reader r WHERE r.login=session_user AND r.actor=actor_id)
   AND NOT EXISTS (SELECT FROM acts_for f WHERE f.login=session_user
       AND (f.installation<>inst OR f.participant<>actor_id))
   AND w.state='open' AND w.lead=g.actor AND w.cap_from=g.epoch
   AND w.source_kind=CASE g.actor WHEN 'mc' THEN 'conversation' ELSE 'cos-conversation' END
   AND w.source_key=g.request_data->>'conversation'
   AND jsonb_typeof(w.budget_json->'usd_micros')='number'
   AND w.budget_json->>'usd_micros' ~ '^[1-9][0-9]{0,17}$'
   AND NOT EXISTS (SELECT FROM message msg WHERE msg.installation=inst
       AND msg.work_id=w.id AND msg.limited_to IS NOT NULL
       AND (actor_id=ANY(msg.limited_to)) IS NOT TRUE)
$$;
REVOKE ALL ON FUNCTION work_threads.planning_grants(text,text) FROM PUBLIC;

CREATE TABLE work_threads.review_cost (
 installation text NOT NULL, work_id uuid NOT NULL, operation uuid NOT NULL, request_id uuid NOT NULL, actor text NOT NULL,
 bound_micros bigint NOT NULL CHECK(bound_micros>0),
 actual_micros bigint CHECK(actual_micros>=0),
 answer_hash bytea CHECK (answer_hash IS NULL OR (started AND octet_length(answer_hash)=32)),
 ask_no bigint, input_no bigint NOT NULL, epoch bigint NOT NULL, joined_no bigint NOT NULL, started boolean NOT NULL DEFAULT false,
 PRIMARY KEY(installation,operation),
 FOREIGN KEY(installation,work_id) REFERENCES work_threads.work(installation,id)
);
CREATE UNIQUE INDEX one_ask_start ON work_threads.review_cost(installation,work_id,ask_no)
 WHERE started AND ask_no IS NOT NULL;
CREATE UNIQUE INDEX one_review_start ON work_threads.review_cost(installation,request_id) WHERE started;
REVOKE ALL ON work_threads.review_cost FROM PUBLIC;

CREATE FUNCTION work_threads.reserve_review(inst text,wid uuid,actor_id text,op uuid,bound bigint,expected_no bigint,logical_id uuid DEFAULT NULL,expected_ask bigint DEFAULT NULL)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,work_threads,pg_temp AS $$
DECLARE w work%ROWTYPE; total numeric; lim numeric; prior review_cost%ROWTYPE;
        req uuid := coalesce(logical_id,op);
BEGIN
 IF may_act(inst,actor_id) IS DISTINCT FROM 'agent' OR op IS NULL OR bound IS NULL OR bound<=0 THEN
    PERFORM fail('invalid');
 END IF;
 SELECT * INTO w FROM work WHERE installation=inst AND id=wid FOR UPDATE;
 IF NOT FOUND OR NOT is_member(inst,wid,actor_id) THEN PERFORM fail('not_found'); END IF;
 IF w.state <> 'open' THEN RETURN 'stopped'; END IF;
 PERFORM 1 FROM planning_grant g WHERE g.installation=inst AND g.work_id=wid
    AND g.actor=actor_id AND g.request_id=logical_id FOR SHARE;
 IF NOT FOUND THEN RETURN 'unbound'; END IF;
 IF expected_ask IS NOT NULL OR NOT EXISTS (
    SELECT FROM planning_grants(inst,actor_id) g WHERE g.work_id=wid
       AND g.request_id=logical_id AND g.bound_micros=bound)
 THEN RETURN 'unbound'; END IF;
 IF expected_no IS DISTINCT FROM w.last_no THEN RETURN 'stale'; END IF;
 IF expected_ask IS NULL AND EXISTS (
    SELECT 1 FROM message q WHERE q.installation=inst AND q.work_id=wid
      AND q.kind='ask' AND q.target=actor_id AND NOT EXISTS (
       SELECT 1 FROM message a WHERE a.installation=inst AND a.work_id=wid
        AND a.kind='answer' AND a.reply_no=q.no))
 THEN RETURN 'missing_ask'; END IF;
 -- A never-started ticket from an older epoch cannot execute. A started
 -- ticket remains charged until a verified receipt settles its actual cost.
 UPDATE review_cost c SET actual_micros=0
 WHERE c.installation=inst AND c.work_id=wid AND NOT c.started AND c.actual_micros IS NULL
 AND (c.epoch<w.cap_from OR c.input_no<w.last_no OR NOT EXISTS (
    SELECT 1 FROM member m WHERE m.installation=inst AND m.work_id=wid
      AND m.participant=c.actor AND m.from_no=c.joined_no AND m.until_no IS NULL));
 IF EXISTS(SELECT 1 FROM review_cost WHERE installation=inst AND operation=op
            AND work_id=wid AND actor=actor_id AND bound_micros=bound AND request_id=req AND ask_no IS NOT DISTINCT FROM expected_ask
            AND epoch=w.cap_from AND NOT started AND actual_micros IS NULL)
 THEN RETURN 'pending'; END IF;
 IF EXISTS(SELECT 1 FROM review_cost WHERE installation=inst AND operation=op) THEN RETURN 'duplicate'; END IF;
 -- Re-admit a changed snapshot only after owner notes and a proven
 -- non-start. Old ticket IDs remain immutable, including zero settlements.
 SELECT * INTO prior FROM review_cost WHERE installation=inst AND request_id=req
 ORDER BY input_no DESC LIMIT 1;
 IF FOUND THEN
   IF prior.ask_no IS DISTINCT FROM expected_ask OR prior.work_id<>wid OR prior.actor<>actor_id OR prior.bound_micros<>bound
      OR prior.started OR prior.actual_micros IS DISTINCT FROM 0
      OR prior.epoch<>w.cap_from OR prior.input_no>=expected_no
      OR NOT EXISTS (SELECT 1 FROM member m WHERE m.installation=inst AND m.work_id=wid
          AND m.participant=actor_id AND m.from_no=prior.joined_no AND m.until_no IS NULL)
      OR EXISTS (SELECT 1 FROM message msg WHERE msg.installation=inst AND msg.work_id=wid
          AND msg.no>prior.input_no AND (msg.kind<>'note' OR NOT EXISTS (
            SELECT 1 FROM member own WHERE own.installation=inst AND own.work_id=wid
              AND own.participant=msg.author AND own.role='owner' AND own.until_no IS NULL)))
   THEN RETURN 'duplicate'; END IF;
 END IF;
 IF jsonb_typeof(w.budget_json->'usd_micros') IS DISTINCT FROM 'number'
    OR (w.budget_json->>'usd_micros') !~ '^[1-9][0-9]{0,17}$' THEN RETURN 'unconfigured'; END IF;
 lim := (w.budget_json->>'usd_micros')::numeric;
 SELECT coalesce(sum(coalesce(actual_micros,bound_micros)),0) INTO total
 FROM review_cost WHERE installation=inst AND work_id=wid;
 IF total+bound>lim THEN
    PERFORM append(inst,wid,actor_id,'system','Review budget insufficient. Paused for owner review.',
        NULL,NULL,gen_random_uuid(),encode(sha256(convert_to(op::text,'UTF8')),'hex'));
    UPDATE work SET state='stopped' WHERE installation=inst AND id=wid;
    RETURN 'budget';
 END IF;
 INSERT INTO review_cost(installation,work_id,operation,request_id,actor,bound_micros,ask_no,input_no,epoch,joined_no)
 SELECT inst,wid,op,req,actor_id,bound,expected_ask,w.last_no,w.cap_from,m.from_no FROM member m
 WHERE m.installation=inst AND m.work_id=wid AND m.participant=actor_id AND m.until_no IS NULL
 ON CONFLICT(installation,operation) DO NOTHING;
 IF NOT FOUND THEN RETURN 'duplicate'; END IF;
 RETURN 'reserved';
END $$;
REVOKE ALL ON FUNCTION work_threads.reserve_review(text,uuid,text,uuid,bigint,bigint,uuid,bigint) FROM PUBLIC;

-- A reservation alone never allows execution. Fence retries across Stop/resume and rejoin.
CREATE FUNCTION work_threads.begin_review(inst text,wid uuid,actor_id text,op uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,work_threads,pg_temp AS $$
DECLARE w work%ROWTYPE;
BEGIN
 IF may_act(inst,actor_id) IS DISTINCT FROM 'agent' THEN PERFORM fail('forbidden'); END IF;
 SELECT * INTO w FROM work WHERE installation=inst AND id=wid FOR UPDATE;
 IF NOT FOUND OR NOT is_member(inst,wid,actor_id) THEN PERFORM fail('not_found'); END IF;
 IF w.state <> 'open' THEN RETURN false; END IF;
 PERFORM 1 FROM planning_grant g WHERE g.installation=inst AND g.work_id=wid
    AND g.actor=actor_id FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF EXISTS (SELECT FROM review_cost c WHERE c.installation=inst AND c.work_id=wid
     AND c.operation=op AND coalesce((w.budget_json->>'usd_micros')::numeric,0) <
     (SELECT sum(coalesce(actual_micros,bound_micros)) FROM review_cost
      WHERE installation=inst AND work_id=wid)) THEN RETURN false; END IF;
 UPDATE review_cost c SET started=true
 WHERE c.installation=inst AND c.work_id=wid AND c.operation=op AND c.actor=actor_id
   AND EXISTS (SELECT FROM planning_grants(inst,actor_id) g
              WHERE g.work_id=wid AND g.request_id=c.request_id AND g.bound_micros=c.bound_micros)
   AND NOT c.started AND c.actual_micros IS NULL AND c.epoch=w.cap_from AND c.input_no=w.last_no
   AND EXISTS (SELECT 1 FROM member m WHERE m.installation=inst AND m.work_id=wid
               AND m.participant=actor_id AND m.from_no=c.joined_no AND m.until_no IS NULL);
 RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION work_threads.begin_review(text,uuid,text,uuid) FROM PUBLIC;

-- Accounting is owner-side. A caller may not release its own reservation.
CREATE FUNCTION work_threads.record_cost(inst text,wid uuid,op uuid,actual bigint)
RETURNS boolean LANGUAGE plpgsql SET search_path=pg_catalog,work_threads,pg_temp AS $$
DECLARE w work%ROWTYPE; prior bigint; estimate bigint; who text; total numeric; exposure numeric; began boolean;
BEGIN
 IF actual IS NULL OR actual<0 THEN RETURN false; END IF;
 SELECT * INTO w FROM work WHERE installation=inst AND id=wid FOR UPDATE;
 SELECT actual_micros,actor,started,bound_micros INTO prior,who,began,estimate FROM review_cost WHERE installation=inst AND work_id=wid AND operation=op;
 IF NOT FOUND THEN RETURN false; END IF;
 IF NOT began AND actual<>0 THEN RETURN false; END IF;
 IF prior IS NOT NULL THEN RETURN prior=actual; END IF;
 UPDATE review_cost SET actual_micros=actual WHERE installation=inst AND work_id=wid AND operation=op;
 IF actual>estimate AND w.state<>'concluded' THEN
    PERFORM append(inst,wid,who,'system','Verified cost exceeded the reserved amount by ' ||
        (actual-estimate)::text || ' USD micros.', NULL,NULL,gen_random_uuid(),
        encode(sha256(convert_to(op::text,'UTF8')),'hex'));
 END IF;
 SELECT sum(actual_micros),sum(coalesce(actual_micros,bound_micros))
 INTO total,exposure FROM review_cost WHERE installation=inst AND work_id=wid;
 -- Equality on exposure alone includes unstarted work already authorized.
 -- Never discard actual spend even when a provider exceeded its promised bound.
 IF w.state='open' AND (total >= (w.budget_json->>'usd_micros')::numeric
                         OR exposure > (w.budget_json->>'usd_micros')::numeric) THEN
    PERFORM append(inst,wid,who,'system','Review budget reached. Paused for owner review.',
        NULL,NULL,gen_random_uuid(),encode(sha256(convert_to(op::text,'UTF8')),'hex'));
    UPDATE work SET state='stopped' WHERE installation=inst AND id=wid;
 END IF;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION work_threads.record_cost(text,uuid,uuid,bigint) FROM PUBLIC;

-- Failed secondary admission can void only its own never-started ticket.
CREATE FUNCTION work_threads.release_unstarted(inst text,wid uuid,actor_id text,op uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,work_threads,pg_temp AS $$
BEGIN
 IF may_act(inst,actor_id) IS DISTINCT FROM 'agent' THEN PERFORM fail('forbidden'); END IF;
 PERFORM 1 FROM work WHERE installation=inst AND id=wid FOR UPDATE;
 UPDATE review_cost SET actual_micros=0
 WHERE installation=inst AND work_id=wid AND operation=op AND actor=actor_id
 AND NOT started AND actual_micros IS NULL;
 RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION work_threads.release_unstarted(text,uuid,text,uuid) FROM PUBLIC;

-- Only hold the work row for the final local append. Never wait here on Stop.
CREATE FUNCTION work_threads.allow_publication(inst text,wid uuid,actor_id text,op uuid,answer_text text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,work_threads,pg_temp AS $$
DECLARE w work%ROWTYPE;
BEGIN
 IF may_act(inst,actor_id) IS DISTINCT FROM 'agent' THEN PERFORM fail('forbidden'); END IF;
 SELECT * INTO w FROM work WHERE installation=inst AND id=wid FOR UPDATE NOWAIT;
 IF NOT FOUND OR w.state <> 'open' THEN RETURN false; END IF;
 PERFORM 1 FROM planning_grant g WHERE g.installation=inst AND g.work_id=wid
    AND g.actor=actor_id AND g.request_id=op FOR SHARE NOWAIT;
 IF NOT FOUND THEN RETURN false; END IF;
 IF NOT EXISTS (SELECT FROM planning_grants(inst,actor_id) g
                WHERE g.work_id=wid AND g.request_id=op) THEN RETURN false; END IF;
 RETURN EXISTS(SELECT 1 FROM review_cost c JOIN member m
   ON m.installation=c.installation AND m.work_id=c.work_id AND m.participant=c.actor
   AND m.from_no=c.joined_no AND m.until_no IS NULL
   WHERE c.installation=inst AND c.work_id=wid AND c.request_id=op AND c.actor=actor_id
   AND c.answer_hash=sha256(convert_to(answer_text,'UTF8'))
   AND c.started AND c.epoch=w.cap_from AND c.ask_no IS NULL AND c.input_no=w.last_no);
EXCEPTION WHEN lock_not_available THEN RETURN false;
END $$;
REVOKE ALL ON FUNCTION work_threads.allow_publication(text,uuid,text,uuid,text) FROM PUBLIC;

-- Disclosure policy: hold the whole review if any note is outside this
-- participant's audience. Never pass a partial conversation as complete.
CREATE FUNCTION work_threads.review_page(inst text,wid uuid,actor_id text,after_no bigint)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,work_threads,pg_temp AS $$
BEGIN
 IF may_act(inst,actor_id) IS DISTINCT FROM 'agent' THEN PERFORM fail('forbidden'); END IF;
 PERFORM 1 FROM work WHERE installation=inst AND id=wid AND state='open' FOR SHARE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 PERFORM 1 FROM planning_grant g WHERE g.installation=inst AND g.work_id=wid
    AND g.actor=actor_id FOR SHARE;
 IF NOT FOUND OR NOT is_member(inst,wid,actor_id) THEN RETURN NULL; END IF;
 IF EXISTS (SELECT 1 FROM message m WHERE m.installation=inst AND m.work_id=wid
            AND m.limited_to IS NOT NULL AND (actor_id=ANY(m.limited_to)) IS NOT TRUE)
 THEN RETURN NULL; END IF;
 IF NOT EXISTS (SELECT FROM planning_grants(inst,actor_id) g WHERE g.work_id=wid)
 THEN RETURN NULL; END IF;
 RETURN read_v1(inst,wid,actor_id,after_no,100);
END $$;
REVOKE ALL ON FUNCTION work_threads.review_page(text,uuid,text,bigint) FROM PUBLIC;

-- Trusted accounting only. Serialize with Stop and publication. A late receipt
-- can settle spend but cannot reopen work or grant permission to publish.
CREATE FUNCTION work_threads.review_receipt(inst text,wid uuid,req uuid,actual bigint,answer_digest bytea)
RETURNS boolean LANGUAGE plpgsql SET search_path=pg_catalog,work_threads,pg_temp AS $$
DECLARE ticket uuid; prior bytea;
BEGIN
 IF inst IS DISTINCT FROM 'staging' OR actual IS NULL OR actual<0 OR
    answer_digest IS NULL OR octet_length(answer_digest)<>32 THEN RETURN false; END IF;
 PERFORM 1 FROM work WHERE installation=inst AND id=wid FOR UPDATE;
 SELECT operation,answer_hash INTO ticket,prior FROM review_cost
    WHERE installation=inst AND work_id=wid AND request_id=req AND started FOR UPDATE;
 IF NOT FOUND OR (prior IS NOT NULL AND prior<>answer_digest) THEN RETURN false; END IF;
 IF record_cost(inst,wid,ticket,actual) IS NOT TRUE THEN RETURN false; END IF;
 IF prior IS NULL THEN
    UPDATE review_cost SET answer_hash=answer_digest
      WHERE installation=inst AND work_id=wid AND operation=ticket AND answer_hash IS NULL;
 END IF;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION work_threads.review_receipt(text,uuid,uuid,bigint,bytea) FROM PUBLIC;
