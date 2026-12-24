-- Work threads, step 15 (specs/mm13-path2.md section 8): career is an ordinary work thread (the owner, 24 December 2026).
-- open_v1 as before, without its refusal of the career domain. The owner's standing career rules are added by the portal to
-- every request on such a thread (core/career_rules.py). No table changes. Safe to run again.

CREATE OR REPLACE FUNCTION work_threads.open_v1(inst text, actor text, cid uuid, skind text, skey text, ttl text, dom text,
                                     leader text, txt text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, work_threads, pg_temp AS $$
DECLARE wid uuid; ref text; hash text; again jsonb; old record;
BEGIN
  IF may_act(inst, actor) <> 'person' THEN PERFORM fail('forbidden'); END IF;
  PERFORM may_act(inst, leader);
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
