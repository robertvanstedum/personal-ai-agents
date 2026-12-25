-- Disposable database extension only. Record delivery evidence separately from
-- the answer. Missing evidence holds work but cannot authorize another run.
ALTER TABLE work_threads.review_cost ADD COLUMN delivery text
 CHECK (delivery IN ('saved','unsent'));

CREATE FUNCTION work_threads.pending_delivery_change(inst text,wid uuid,reopened bigint)
RETURNS TABLE(answer_no bigint,reviewer text,request_id uuid,delivery text,joined_no bigint,epoch bigint)
LANGUAGE sql STABLE SET search_path=pg_catalog,work_threads,pg_temp AS $$
 SELECT a.no,a.author,c.request_id,c.delivery,c.joined_no,c.epoch
 FROM review_cost c JOIN message a ON a.installation=c.installation AND a.work_id=c.work_id
 AND a.author=c.actor AND a.command_id=c.request_id AND a.kind='answer' AND a.reply_no=c.ask_no
 WHERE c.installation=inst AND c.work_id=wid AND c.started AND c.delivery IS DISTINCT FROM 'saved'
 AND a.no>coalesce(reopened,0)
 AND EXISTS (SELECT 1 FROM message n WHERE n.installation=inst AND n.work_id=wid
     AND n.no>a.no AND n.kind='note' AND owns(inst,wid,n.author))
 AND NOT EXISTS (SELECT 1 FROM message q WHERE q.installation=inst AND q.work_id=wid
     AND q.kind='ask' AND q.reply_no=a.no AND q.target=a.author)
$$;
REVOKE ALL ON FUNCTION work_threads.pending_delivery_change(text,uuid,bigint) FROM PUBLIC;

-- Keep the candidate's existing correction and cap rules intact.
ALTER FUNCTION work_threads.correction_pending(text,uuid,bigint) RENAME TO original_correction_pending;
CREATE FUNCTION work_threads.correction_pending(inst text,wid uuid,reopened bigint)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog,work_threads,pg_temp AS $$
 SELECT original_correction_pending(inst,wid,reopened) OR
 EXISTS(SELECT 1 FROM pending_delivery_change(inst,wid,reopened))
$$;
REVOKE ALL ON FUNCTION work_threads.correction_pending(text,uuid,bigint) FROM PUBLIC;

CREATE FUNCTION work_threads.correct_before_delivery(inst text,wid uuid,actor_id text,op uuid)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,work_threads,pg_temp AS $$
DECLARE w work%ROWTYPE; changed record; command uuid;
BEGIN
 IF may_act(inst,actor_id) IS DISTINCT FROM 'agent' THEN PERFORM fail('forbidden'); END IF;
 SELECT * INTO w FROM work WHERE installation=inst AND id=wid FOR UPDATE;
 IF NOT FOUND OR w.lead<>actor_id OR NOT is_member(inst,wid,actor_id) THEN PERFORM fail('forbidden'); END IF;
 IF w.state<>'open' THEN RETURN 'held'; END IF;
 SELECT * INTO changed FROM pending_delivery_change(inst,wid,w.reopened_no) p WHERE p.request_id=op;
 IF NOT FOUND THEN RETURN 'unchanged'; END IF;
 IF changed.delivery IS DISTINCT FROM 'unsent' OR changed.epoch<>w.cap_from OR NOT EXISTS (
   SELECT 1 FROM member m WHERE m.installation=inst AND m.work_id=wid AND m.participant=changed.reviewer
     AND m.from_no=changed.joined_no AND m.until_no IS NULL)
 OR EXISTS (SELECT 1 FROM message n WHERE n.installation=inst AND n.work_id=wid AND n.limited_to IS NOT NULL)
 THEN RETURN 'held'; END IF;
 command:=left(encode(sha256(convert_to('before-delivery:'||wid::text||':'||op::text,'UTF8')),'hex'),32)::uuid;
 PERFORM post_v1(inst,wid,actor_id,command,'ask',
    'Update answer #'||changed.answer_no||' using the later owner notes in this thread. Return a corrected report only.',
    changed.reviewer,changed.answer_no,NULL);
 RETURN 'requested';
END $$;
REVOKE ALL ON FUNCTION work_threads.correct_before_delivery(text,uuid,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION work_threads.correct_before_delivery(text,uuid,text,uuid) TO chief;
