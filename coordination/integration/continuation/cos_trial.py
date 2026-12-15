"""CoS staging steering trial with two synthetic owner turns."""
import subprocess as sp, json, http.client, uuid, re

def uid():
    return str(uuid.uuid4())
from pathlib import Path
import sys
if Path.cwd() != Path('/opt/minimoi-staging') or sys.flags.optimize or sys.argv[1:] != ['--synthetic-owner']:
    raise SystemExit('Run only on Dev from the staging directory with --synthetic-owner')
release = json.loads(Path('release-status/coordination-43.json').read_bytes())
assert release['environment'] == 'staging' and release['state'] == 'verified'
expected = release['commit']
assert re.fullmatch('[a-f0-9]{40}', expected)
token = sp.check_output(['aws', 'ssm', 'get-parameter', '--name', '/minimoi/staging/uat_signin_token', '--with-decryption', '--query', 'Parameter.Value', '--output', 'text']).decode().strip()
cookie = csrf = ''

def hit(path, body=None, raw=False, login=False):
    global cookie
    h = {'Host': 'dev.minimoi.ai', 'Origin': 'https://dev.minimoi.ai', 'X-Record-Mode': 'on_record', 'Content-Type': 'application/json'}
    if login:
        h['X-MiniMoi-UAT-Token'] = token
    elif cookie:
        h.update({'Cookie': cookie, 'X-CSRF-Token': csrf})
    if isinstance(body, bytes):
        h['Content-Type'] = 'multipart/form-data; boundary=Boundary43'
        h['Idempotency-Key'] = uid()
    conn = http.client.HTTPConnection('127.0.0.1', 5001, timeout=135)
    conn.request('POST' if body is not None else 'GET', path, None if body is None else body if isinstance(body, bytes) else json.dumps(body), h)
    r = conn.getresponse()
    if r.getheader('Set-Cookie'):
        cookie = r.getheader('Set-Cookie').split(';')[0]
    data = r.read()
    conn.close()
    print(path.split('?')[0][:55], r.status, flush=True)
    if r.status not in (200, 201, 202, 302):
        raise RuntimeError('refused')
    return data if raw else json.loads(data)
assert hit('/uat/sign-in', {}, login=True)['uat']
cos = '/app/cos/ui/'
try:
    html = hit(cos + 'confer', raw=True).decode()
    csrf = re.search('content="([^"]+)"', re.search('<meta [^>]*name="minimoi-csrf-token"[^>]*>', html)[0])[1]
    import time
    assert 'btn-send-now' in html
    cid = hit(cos+'history/conversations', {'title':'UAT • Steering '+uid()[:6]})['conversation_id']
    a,b = uid(),uid()
    target = 't-'+a.replace('-','')
    marker = 'COS'+uid()[:8]
    print(expected, cid, target, b, flush=True)
    def send(r, text, **extra):
        return hit(cos+'send', dict(conversation_id=cid, request_id=r, text=text, channel='html_text',
                                    attachments=[], background=True, **extra))['turn']
    def read():
        return {t['turn_id']: t for t in hit(cos+'history/conversations/'+cid+'/turns?limit=50')['items']}
    send(a,'Synthetic test, no tools or actions. Give six short tips for planning a walk.')
    for _ in range(20):
        if read().get(target,{}).get('status')=='pending':
            break
        time.sleep(.15)
    else:
        raise RuntimeError('no active typed turn')
    time.sleep(.4)
    turn=send(b,'Drop the walk. No tools or actions. Start your answer with '+marker+' and say what was left unfinished in one sentence.',send_now=True,interrupt_turn=target)
    for _ in range(90):
        time.sleep(1.5)
        result=hit(cos+'turn/'+turn)
        if result.get('state')!='running':
            break
    end=read()
    print([(t['status'],t.get('failure_code')) for t in end.values()])
    assert len(end)==2 and end[target].get('failure_code')=='owner_stop'
    assert marker.lower() in end['t-'+b.replace('-','')]['reply_text'].lower()
    print('PASS CoS stopped, corrected answer in same chat')
finally:
    hit('/logout',raw=True)
