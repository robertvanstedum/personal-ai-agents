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

-- upgrade:additive:begin
-- 2.0: a piece of work is its first row. Further assignments point at it. Additions never rewrite the brief.
ALTER TABLE coordination.work ADD COLUMN IF NOT EXISTS piece uuid REFERENCES coordination.work;
ALTER TABLE coordination.work ADD COLUMN IF NOT EXISTS outcome uuid REFERENCES coordination.work;
ALTER TABLE coordination.work ADD COLUMN IF NOT EXISTS correction text;
ALTER TABLE coordination.work ADD COLUMN IF NOT EXISTS seen integer;
ALTER TABLE coordination.event ADD COLUMN IF NOT EXISTS answer text;
CREATE INDEX IF NOT EXISTS assignments ON coordination.work(piece) WHERE piece IS NOT NULL;
CREATE TABLE IF NOT EXISTS coordination.addition (
    piece uuid NOT NULL REFERENCES coordination.work,
    seq integer NOT NULL CHECK (seq > 0),
    actor name NOT NULL, body text NOT NULL,
    recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(piece,seq)
);
REVOKE ALL ON coordination.addition FROM PUBLIC;
-- 2.1: when a pickup or answer happened, beside when it was recorded. Answers kept only on the row are copied to history.
ALTER TABLE coordination.event ADD COLUMN IF NOT EXISTS occurred timestamptz;
UPDATE coordination.event e SET answer=w.answer FROM coordination.work w
    WHERE e.work_id=w.id AND e.action='return' AND e.answer IS NULL AND e.digest=w.digest AND w.answer IS NOT NULL;
-- upgrade:additive:end

CREATE FUNCTION coordination.apply_v1(wid uuid, cid uuid, expected bigint,
    action_in text, body jsonb DEFAULT '{}') RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, coordination, pg_temp AS $$
DECLARE
    who name := session_user;
    w coordination.work; r coordination.route; dest coordination.route; prior coordination.event;
    fingerprint bytea;
    why text := nullif(btrim(body->>'reason'),'');
    now_at timestamptz;
    root uuid;
    p coordination.work; pr coordination.route; s coordination.work; head coordination.work;
    settled boolean;
    happened timestamptz;
BEGIN
    IF wid IS NULL OR cid IS NULL OR expected IS NULL OR action_in IS NULL OR
       body IS NULL OR jsonb_typeof(body) <> 'object' OR octet_length(body::text)>65536
       OR EXISTS (SELECT FROM jsonb_each(body) WHERE jsonb_typeof(value)<>'string')
    THEN RAISE EXCEPTION 'invalid command'; END IF;
    IF body - (CASE action_in
        WHEN 'request' THEN ARRAY['route','brief','conversation','ttl','delay','pin','piece']
        WHEN 'add' THEN ARRAY['text']
        WHEN 'send_back' THEN ARRAY['reason']
        WHEN 'offer' THEN ARRAY['route','reason']
        WHEN 'approve' THEN ARRAY['confirmation']
        WHEN 'claim' THEN ARRAY['at']
        WHEN 'return' THEN ARRAY['answer','at']
        WHEN 'verify' THEN ARRAY['digest']
        WHEN 'accept' THEN ARRAY['reason']
        WHEN 'stop' THEN ARRAY['reason','picked']
        ELSE ARRAY[]::text[] END) <> '{}'::jsonb
    THEN RAISE EXCEPTION 'unexpected fields'; END IF;
    IF body ? 'picked' AND body->>'picked'<>'yes' THEN RAISE EXCEPTION 'invalid command'; END IF;
    fingerprint := sha256(convert_to(jsonb_build_array(wid,expected,action_in,body)::text,'UTF8'));
    -- One lock order for a piece and its assignments: the piece first. A row's piece never changes.
    SELECT coalesce(piece,id) INTO root FROM work WHERE id=wid;
    IF root IS NULL AND action_in='request' THEN root := (body->>'piece')::uuid; END IF;
    IF root IS NOT NULL AND root<>wid THEN PERFORM pg_advisory_xact_lock(hashtextextended(root::text,43)); END IF;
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
    happened := (body->>'at')::timestamptz;
    IF happened > now_at + interval '5 seconds' THEN RAISE EXCEPTION 'invalid time'; END IF;
    -- A piece has one outcome. An accepted first row counts even if it was accepted before 2.0.
    settled := coalesce((SELECT o.outcome IS NOT NULL OR o.phase='accepted' FROM work o
        WHERE o.id=coalesce(w.piece,wid)),false);
    IF action_in='stop' AND who=r.lead AND why IS NOT NULL
       AND w.phase IN ('requested','assigned','offered','queued','claimed','returned','verified') THEN
        -- 'picked': the delivery shows a pickup the record could not take in. It is held, never 'withdrawn'.
        w.phase := CASE WHEN w.phase IN ('claimed','returned','verified') OR body->>'picked'='yes'
                        THEN 'held' ELSE 'withdrawn' END;
        w.approval := NULL;
    ELSIF r.revoked IS NOT NULL OR now_at>=r.expires THEN
        RAISE EXCEPTION 'expired or revoked';
    -- A deadline limits what may still be sent or picked up. It never stops the record: a pickup made in time,
    -- its answer and the decisions about it are recorded whenever they arrive.
    ELSIF now_at>=w.deadline AND (action_in IN ('assign','offer','approve') OR (action_in='claim' AND happened IS NULL))
    THEN RAISE EXCEPTION 'expired or revoked';
    -- A stated pickup time must fall after this round was approved and due, and before its deadline. Delivery
    -- times are whole seconds, so each bound is taken to the second.
    ELSIF action_in='claim' AND happened>=date_trunc('second',w.deadline) THEN
        RAISE EXCEPTION 'expired or revoked';
    ELSIF action_in='claim' AND happened<date_trunc('second',greatest(w.due,
            (SELECT max(recorded) FROM event WHERE work_id=wid AND action='approve'))) THEN
        RAISE EXCEPTION 'invalid time';
    ELSIF action_in='request' AND who=r.lead AND expected=0 THEN
        IF body ? 'piece' THEN
            SELECT * INTO p FROM work WHERE id=(body->>'piece')::uuid FOR UPDATE;
            IF p.id IS NULL OR p.piece IS NOT NULL OR p.id=wid THEN RAISE EXCEPTION 'unavailable'; END IF;
            SELECT * INTO pr FROM route WHERE id=p.route_id FOR SHARE;
            IF (pr.installation,pr.domain,pr.approver,pr.lead,pr.coordinator,pr.verifier)
              IS DISTINCT FROM (r.installation,r.domain,r.approver,r.lead,r.coordinator,r.verifier)
              OR pr.revoked IS NOT NULL OR now_at>=pr.expires
            THEN RAISE EXCEPTION 'ineligible recipient'; END IF;
            IF body ?| ARRAY['brief','conversation','pin'] THEN RAISE EXCEPTION 'unexpected fields'; END IF;
            IF p.outcome IS NOT NULL OR p.phase='accepted' THEN RAISE EXCEPTION 'outcome recorded'; END IF;
            IF p.pin IS NOT NULL THEN RAISE EXCEPTION 'pinned work'; END IF;
            IF (SELECT count(*) FROM work WHERE piece=p.id)>=31 THEN
                RAISE EXCEPTION 'assignment budget exhausted';
            END IF;
            w.piece := p.id; w.conversation := p.conversation; w.brief := p.brief;
        ELSE
            w.conversation := nullif(btrim(body->>'conversation'),'');
            w.brief := nullif(btrim(body->>'brief'),'');
        END IF;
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
        AND w.correction IS NULL AND why IS NOT NULL AND dest.expires>=w.deadline THEN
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
        w.seen := (SELECT count(*) FROM addition WHERE piece=coalesce(w.piece,wid));
    ELSIF action_in='return' AND who=r.reviewer AND w.phase='claimed'
        AND nullif(btrim(body->>'answer'),'') IS NOT NULL THEN
        w.answer := body->>'answer'; w.digest := encode(sha256(convert_to(w.answer,'UTF8')),'hex');
        w.phase := 'returned';
    ELSIF action_in='verify' AND who=r.verifier AND w.phase='returned' AND body->>'digest'=w.digest THEN
        w.phase := 'verified';
    ELSIF action_in='accept' AND who=r.lead AND w.phase='verified' AND why IS NOT NULL AND NOT settled THEN
        w.phase := 'accepted';
        UPDATE work SET outcome=wid WHERE id=coalesce(w.piece,wid);
        -- Nothing left the system for an assignment that was never picked up.
        FOR s IN SELECT * FROM work WHERE coalesce(piece,id)=coalesce(w.piece,wid) AND id<>wid
            AND phase IN ('requested','assigned','offered','queued') ORDER BY id FOR UPDATE LOOP
            UPDATE work SET revision=s.revision+1,phase='withdrawn',approval=NULL WHERE id=s.id;
            INSERT INTO event(work_id,revision,actor,command_id,intent,action,reason,route_id,phase,digest)
                VALUES(s.id,s.revision+1,who,md5(cid::text||s.id::text)::uuid,fingerprint,'withdraw',
                    'outcome recorded',s.route_id,'withdrawn',s.digest);
        END LOOP;
        IF w.piece IS NOT NULL THEN
            SELECT * INTO head FROM work WHERE id=w.piece;
            IF NOT EXISTS (SELECT FROM event WHERE actor=who AND command_id=md5(cid::text||head.id::text)::uuid) THEN
                UPDATE work SET revision=head.revision+1 WHERE id=head.id;
                INSERT INTO event(work_id,revision,actor,command_id,intent,action,reason,route_id,phase,digest)
                    VALUES(head.id,head.revision+1,who,md5(cid::text||head.id::text)::uuid,fingerprint,'decided',
                        why,head.route_id,head.phase,head.digest);
            END IF;
        END IF;
    ELSIF action_in='send_back' AND who=r.lead AND w.phase='verified' AND why IS NOT NULL
        AND length(why)<=1000 AND NOT settled THEN
        IF (SELECT count(*) FROM event WHERE work_id=wid AND action='send_back')>=20 THEN
            RAISE EXCEPTION 'correction budget exhausted';
        END IF;
        -- The reason is new content for the same reviewer, so the owner approves again. History keeps the answer.
        IF NOT EXISTS (SELECT FROM event WHERE work_id=wid AND action='return' AND answer=w.answer) THEN
            RAISE EXCEPTION 'answer not in history';
        END IF;
        -- A new round, a new window of the same length.
        w.deadline := least(now_at + (w.deadline - w.due), r.expires); w.due := now_at;
        w.phase := 'offered'; w.correction := why; w.answer := NULL; w.digest := NULL; w.seen := NULL;
        w.approval := 'K-'||upper(substr(replace(gen_random_uuid()::text,'-',''),1,12));
    ELSIF action_in='add' AND who IN (r.approver,r.lead) AND w.piece IS NULL AND NOT settled
        AND nullif(btrim(body->>'text'),'') IS NOT NULL AND length(body->>'text')<=2000 THEN
        IF (SELECT count(*) FROM addition WHERE piece=wid)>=100 THEN
            RAISE EXCEPTION 'addition budget exhausted';
        END IF;
        INSERT INTO addition(piece,seq,actor,body)
            VALUES(wid,(SELECT count(*)+1 FROM addition WHERE piece=wid),who,body->>'text');
        -- An approval covers what the approver saw. Before pickup it lapses; a held claim is not revoked.
        IF w.phase='queued' THEN w.phase := 'offered'; END IF;
        IF w.phase='offered' THEN
            w.approval := 'K-'||upper(substr(replace(gen_random_uuid()::text,'-',''),1,12));
        END IF;
        -- What still waits for approval can be approved: a closed window reopens with the new text.
        IF w.phase IN ('requested','assigned','offered') AND now_at>=w.deadline THEN
            w.deadline := least(now_at + (w.deadline - w.due), r.expires); w.due := now_at;
        END IF;
        FOR s IN SELECT * FROM work WHERE piece=wid
            AND phase IN ('requested','assigned','offered','queued','claimed','returned','verified')
            ORDER BY id FOR UPDATE LOOP
            IF s.phase='queued' THEN s.phase := 'offered'; END IF;
            IF s.phase='offered' THEN
                s.approval := 'K-'||upper(substr(replace(gen_random_uuid()::text,'-',''),1,12));
            END IF;
            IF s.phase IN ('requested','assigned','offered') AND now_at>=s.deadline THEN
                SELECT least(now_at + (s.deadline - s.due), q.expires) INTO s.deadline FROM route q
                    WHERE q.id=s.route_id AND q.revoked IS NULL AND q.expires>now_at;
                IF FOUND THEN s.due := now_at; ELSE SELECT x.deadline INTO s.deadline FROM work x WHERE x.id=s.id; END IF;
            END IF;
            UPDATE work SET revision=s.revision+1,phase=s.phase,approval=s.approval,due=s.due,deadline=s.deadline
                WHERE id=s.id;
            INSERT INTO event(work_id,revision,actor,command_id,intent,action,reason,route_id,phase,digest)
                VALUES(s.id,s.revision+1,who,md5(cid::text||s.id::text)::uuid,fingerprint,'add',
                    NULL,s.route_id,s.phase,s.digest);
        END LOOP;
    ELSE RAISE EXCEPTION 'transition refused'; END IF;
    w.revision := w.revision+1;
    UPDATE work SET revision=w.revision,phase=w.phase,route_id=w.route_id,approval=w.approval,
        answer=w.answer,digest=w.digest,correction=w.correction,seen=w.seen,due=w.due,deadline=w.deadline WHERE id=wid;
    INSERT INTO event(work_id,revision,actor,command_id,intent,action,reason,route_id,phase,digest,answer,occurred)
        VALUES(wid,w.revision,who,cid,fingerprint,action_in,why,w.route_id,w.phase,w.digest,
            CASE WHEN action_in='return' THEN w.answer END,
            CASE WHEN action_in IN ('claim','return') THEN happened END);
    RETURN jsonb_build_object('id',wid,'revision',w.revision,'phase',w.phase,'replay',false);
END $$;

CREATE FUNCTION coordination.read_v1(wid uuid) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, coordination, pg_temp AS $$
    SELECT jsonb_build_object(
      'id',w.id,'revision',w.revision,'phase',w.phase,'deadline',w.deadline)
    || CASE WHEN session_user=r.verifier THEN jsonb_build_object('answer',w.answer,'digest',w.digest)
       WHEN session_user IN (r.reviewer,r.approver,r.lead,r.coordinator) THEN
         -- 'brief' is everything a recipient must see: the original, the additions in order, any correction.
         jsonb_build_object('brief', w.brief
           || coalesce((SELECT E'\n\nAdded later, in order:\n'||string_agg(a.seq||'. '||a.body, E'\n' ORDER BY a.seq)
                        FROM addition a WHERE a.piece=coalesce(w.piece,w.id)
                          AND (session_user<>r.reviewer OR a.seq<=w.seen)),'')
           || coalesce(E'\n\nReturned for correction: '||w.correction,''))
         || coalesce((SELECT jsonb_build_object('original',w.brief,'additions',jsonb_agg(jsonb_build_object(
                'seq',a.seq,'actor',a.actor,'text',a.body,'at',a.recorded) ORDER BY a.seq))
              FROM addition a WHERE a.piece=coalesce(w.piece,w.id) AND (session_user<>r.reviewer OR a.seq<=w.seen)
              HAVING count(*)>0),'{}'::jsonb)
         || CASE WHEN w.correction IS NULL THEN '{}'::jsonb
                 ELSE jsonb_build_object('correction',w.correction) END
       ELSE '{}'::jsonb END
    || CASE WHEN session_user IN (r.approver,r.lead,r.coordinator) THEN jsonb_build_object(
       'route',r.id,'domain',r.domain,'installation',r.installation,'due',w.due,
       'blocked',r.revoked IS NOT NULL OR statement_timestamp()>=least(w.deadline,r.expires),
       'approver',r.approver,'lead',r.lead,'coordinator',r.coordinator,'reviewer',r.reviewer,'verifier',r.verifier,
       'answer',w.answer,'digest',w.digest,
       'conversation',w.conversation,'pin',w.pin,'engine',w.engine,
       'piece',coalesce(w.piece,w.id),'seen',w.seen,
       'outcome',(SELECT o.outcome FROM work o WHERE o.id=coalesce(w.piece,w.id)),
       'assignments',(SELECT jsonb_agg(jsonb_build_object('id',x.id,'revision',x.revision,'phase',x.phase,
           'route',x.route_id,'recipient',q.reviewer,'seen',x.seen,'answer',x.answer,'digest',x.digest,
           'correction',x.correction,'deadline',x.deadline)
           ORDER BY (x.piece IS NOT NULL),(SELECT min(f.recorded) FROM event f WHERE f.work_id=x.id),x.id)
         FROM work x JOIN route q ON q.id=x.route_id
         WHERE w.piece IS NULL AND (x.id=w.id OR x.piece=w.id)),
       'approval',CASE WHEN session_user=r.approver AND statement_timestamp()<w.deadline THEN w.approval END,
       'history',(SELECT jsonb_agg(jsonb_build_object('revision',e.revision,'actor',e.actor,
         'command_id',e.command_id,'action',e.action,'reason',e.reason,'at',e.recorded,'occurred',e.occurred,'phase',e.phase,'route',e.route_id,
         'recipient',p.reviewer,'digest',e.digest)
         || CASE WHEN e.answer IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('answer',e.answer) END
         ORDER BY e.revision)
         FROM event e JOIN route p ON p.id=e.route_id WHERE e.work_id=w.id))
       ELSE '{}'::jsonb END
    FROM work w JOIN route r ON r.id=w.route_id
    WHERE w.id=wid AND (session_user=r.lead OR (
      r.revoked IS NULL AND statement_timestamp()<r.expires AND
      (session_user IN (r.coordinator,r.approver) OR (session_user=r.verifier AND w.phase='returned') OR
        (statement_timestamp()<w.deadline AND session_user=r.reviewer AND w.phase='claimed'))))
$$;
CREATE FUNCTION coordination.inbox_v1(after_id uuid DEFAULT NULL) RETURNS TABLE(
    id uuid, revision bigint, phase text, deadline timestamptz, blocked boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, coordination, pg_temp AS $$
    SELECT w.id,w.revision,w.phase,w.deadline,
           r.revoked IS NOT NULL OR statement_timestamp()>=least(r.expires,w.deadline)
    FROM work w JOIN route r ON r.id=w.route_id
    WHERE (after_id IS NULL OR w.id>after_id) AND w.phase NOT IN ('accepted','withdrawn')
      -- An answer left over after its piece was decided is history, not work waiting.
      AND NOT (w.phase='verified' AND EXISTS (SELECT FROM work o WHERE o.id=coalesce(w.piece,w.id) AND o.outcome IS NOT NULL))
      AND (session_user=r.lead OR (r.revoked IS NULL AND statement_timestamp()<r.expires
       AND ((session_user=r.verifier AND w.phase='returned') OR (statement_timestamp()<w.deadline AND
         ((session_user=r.approver AND w.phase='offered') OR (session_user=r.coordinator AND w.phase IN ('requested','assigned','offered'))
         OR (session_user=r.reviewer AND (w.phase='claimed' OR
           (w.phase='queued' AND w.due<=statement_timestamp()))))))))
    ORDER BY w.id LIMIT 100
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA coordination FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA coordination FROM PUBLIC;
