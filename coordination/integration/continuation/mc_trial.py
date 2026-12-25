"""Two Dev-only synthetic MC turns. No third turn and no automatic retry after uncertainty."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import threading
ready=threading.Event()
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
        if path.endswith('/stream') and response.status==200:
            first_line=response.readline()
            assert json.loads(first_line)['t']=='ack'
            ready.set()
            raw=first_line+response.read()
        else:
            raw=response.read()
        if response.status not in allowed:
            raise RuntimeError(f'{path.split("?")[0]} HTTP {response.status}. Hold and reconcile from ledger.')
        if response.getheader('Set-Cookie'):
            cookie = response.getheader('Set-Cookie').split(';')[0]
        if path.endswith('/stream'):
            return [json.loads(line) for line in raw.splitlines() if line.strip()]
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
        'Begin with ' + tags[i] + ' then give five tips explaining FIFO. Under 100 words.'
        if i == 0 else 'Drop FIFO and start with ' + tags[i] + '.')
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
        first = pool.submit(hit, TURN+'/stream', turns[0])
        for _ in range(40):
            active = ledger()['running']
            if active or first.done():
                break
            time.sleep(.1)
        assert active and active['conversation_id'] == cid and active['note_request_id'] == ids[0], 'No observed live first turn'
        save(1)
        assert ready.wait(12)
        time.sleep(1.5)
        second = dict(turns[1], queue=True, send_now=True)
        ack = hit(TURN, second, allowed=(202,))
        lid = ack['ledger_id']
        print('Ledger IDs', active['id'], lid, flush=True)
        assert ack['status'] == 'queued' and not ack['paused'] and ack['position'] == 1
        print(ack.get('message'), flush=True)
        events=first.result()
        print('Stop acknowledged',events[-1].get('stop_acknowledged'),flush=True)
    csrf=hit(BASE+'session')['csrf_token']
    for _ in range(60):
        waiting=ledger()
        if not waiting['running']:
            break
        time.sleep(.2)
    assert not waiting['running'] and [r['id'] for r in waiting['queued']]==[lid]
    path=TURN+'/queue/'+str(lid)+'/dispatch'
    second_reply=reply(hit(path, {'stream':False}))
    settled=rows(ledger())
    print([(r['id'],r['state']) for r in settled],flush=True)
    assert len(settled)==2 and settled[0]['id']==lid and settled[0]['state']=='answered'
    [answer]=[n for n in notes() if n['id']==second_reply]
    assert tags[1].lower() in answer['text'].lower()
    assert hit(path, {'stream':False}, allowed=(409,))['error']=='not_queued'
    print('PASS MC priority answer, duplicate dispatch refused',second_reply)
    assert settled[1]['state']=='cancelled' and events[-1].get('stopped_note'), 'Priority verified without interrupted text'
    print('PASS MC interruption preserved')
finally:
    hit('/logout',allowed=(200,302))
