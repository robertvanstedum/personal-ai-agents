"""Explicitly enabled Guildhall entry to the ordinary CoS coordination layer.

A trusted Records worker supplies authenticated event metadata, never a browser.
The durable ledger refuses reinference after uncertainty, including a restart.
Meeting sessions are separate from the private owner chat. CoS brings the
owner's private context and read tools only into a room whose members a verifier
confirmed from the authoritative Records snapshot: the owner and his partners, or
those and his approved workshop agents (core/room_scope.py). In the second, CoS
reads and proposes, and nothing is changed without the owner's yes to the card
(specs/mm13-candidate-1223.md section 11). Any other room, or one not verified, is
closed: no tools, no owner context.
"""
import hashlib
import hmac
import json
import logging
import sqlite3
from pathlib import Path
from uuid import UUID
from flask import Blueprint, jsonify, request
from core.meeting_care import without_credentials
from core.recent_talk import MeetingTalk, told
from domains.cos.files import FileRefused

_log = logging.getLogger('cos.guildhall')
HELD_BACK = ('This meeting changed while I was answering, so I kept my answer back: it may hold private records. '
             'Please ask me again.')


def validate(turn):
    if not isinstance(turn, dict): raise ValueError('Invalid turn')
    for key in ('id','room'):
        if str(UUID(turn[key])) != turn[key]: raise ValueError('Invalid identity')
    trigger=turn.get('trigger') or {}
    if (turn.get('addressee')!='cos' or trigger.get('actor')!='robert'
            or trigger.get('kind')!='message' or trigger.get('origin') is not None
            or not isinstance(trigger.get('text'),str) or not trigger['text'].strip()):
        raise ValueError('Authenticated owner message required')
    if 'origin' not in trigger: raise ValueError('Missing event provenance')
    if 'claim_id' in turn and not (isinstance(turn['claim_id'],str) and 0<len(turn['claim_id'])<=128):
        raise ValueError('Invalid claim')
    return turn


def admit_environment(environ, *, verifier):
    """Where Guildhall's CoS may run. Dev, as before. Production only with its own explicit identity and admission,
    and always with the Records verifier: a production meeting turn runs only when Records admits it."""
    environment = environ.get('COS_STORE_ENVIRONMENT')
    if environment == 'dev':
        return
    if environment != 'prod':
        raise RuntimeError('Guildhall CoS requires an explicit dev or prod environment')
    if environ.get('MINIMOI_ROLE') != 'production' or environ.get('MINIMOI_GUILDHALL_COS_PRODUCTION') != '1':
        raise RuntimeError('Guildhall CoS on production requires its explicit admission')
    if verifier is None:
        raise RuntimeError('Guildhall CoS on production requires the Records meeting verifier')


def install(app, *, token_file, data_dir, run_turn, is_ready=lambda: True, verify_members=None, stop_turn=None,
            verifier=None, room_proposal=None, approve_room=None, files=None):
    """``verify_members(turn)`` returns the room's members from Records, or None; never the request body's.
    ``verifier`` (F2 step 4, ``meeting_verifier.RecordsMeetingVerifier``) supersedes it: the turn runs only when
    Records admits it, with the owner's text from the snapshot, the meeting binding and a once-a-second watch."""
    token=Path(token_file).read_text().strip()
    if len(token)<32:raise ValueError('Guildhall service credential required')
    root=Path(data_dir);root.mkdir(parents=True,mode=0o700,exist_ok=True)
    dbpath=root/'turns.sqlite3'
    def db():return sqlite3.connect(dbpath,timeout=10)
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS turns(id TEXT PRIMARY KEY,digest TEXT NOT NULL,state TEXT NOT NULL,result TEXT)')
        c.execute('CREATE TABLE IF NOT EXISTS room_files(room TEXT NOT NULL,sha256 TEXT NOT NULL,file_id TEXT NOT NULL,PRIMARY KEY(room,sha256))')

    def meeting_files(value, facts):
        """Lane G (#681 D): the files shared in this meeting, saved once per room into the CoS inbox
        (hash-checked twice), as DATA lines for this turn. Returns '' when there are none or files are off."""
        transcript = facts['context'].get('transcript') or []
        if files is None or verifier is None or not hasattr(verifier, 'document'):
            return ('[Platform: meeting files are not configured here; say so if asked.]'
                    if any(isinstance(row, dict) and row.get('file') for row in transcript) else '')
        seen, ids, missing = set(), [], 0
        for row in transcript:
            f = row.get('file') if isinstance(row, dict) else None
            if not isinstance(f, dict) or not f.get('id') or f['id'] in seen:
                continue
            seen.add(f['id'])
            with db() as c:
                kept = c.execute('SELECT file_id FROM room_files WHERE room=? AND sha256=?', (value['room'], f.get('sha256'))).fetchone()
            if kept:
                try:
                    files.read_upload(kept[0], expected_sha256=f.get('sha256'))
                except FileRefused:
                    pass  # Re-fetch through this live claim; never offer a missing or changed cached copy.
                else:
                    ids.append(kept[0]); continue
            got = verifier.document(value['id'], facts['claim_id'], f['id'])
            if got is None or got[2] != f.get('sha256'):
                missing += 1; continue
            try:
                meta = files.save_upload(got[0], got[1])
                files.read_upload(meta['file_id'], expected_sha256=f.get('sha256'))
            except (FileRefused, OSError):                 # e.g. empty, or over CoS's own upload limit: say so, keep the turn
                missing += 1; continue
            with db() as c:
                c.execute('INSERT INTO room_files VALUES(?,?,?) ON CONFLICT(room,sha256) DO UPDATE SET file_id=excluded.file_id', (value['room'], got[2], meta['file_id']))
            ids.append(meta['file_id'])
        ids = ids[-5:]
        text = ''
        if ids:
            text, ids, lost = files.compose_available_turn('', ids)
            missing += lost
            text = text.replace(
                '[Platform: Robert sent the attached file(s) without a message.]', '').replace(
                'files Robert attached to this message', 'files shared in this meeting (file ids for initiative_attach: '
                + ', '.join(ids) + ')').strip()
        if missing:
            text += f"\n[Platform: {missing} file(s) shared in this meeting could not be copied for you; say so if asked.]"
        return text
    dbpath.chmod(0o600)
    bp=Blueprint('cos_guildhall',__name__)
    @bp.before_request
    def authorize():
        supplied=request.headers.get('Authorization','')
        if not hmac.compare_digest(supplied,'Bearer '+token):return jsonify(error='Unauthorized'),401
    @bp.get('/internal/guildhall/ready')
    def ready():
        available=bool(is_ready())
        return jsonify(ready=available), 200 if available else 503
    @bp.post('/internal/guildhall/turns/<turn_id>/stop')
    def stop(turn_id):
        # F2 D9: the rooms worker's Stop, with this blueprint's guildhall service token (never in an agent
        # container). Revokes the turn's tool binding at once; a Stop before the binding exists applies when it is
        # written. Never claims the agent stopped.
        try:
            if str(UUID(turn_id)) != turn_id: raise ValueError
        except ValueError:
            return jsonify(error='Invalid turn'),400
        if stop_turn is None:
            return jsonify(state='not_bound'),202
        stop_turn(turn_id,'meeting_stop')
        return jsonify(state='tools_revoked'),202
    @bp.post('/internal/guildhall/said')
    def said():
        # Slice 12: his next chat with CoS knows what was said in his meetings, short replies included (core/recent_talk). The
        # worker read it in Records after the reply; Records confirms here that this claim's reply was posted.
        if request.content_length is None or request.content_length>1_000_000:return jsonify(error='Too large'),413
        try:body=told(request.get_json(silent=True))
        except ValueError:return jsonify(error='Invalid meeting messages'),400
        try:
            posted=verifier.posted(body['turn_id'],body['claim_id']) if verifier is not None else False
            if not posted:return jsonify(error='No posted reply confirmed'),503 if posted is None else 409
            return jsonify(kept=MeetingTalk(root).keep(body))
        except (OSError,ValueError) as exc:
            _log.warning('a meeting was not kept for his chats: %s',type(exc).__name__)
            return jsonify(error='Not kept'),503
    @bp.post('/internal/guildhall/turn')
    def turn():
        if request.content_length is None or request.content_length>256_000:return jsonify(error='Turn too large'),413
        try:
            value=validate(request.get_json(silent=True))
            # The claim changes when Records re-issues a claim for the same turn; the turn's identity does not.
            encoded=json.dumps({k:v for k,v in value.items() if k!='claim_id'},sort_keys=True,separators=(',',':'))
            digest=hashlib.sha256(encoded.encode()).hexdigest()
        except (ValueError,KeyError,TypeError,AttributeError):
            _log.warning('guildhall cos turn refused: invalid body')
            return jsonify(error='Invalid authenticated meeting turn'),400
        facts=None
        if verifier is not None:
            with db() as c:
                old=c.execute('SELECT digest,state,result FROM turns WHERE id=?',(value['id'],)).fetchone()
            if old is None:
                # Records decides before anything is recorded here: a refused turn leaves no uncertain row.
                facts=verifier.admit(value)
                if facts is None:
                    # No row is written for a refused turn, so this line is the only trace of it.
                    _log.warning('guildhall cos turn %s refused: Records did not admit it',value['id'])
                    return jsonify(error='Records did not admit this meeting turn'),409
                if facts['trigger_text']!=value['trigger']['text']:
                    return jsonify(error='Turn text does not match the Records snapshot'),409
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            old=c.execute('SELECT digest,state,result FROM turns WHERE id=?',(value['id'],)).fetchone()
            if old:
                if old[0]!=digest:return jsonify(error='Turn identity conflict'),409
                if old[1]=='done':return jsonify(json.loads(old[2]))
                return jsonify(error='Turn outcome needs reconciliation; no retry was started'),409
            c.execute('INSERT INTO turns VALUES(?,?,?,NULL)',(value['id'],digest,'started'))
        # Other members' attributed speech stays quoted context. Only the
        # authenticated owner trigger below is the current request.
        context=(facts['context'] if facts is not None
                 else {k:value.get(k) for k in ('room','brief','transcript','coverage')})
        prompt=json.dumps(context,ensure_ascii=False)
        binding=None
        try:
            from core.room_scope import CLOSED, OWNER_PRIVATE, WORKSHOP, meeting_scope
            admitted=(facts.get('scope') or meeting_scope(facts['members'])) if facts is not None else None
            ra=(facts or {}).get('room_approval')
            if ra is not None and approve_room is not None and admitted in (OWNER_PRIVATE,WORKSHOP):
                # Robert's exact yes/no for a card CoS published here (Records routed it by its registry). The portal
                # confirms it against the stored digest; no model call is made.
                decision=approve_room(value['room'],value['id'],ra)
                answer={'text':decision['receipt'],'turn_id':value['id'],'room':value['room'],
                        'room_decision':{'code':ra['code'],'state':decision['state'],'receipt':decision['receipt']}}
                with db() as c:c.execute('UPDATE turns SET state=?,result=? WHERE id=?',('done',json.dumps(answer),value['id']))
                return jsonify(answer)
            if value['trigger']['text'].strip() == '/new':
                from types import SimpleNamespace
                result=SimpleNamespace(reply='Each Guildhall turn has its own CoS session. Start a new meeting for a fresh shared conversation; your private CoS chat is unchanged.')
            else:
                if facts is not None:
                    scope=admitted
                    binding=facts['binding'] if scope!=CLOSED else None
                    if scope==WORKSHOP:binding=dict(binding,read_only=True)
                    text=facts['trigger_text']
                else:
                    members=verify_members(value) if verify_members is not None else None
                    scope,binding,text=meeting_scope(members),None,value['trigger']['text']
                stop_watch=(verifier.watch(value['id'],facts['claim_id'],facts['room_generation'],
                                           (lambda turn,reason:stop_turn(turn,reason)) if stop_turn
                                           else (lambda turn,reason:None), scope)
                            if facts is not None and binding is not None else (lambda:None))
                try:
                    if room_proposal is not None:room_proposal(value['room'])   # drop any card left by an earlier failed turn
                    if binding is not None and facts is not None:
                        shared=meeting_files(value,facts)
                        if shared:text=text+'\n\n'+shared
                    result=run_turn(text,meeting_context=prompt,channel='guildhall',conversation_id='guildhall:'+value['room']+':'+value['id'],request_id=value['id'],turn_id=value['id'],meeting_scope=scope,binding=binding)
                finally:
                    stop_watch()
            # An answer made with the owner's records goes only into the room it was made for. MC's bridge holds its own back too.
            held=binding is not None and facts is not None and not verifier.still_admitted(value['id'],facts['claim_id'],facts['room_generation'],admitted)
            reply=without_credentials(result.reply,prompt,value['trigger']['text']) if isinstance(result.reply,str) else result.reply
            answer={'text':HELD_BACK if held else reply,'turn_id':value['id'],'room':value['room']}
            if not isinstance(answer['text'],str) or not answer['text'].strip():raise ValueError('Empty reply')
            # Lane G: a proposal this owner-private turn made goes to Records as a platform card (the stored task terms,
            # with the digest Robert's room "yes" must match). Kept with the result, so a replay returns the same card.
            card=room_proposal(value['room']) if room_proposal is not None and facts is not None and admitted in (OWNER_PRIVATE,WORKSHOP) and binding is not None and not held else None
            if card is not None:answer['room_proposal']=card
            with db() as c:c.execute('UPDATE turns SET state=?,result=? WHERE id=?',('done',json.dumps(answer),value['id']))
            return jsonify(answer)
        except Exception as exc:
            # Never expose provider errors or retry a possibly action-bearing turn. The log names only the exception
            # class and where it was raised (no message text, which can carry provider or file content): staging B3,
            # 26 Nov, failed before any model call and left nothing to diagnose from.
            import traceback
            last=traceback.extract_tb(exc.__traceback__)[-1:] or [None]
            where=f'{Path(last[0].filename).name}:{last[0].lineno}:{last[0].name}' if last[0] else 'unknown'
            _log.warning('guildhall cos turn %s uncertain: %s at %s', value['id'], type(exc).__name__, where)
            with db() as c:c.execute('UPDATE turns SET state=? WHERE id=?',('uncertain',value['id']))
            return jsonify(error='CoS outcome uncertain; no automatic retry'),502
    app.register_blueprint(bp)
