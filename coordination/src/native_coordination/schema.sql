-- Install in a dedicated database as its migration owner. Fail on collision.
CREATE SCHEMA coordination;
REVOKE ALL ON SCHEMA coordination FROM PUBLIC;
SET LOCAL search_path = pg_catalog, coordination, pg_temp;

CREATE TABLE coordination.route (
    id uuid PRIMARY KEY,
    installation text NOT NULL CHECK (installation <> ''),
    domain text NOT NULL CHECK (domain <> ''),
    approver name NOT NULL, lead name NOT NULL, coordinator name NOT NULL, reviewer name NOT NULL, verifier name NOT NULL,
    expires timestamptz NOT NULL, revoked timestamptz,
    CHECK (approver NOT IN (lead,coordinator,reviewer,verifier) AND lead <> coordinator AND reviewer NOT IN (lead,coordinator)
           AND verifier NOT IN (lead,coordinator,reviewer))
);
CREATE TABLE coordination.work (
    id uuid PRIMARY KEY,
    route_id uuid NOT NULL REFERENCES coordination.route,
    conversation text NOT NULL, brief text NOT NULL, pin name,
    revision bigint NOT NULL DEFAULT 0, phase text NOT NULL,
    due timestamptz NOT NULL, deadline timestamptz NOT NULL CHECK (deadline > due),
    approval text, answer text, digest text,
    engine text NOT NULL DEFAULT 'native-v1' CHECK (engine = 'native-v1')
);
CREATE INDEX pending ON coordination.work(route_id,phase,due,id);
CREATE TABLE coordination.event (
    work_id uuid NOT NULL REFERENCES coordination.work,
    revision bigint NOT NULL,
    actor name NOT NULL, command_id uuid NOT NULL,
    intent bytea NOT NULL, action text NOT NULL, reason text,
    route_id uuid NOT NULL REFERENCES coordination.route,
    phase text NOT NULL, digest text,
    recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(work_id,revision), UNIQUE(actor,command_id)
);

CREATE FUNCTION coordination.apply_v1(wid uuid, cid uuid, expected bigint,
    action_in text, body jsonb DEFAULT '{}') RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, coordination, pg_temp AS $$
DECLARE
    who name := session_user;
    w coordination.work; r coordination.route; dest coordination.route; prior coordination.event;
    fingerprint bytea;
    why text := nullif(btrim(body->>'reason'),'');
    now_at timestamptz;
BEGIN
    IF wid IS NULL OR cid IS NULL OR expected IS NULL OR action_in IS NULL OR
       body IS NULL OR jsonb_typeof(body) <> 'object' OR octet_length(body::text)>65536
       OR EXISTS (SELECT FROM jsonb_each(body) WHERE jsonb_typeof(value)<>'string')
    THEN RAISE EXCEPTION 'invalid command'; END IF;
    IF body - (CASE action_in
        WHEN 'request' THEN ARRAY['route','brief','conversation','ttl','delay','pin']
        WHEN 'offer' THEN ARRAY['route','reason']
        WHEN 'approve' THEN ARRAY['confirmation']
        WHEN 'return' THEN ARRAY['answer']
        WHEN 'verify' THEN ARRAY['digest']
        WHEN 'accept' THEN ARRAY['reason']
        WHEN 'stop' THEN ARRAY['reason']
        ELSE ARRAY[]::text[] END) <> '{}'::jsonb
    THEN RAISE EXCEPTION 'unexpected fields'; END IF;
    fingerprint := sha256(convert_to(jsonb_build_array(wid,expected,action_in,body)::text,'UTF8'));
    -- Serialize first creation and retries even when there is no work row.
    PERFORM pg_advisory_xact_lock(hashtextextended(wid::text,43));
    SELECT * INTO w FROM work WHERE id=wid FOR UPDATE;
    IF w.id IS NULL THEN
        IF action_in <> 'request' OR expected <> 0 THEN RAISE EXCEPTION 'unavailable'; END IF;
        w.id := wid; w.route_id := (body->>'route')::uuid; w.revision := 0;
    END IF;
    SELECT * INTO r FROM route WHERE id=w.route_id FOR SHARE;
    IF NOT FOUND OR who NOT IN (r.approver,r.lead,r.coordinator,r.reviewer,r.verifier) THEN
        RAISE EXCEPTION 'unavailable';
    END IF;
    SELECT * INTO prior FROM event WHERE actor=who AND command_id=cid;
    IF FOUND THEN
        IF NOT (who=r.lead AND action_in='stop') AND (r.revoked IS NOT NULL OR clock_timestamp()>=r.expires) THEN
            RAISE EXCEPTION 'unavailable';
        END IF;
        IF prior.intent <> fingerprint THEN RAISE EXCEPTION 'command reused'; END IF;
        -- A prior receipt never conveys current permission, data or a new effect.
        RETURN jsonb_build_object('id',wid,'revision',prior.revision,'phase',prior.phase,'replay',true);
    END IF;
    IF w.revision <> expected THEN RAISE EXCEPTION 'stale revision'; END IF;
    IF action_in='offer' THEN
        SELECT * INTO dest FROM route WHERE id=(body->>'route')::uuid FOR SHARE;
        IF NOT FOUND OR (dest.installation,dest.domain,dest.approver,dest.lead,dest.coordinator,dest.verifier)
          IS DISTINCT FROM (r.installation,r.domain,r.approver,r.lead,r.coordinator,r.verifier)
          OR dest.revoked IS NOT NULL OR (w.pin IS NOT NULL AND dest.reviewer<>w.pin)
        THEN RAISE EXCEPTION 'ineligible recipient'; END IF;
    END IF;
    now_at := clock_timestamp();
    IF action_in='stop' AND who=r.lead AND why IS NOT NULL
       AND w.phase IN ('requested','assigned','offered','queued','claimed','returned','verified') THEN
        w.phase := CASE WHEN w.phase IN ('claimed','returned','verified') THEN 'held' ELSE 'withdrawn' END;
        w.approval := NULL;
    ELSIF r.revoked IS NOT NULL OR now_at>=r.expires OR now_at>=w.deadline THEN
        RAISE EXCEPTION 'expired or revoked';
    ELSIF action_in='request' AND who=r.lead AND expected=0 THEN
        w.conversation := nullif(btrim(body->>'conversation'),'');
        w.brief := nullif(btrim(body->>'brief'),'');
        w.pin := (body->>'pin')::name;
        IF w.pin IS NOT NULL AND (w.pin<>r.reviewer OR w.pin::text<>body->>'pin') THEN
            RAISE EXCEPTION 'invalid pin';
        END IF;
        w.due := now_at + make_interval(secs=>coalesce((body->>'delay')::integer,0));
        w.deadline := now_at + make_interval(secs=>(body->>'ttl')::integer);
        IF w.deadline IS NULL OR w.due<now_at OR w.deadline<=w.due OR w.deadline>r.expires
           OR w.brief IS NULL OR w.conversation IS NULL THEN RAISE EXCEPTION 'invalid window'; END IF;
        w.phase := 'requested'; w.engine := 'native-v1';
        INSERT INTO work SELECT w.*;
    ELSIF action_in='assign' AND who=r.coordinator AND w.phase='requested' THEN
        w.phase := 'assigned';
    ELSIF action_in='offer' AND who=r.coordinator AND w.phase IN ('assigned','offered','queued')
        AND why IS NOT NULL AND dest.expires>=w.deadline THEN
        IF (SELECT count(*) FROM event WHERE work_id=wid AND action='offer') >= 8 THEN
            RAISE EXCEPTION 'offer budget exhausted';
        END IF;
        -- Same accountable parties. Approval re-reads the destination grant on its own call.
        w.route_id := dest.id; w.phase := 'offered';
        w.approval := 'K-'||upper(substr(replace(gen_random_uuid()::text,'-',''),1,12));
    ELSIF action_in='approve' AND who=r.approver AND w.phase='offered'
        AND body->>'confirmation'='Yes '||w.approval THEN
        w.phase := 'queued'; w.approval := NULL;
    ELSIF action_in='claim' AND who=r.reviewer AND w.phase='queued' AND now_at>=w.due THEN
        w.phase := 'claimed';
    ELSIF action_in='return' AND who=r.reviewer AND w.phase='claimed'
        AND nullif(btrim(body->>'answer'),'') IS NOT NULL THEN
        w.answer := body->>'answer'; w.digest := encode(sha256(convert_to(w.answer,'UTF8')),'hex');
        w.phase := 'returned';
    ELSIF action_in='verify' AND who=r.verifier AND w.phase='returned' AND body->>'digest'=w.digest THEN
        w.phase := 'verified';
    ELSIF action_in='accept' AND who=r.lead AND w.phase='verified' AND why IS NOT NULL THEN
        w.phase := 'accepted';
    ELSE RAISE EXCEPTION 'transition refused'; END IF;
    w.revision := w.revision+1;
    UPDATE work SET revision=w.revision,phase=w.phase,route_id=w.route_id,approval=w.approval,
        answer=w.answer,digest=w.digest WHERE id=wid;
    INSERT INTO event(work_id,revision,actor,command_id,intent,action,reason,route_id,phase,digest)
        VALUES(wid,w.revision,who,cid,fingerprint,action_in,why,w.route_id,w.phase,w.digest);
    RETURN jsonb_build_object('id',wid,'revision',w.revision,'phase',w.phase,'replay',false);
END $$;

CREATE FUNCTION coordination.read_v1(wid uuid) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, coordination, pg_temp AS $$
    SELECT jsonb_build_object(
      'id',w.id,'revision',w.revision,'phase',w.phase,'deadline',w.deadline)
    || CASE WHEN session_user=r.reviewer THEN jsonb_build_object('brief',w.brief)
       WHEN session_user=r.verifier THEN jsonb_build_object('answer',w.answer,'digest',w.digest)
       WHEN session_user IN (r.approver,r.lead,r.coordinator) THEN jsonb_build_object(
       'route',r.id,'domain',r.domain,'installation',r.installation,'due',w.due,
       'blocked',r.revoked IS NOT NULL OR statement_timestamp()>=least(w.deadline,r.expires),
       'approver',r.approver,'lead',r.lead,'coordinator',r.coordinator,'reviewer',r.reviewer,'verifier',r.verifier,
       'brief',w.brief,'answer',w.answer,'digest',w.digest,
       'conversation',w.conversation,'pin',w.pin,'engine',w.engine,
       'approval',CASE WHEN session_user=r.approver AND statement_timestamp()<w.deadline THEN w.approval END,
       'history',(SELECT jsonb_agg(jsonb_build_object('revision',e.revision,'actor',e.actor,
         'command_id',e.command_id,'action',e.action,'reason',e.reason,'at',e.recorded,'phase',e.phase,'route',e.route_id,
         'recipient',p.reviewer,'digest',e.digest) ORDER BY e.revision)
         FROM event e JOIN route p ON p.id=e.route_id WHERE e.work_id=w.id))
       ELSE '{}'::jsonb END
    FROM work w JOIN route r ON r.id=w.route_id
    WHERE w.id=wid AND (session_user=r.lead OR (
      r.revoked IS NULL AND statement_timestamp()<r.expires AND
      (session_user IN (r.coordinator,r.approver) OR (statement_timestamp()<w.deadline AND
        ((session_user=r.reviewer AND w.phase='claimed') OR
         (session_user=r.verifier AND w.phase='returned'))))))
$$;

CREATE FUNCTION coordination.inbox_v1(after_id uuid DEFAULT NULL) RETURNS TABLE(
    id uuid, revision bigint, phase text, deadline timestamptz, blocked boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, coordination, pg_temp AS $$
    SELECT w.id,w.revision,w.phase,w.deadline,
           r.revoked IS NOT NULL OR statement_timestamp()>=least(r.expires,w.deadline)
    FROM work w JOIN route r ON r.id=w.route_id
    WHERE (after_id IS NULL OR w.id>after_id) AND w.phase NOT IN ('accepted','withdrawn')
      AND (session_user=r.lead OR (r.revoked IS NULL AND statement_timestamp()<least(r.expires,w.deadline)
       AND ((session_user=r.approver AND w.phase='offered') OR (session_user=r.coordinator AND w.phase IN ('requested','assigned','offered'))
         OR (session_user=r.reviewer AND (w.phase='claimed' OR
           (w.phase='queued' AND w.due<=statement_timestamp())))
         OR (session_user=r.verifier AND w.phase='returned'))))
    ORDER BY w.id LIMIT 100
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA coordination FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA coordination FROM PUBLIC;
