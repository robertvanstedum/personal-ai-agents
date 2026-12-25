-- Work threads, step 17 (specs/mm13-path2.md section 12): the owner marks a thread that exists as a career thread, or takes
-- the mark off. The mark is the work's domain, which the career rules already follow (core/career_rules.py, section 8.1); a
-- thread opened as career gets it from open_v1. One new function, no table changes. Safe to run again.
-- To roll back: go back to the earlier portal, which never calls this, then
--   DROP FUNCTION work_threads.mark_career_v1(text,uuid,text,uuid,boolean);
-- Threads already marked keep their domain, so their requests keep the career rules. Nothing else has to be undone.

-- Only the person who owns the work, never its lead, an agent or a program. A stopped work can be marked; a concluded one
-- takes nothing more. The change is a dated line of the record in the owner's name. A mark that is already as asked adds
-- nothing. Requests already sent are not touched. A work of any other domain is refused, so that domain is never lost.
-- It does not know what the owner said: the caller must have read it in his own kept words.
CREATE OR REPLACE FUNCTION work_threads.mark_career_v1(inst text, wid uuid, actor text, cid uuid, career boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE hash text; again jsonb; w work%ROWTYPE; n bigint; becomes text := CASE WHEN career THEN 'career' ELSE 'platform' END;
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  IF career IS NULL THEN PERFORM fail('invalid'); END IF;
  hash := encode(sha256(convert_to(jsonb_build_array('mark_career', wid, career)::text, 'UTF8')), 'hex');
  SELECT * INTO w FROM work x WHERE x.installation = inst AND x.id = wid FOR UPDATE;
  IF NOT FOUND OR NOT is_member(inst, wid, actor) THEN PERFORM fail('not_found'); END IF;
  again := replay(inst, actor, cid, hash);
  IF again IS NOT NULL THEN RETURN again; END IF;
  IF NOT EXISTS (SELECT 1 FROM member m WHERE m.installation = inst AND m.work_id = wid AND m.participant = actor
                 AND m.role = 'owner' AND m.until_no IS NULL) THEN PERFORM fail('forbidden'); END IF;
  IF w.state = 'concluded' THEN PERFORM fail('closed'); END IF;
  IF w.domain NOT IN ('platform', 'career') THEN PERFORM fail('invalid'); END IF;
  IF w.domain = becomes THEN
    RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', NULL, 'created', false); END IF;
  n := append(inst, wid, actor, 'system', actor || CASE WHEN career
         THEN ' marked this as a career thread. The standing career rules go with every request sent from here on'
         ELSE ' took the career mark off. Requests sent from here on go without the career rules; those already sent keep them' END,
              NULL, NULL, cid, hash);
  UPDATE work SET domain = becomes WHERE installation = inst AND id = wid;
  RETURN jsonb_build_object('work', wid, 'ref', w.short_ref, 'no', n, 'created', true);
END $$;

REVOKE ALL ON FUNCTION work_threads.mark_career_v1(text,uuid,text,uuid,boolean) FROM PUBLIC;

DO $$
DECLARE who name;
BEGIN
  FOR who IN SELECT DISTINCT a.login FROM work_threads.acts_for a LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION work_threads.mark_career_v1(text,uuid,text,uuid,boolean) TO %I', who);
  END LOOP;
END $$;
