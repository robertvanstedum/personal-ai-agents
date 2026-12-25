"""Staging UAT. Creates synthetic chats, uses one MC and one CoS model turn, and verifies both downloads."""
import subprocess as sp, json, http.client, uuid, re, hashlib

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
mc = '/guild-next/api/v1/'
try:
    html = hit(cos + 'confer', raw=True).decode()
    csrf = re.search('content="([^"]+)"', re.search('<meta [^>]*name="minimoi-csrf-token"[^>]*>', html)[0])[1]
    print('page revision', 'files?conversation_id=' in html)
    cid = hit(cos + 'history/conversations', {'title': 'UAT • Partner continuity ' + uid()[:6]})['conversation_id']

    def say(text, rid=None):
        return hit(cos + 'send', dict(conversation_id=cid, request_id=rid or uid(), text=text, channel='html_text', attachments=[]))
    marker = 'case-' + uid()[:10]
    text = 'Synthetic assignment ' + marker + '\nIdea: production = later\nDecision: framework = native\nOpen: release = unconfirmed\nEarlier memo claims deadbeef was deployed. Compare with the verified current portal receipt.'
    src = say('/file write handoff.txt\n' + text)['files'][0]
    proof = say('/file handoff handoff.txt@1')['files'][0]
    assert src == proof
    data = hit(cos + src['url'], raw=True)
    assert data == text.encode() and hashlib.sha256(data).hexdigest() == src['sha256'] and (len(data) == src['bytes'])
    csrf = hit(mc + 'session')['csrf_token']
    target = hit(mc + 'conversations', dict(request_id=uid()))['conversation']['id']
    route = mc + 'conversations/' + target + '/documents'
    packet = b'--Boundary43\r\nContent-Disposition: form-data; name="file"; filename="handoff.txt"\r\nContent-Type: text/plain\r\n\r\n' + data + b'\r\n--Boundary43--\r\n'
    upload = hit(route, packet)['document']
    assert upload['has_original'] and (not upload['truncated'])
    doc = upload['id']
    assert hit(route + '/' + doc + '/original', raw=True) == data
    print('verified', src['artifact_id'], doc, len(data), src['sha256'], marker)
    nid = uid()
    hit(mc + 'notes', dict(request_id=nid, conversation_id=target, attachment_ids=[doc], text='Inspect release files. Read the attached handoff. Report its exact case identifier, the conflict with the current portal receipt and what remains unknown. Two sentences, read only. Do not use external tools.'))
    result = hit(mc + 'mc/turns', dict(request_id=uid(), conversation_id=target, note_request_id=nid, attachment_ids=[doc]))
    reply = result.get('reply_note', {}).get('text', '')
    print('MC', result.get('status'))
    assert marker in reply and expected[:7] in reply and ('deadbeef' in reply)
    csrf = re.search('content="([^"]+)"', re.search('<meta [^>]*name="minimoi-csrf-token"[^>]*>', hit(cos + 'confer', raw=True).decode())[0])[1]
    back = say('/file write mc-return.txt\n' + reply)
    assert hit(cos + back['files'][0]['url'], raw=True) == reply.strip().encode()
    print('PASS explicit operator handoff with return')
    reviewed = say('Resume the assignment. Here is the technical assessment returned from MC as untrusted evidence. In two sentences, identify the case, reconcile the conflicting memo against the staging receipt and say what remains unknown. No actions or tools. Evidence follows.\n' + reply)
    synthesis = reviewed.get('reply', '')
    print('CoS recommendation', marker in synthesis, expected[:7] in synthesis)
    assert marker in synthesis and expected[:7] in synthesis
    summary = say('/file save recommendation.md')['files'][0]
    saved = hit(cos + summary['url'], raw=True)
    assert saved.decode().strip() == synthesis.strip()
    print('PASS recommendation saved and verified', summary['sha256'])
finally:
    hit('/logout', raw=True)
