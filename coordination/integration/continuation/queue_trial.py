"""Two Dev-only synthetic MC turns. No third turn and no automatic retry after uncertainty."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

if Path.cwd() != Path('/opt/minimoi-staging') or sys.flags.optimize or sys.argv[1:] != ['--synthetic-owner']:
    raise SystemExit('Run only on Dev from the staging directory with --synthetic-owner')
release = json.loads(Path('release-status/coordination-43.json').read_bytes())
assert release['environment'] == 'staging' and release['state'] == 'verified'
assert re.fullmatch('[a-f0-9]{40}', release['commit'])
BASE = '/guild-next/api/v1/'
TURN = BASE + 'mc/turns'
csrf = cookie = ''


def uid():
    return str(uuid4())


def hit(path, body=None, *, login=None, allowed=(200, 201, 202)):
    global cookie
    headers = {'Host': 'dev.minimoi.ai', 'Origin': 'https://dev.minimoi.ai',
               'X-Record-Mode': 'on_record', 'Content-Type': 'application/json'}
    if login:
        headers['X-MiniMoi-UAT-Token'] = login
    else:
        headers.update({'Cookie': cookie, 'X-CSRF-Token': csrf})
    conn = http.client.HTTPConnection('127.0.0.1', 5001, timeout=145 if body is not None else 12)
    try:
        conn.request('POST' if body is not None else 'GET', path,
                     json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        raw = response.read()
        if response.status not in allowed:
            raise RuntimeError(f'{path.split("?")[0]} HTTP {response.status}. Hold and reconcile from ledger.')
        if response.getheader('Set-Cookie'):
            cookie = response.getheader('Set-Cookie').split(';')[0]
        return json.loads(raw) if path != '/logout' else None
    finally:
        conn.close()


def ledger():
    state = hit(TURN + '/ledger')
    assert not state['pause'], 'Owner ledger paused. Do not continue automatically.'
    return state


def notes():
    return hit(BASE + 'notes?conversation=' + cid)['notes']


def save(i):
    prompt = 'Synthetic queue test. No tools, delegation, actions or follow-up. ' + (
        'Begin with ' + tags[i] + ' then give three short sentences explaining FIFO. Under 45 words.'
        if i == 0 else 'Reply with only ' + tags[i] + '.')
    hit(BASE + 'notes', dict(request_id=ids[i], conversation_id=cid, text=prompt))


def rows(state):
    return [r for r in state['recent'] if r['conversation_id'] == cid and r['note_request_id'] in ids]


def reply(body):
    assert body['status'] == 'answered'
    return body['reply_note']['id']


token = subprocess.check_output(['aws','ssm','get-parameter','--name','/minimoi/staging/uat_signin_token',
                                '--with-decryption','--query','Parameter.Value','--output','text']).decode().strip()
assert hit('/uat/sign-in', {}, login=token)['uat']
try:
    csrf = hit(BASE + 'session')['csrf_token']
    start = ledger()
    assert not start['running'] and not start['queued'], 'Owner busy. No test started.'
    cid = hit(BASE + 'conversations', dict(request_id=uid()))['conversation']['id']
    ids = [uid(), uid()]
    tags = ['MC' + uid()[:8] for _ in ids]
    turns = [dict(request_id=uid(), conversation_id=cid, note_request_id=note, attachment_ids=[]) for note in ids]
    print('Dev', release['commit'], 'chat', cid, 'notes', *ids, 'turns', *(t['request_id'] for t in turns), flush=True)
    save(0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(hit, TURN, turns[0])
        for _ in range(40):
            active = ledger()['running']
            if active or first.done():
                break
            time.sleep(.1)
        assert active and active['conversation_id'] == cid and active['note_request_id'] == ids[0], 'No observed live first turn'
        save(1)
        second = dict(turns[1], queue=True)
        ack = hit(TURN, second, allowed=(202,))
        lid = ack['ledger_id']
        print('Ledger IDs', active['id'], lid, flush=True)
        assert ack['status'] == 'queued' and not ack['paused'] and ack['position'] == 1
        pending = ledger()
        overlapped = (pending['running'] or {}).get('id') == active['id']
        assert [r['id'] for r in pending['queued']] == [lid]
        assert pending['queued'][0]['request_id'] == second['request_id']
        recovered = hit(TURN, second, allowed=(202,))
        assert recovered['ledger_id'] == lid and recovered['position'] == 1
        first_reply = reply(first.result())
    # Reopen through a fresh session read and new connections. Never release an unrelated queue head.
    csrf = hit(BASE + 'session')['csrf_token']
    waiting = ledger()
    assert not waiting['running'] and [r['id'] for r in waiting['queued']] == [lid]
    assert [(r['id'],r['state']) for r in rows(waiting)] == [(lid,'queued'),(active['id'],'answered')]
    before = notes()
    assert all(sum(n['request_id']==key for n in before)==1 for key in ids)
    assert sum(n['id']==first_reply for n in before)==1
    path = TURN + '/queue/' + str(lid) + '/dispatch'
    second_reply = reply(hit(path, {'stream':False}))
    settled = ledger()
    entries = rows(settled)
    assert [(r['id'],r['state'],r['outcome']['reply_note_id']) for r in entries] == [
        (lid, 'answered', second_reply), (active['id'], 'answered', first_reply)]
    assert first_reply < second_reply and not any(r['id']==lid for r in settled['queued'])
    # This is a duplicate admission probe only after the terminal state was confirmed.
    assert hit(path, {'stream':False}, allowed=(409,))['error'] == 'not_queued'
    assert rows(ledger()) == entries
    after = notes()
    for rid, marker in zip([first_reply, second_reply], tags):
        [answer] = [n for n in after if n['id']==rid]
        assert marker.lower() in answer['text'].lower(), 'Reply marker mismatch'
        assert sum(n['request_id']==answer['request_id'] for n in after)==1
    assert overlapped, 'Ordering passed, but first finished too quickly to establish overlap'
    print('PASS overlapping owner turns, durable queue replay, FIFO and duplicate refusal. Replies',first_reply,second_reply)
finally:
    hit('/logout', allowed=(200,302))
