"""SA39 MiniMoi API binding. Staging uses the marked UAT session. Production uses the restricted worker door."""
import os, requests, uuid, time, re, json
from html.parser import HTMLParser
from pathlib import Path
from core.assurance_host import PRODUCTION_BASE, STAGING_BASE, host_kind
BASE='https://dev.minimoi.ai'
MC='/guild-next/api/v1'
COS='/app/cos/ui'
def uid():return uuid.uuid4().hex
class Meta(HTMLParser):
    token=None
    def handle_starttag(self,tag,attrs):
        d=dict(attrs)
        if tag=='meta' and d.get('name')=='minimoi-csrf-token':self.token=d.get('content')

class Transport:
    """One bounded run with two conversations. Sign-in material stays in process."""
    def __init__(self):
        kind=host_kind() or ('staging' if os.getenv('MINIMOI_ENV') in (None, '', 'staging') else None)
        if kind not in ('staging', 'production'):
            raise RuntimeError('assurance host disabled')
        self.kind=kind
        self.base=STAGING_BASE if kind=='staging' else PRODUCTION_BASE
        self.session=requests.Session()
        self.session.trust_env=False
        self.session.headers.update({'Origin':self.base})
        if kind=='staging':
            secret=Path("/run/uat_token").read_text().strip()
            if not secret:raise RuntimeError('missing staging test identity')
            auth=self.session.post(self.base+'/uat/sign-in',headers={'X-MiniMoi-UAT-Token':secret},data='',timeout=20,allow_redirects=False)
            if auth.status_code!=200 or auth.json().get('uat') is not True:raise RuntimeError('staging sign-in refused '+str(auth.status_code))
        else:
            if Path("/run/uat_token").is_file() or Path("/run/assurance_owner").is_file():
                raise RuntimeError('production refuses the staging test identity and any owner identity file')
            secret=Path("/run/assurance_token").read_text().strip()
            if not secret:raise RuntimeError('missing production worker identity')
            auth=self.session.post(self.base+'/assurance/sign-in',headers={'X-MiniMoi-Assurance-Token':secret},data='',timeout=20,allow_redirects=False)
            secret=None
            body=auth.json() if auth.headers.get('content-type','').startswith('application/json') else {}
            if auth.status_code!=200 or body.get('uat') is not True or body.get('tier')!='assurance':
                raise RuntimeError('production sign-in refused '+str(auth.status_code))
        self.run=uid()
        self.csrf={}
        self.csrf[MC]=self.call(MC,'/session')['csrf_token']
        tag=Meta()
        tag.feed(self.call(COS,'/confer',html=True))
        if not tag.token: raise RuntimeError('missing CoS csrf')
        self.csrf[COS]=tag.token
        self.device=str(uuid.uuid4())
        self.ids={}
        self.seen={}
    def call(self,service,path,data=None,html=False):
        headers={} if data is None else {'X-CSRF-Token':self.csrf[service],'X-Record-Mode':'on_record'}
        join='&' if '?' in path else '?'
        bound=path if path.endswith('/session') or path=='/session' else path+join+'assurance_run='+self.run
        r=self.session.request('GET' if data is None else 'POST',self.base+service+bound,json=data,headers=headers,timeout=(10,210),allow_redirects=False)
        if r.status_code not in (200,201,202):
            raise RuntimeError(f'{service}{path.split("?")[0]} refused HTTP {r.status_code}')
        return r.text if html else r.json()
class Trial(Transport):
    """Use real application message IDs and verify replies independently through history."""
    base_url=BASE
    @property
    def origin(self):
        return getattr(self, 'base', BASE)
    def __init__(self,folder):
        super().__init__()
        self.folder=Path(folder)
        self.steps={"MC":0,"CoS":0}
    def ask(self,role,prompt,conversation_id):
        """Only the three frozen prompts in order may leave this host."""
        from .standing import PROMPTS
        step=self.steps.get(role,len(PROMPTS))
        if step>=len(PROMPTS) or prompt!=PROMPTS[step] or conversation_id!=self.ids.get(role):
            raise ValueError("wrong trial step")
        self.steps[role]+=1
        raw=self._send_verified(role,prompt,conversation_id)
        return self.read(role,raw['conversation_id'],raw['turn_id'])

    def _send_verified(self,role,prompt,conversation_id):
        """Send once after the scenario has checked its prompt and destination."""
        first=conversation_id is None
        mc=role=='MC'
        start=time.monotonic()
        key='uat'+uid()[:24]
        if first:
            if mc:
                conv=self.call(MC,'/conversations',{'idempotency_key':key,'record_mode':'on_record'})['conversation']
                cid=conv['id']
                # MC public() omits the flag. New chats inherit the verified staging session.
                if not re.fullmatch('c-[0-9a-f]{12}',cid):raise ValueError('bad MC id')
            else:
                title='uat-'+key+' SA39-D1'
                conv=self.call(COS,'/history/conversations',{'title': title})
                cid=conv['conversation_id']
                marked = conv.get('uat') is True
                if not marked:
                    raise ValueError('CoS not marked')
                if not re.fullmatch('cosc-[0-9a-f]{12,32}',cid):raise ValueError('CoS not marked')
            self.ids[role]=cid
        cid=self.ids[role]
        entry=self.folder/('send-'+key+'.json')
        request=str(uuid.uuid4())
        entry.write_text(json.dumps(dict(role=role,cid=cid,key=key,request=request,first=first)))

        if mc:
            base=dict(record_mode='on_record',conversation_id=cid)
            saved=self.call(MC,'/notes',dict(base,request_id=key,text=prompt))['note']
            if saved['text']!=prompt:raise ValueError('note mismatch')
            body=self.call(MC,'/mc/turns',dict(base,note_request_id=saved['request_id'],request_id=request.replace('-','')))
            if body.get('status')!='answered':raise ValueError('MC '+str(body.get('status')))
            note=body['reply_note']
            tid=body['turn_id']
            reply=note['text']
            ref=note['id']
        else:
            body=self.call(COS,'/send',dict(text=prompt,channel='html_text',conversation_id=cid,device=self.device,request_id=request,attachments=[],background=True))
            handle=body.get('turn')
            if handle:
                if not re.fullmatch('[a-zA-Z0-9_-]+',handle):raise ValueError('bad handle')
                while time.monotonic()-start<210:
                    body=self.call(COS,'/turn/'+handle)
                    if body.get('state')=='done':break
                    if body.get('state')=='unknown':raise ValueError('lost turn')
                    time.sleep(2)
                else:raise TimeoutError('CoS')
            # The request ID is stable across the background handle and retained history.
            for _ in range(12):
                records=self.call(COS,'/history/conversations/'+cid+'/turns')['items']
                saved=[x for x in records if x.get('conversation_id')==cid and x.get('status') in ('answered','recovered') and any(y.get('request_id')==request and y.get('text')==prompt for y in x.get('lines') or [])]
                if saved:break
                time.sleep(1)
            if len(saved)!=1:raise ValueError('CoS history identity')
            tid=saved[0]['turn_id']
            ref=tid
            reply=saved[0]['reply_text']
            if body.get('reply') and body['reply']!=reply:raise ValueError('CoS receipt mismatch')
        self.seen[tid]=(role,cid,ref,reply,prompt,start)
        return dict(conversation_id=cid,turn_id=tid,reply=reply)
    def read(self,role,cid,tid):
        r,c,ref,reply,prompt,start=self.seen[tid]
        if (role,cid)!=(r,c):raise ValueError('wrong observation')
        if role=='MC':
            rows=self.call(MC,'/notes?limit=50&conversation='+cid)['notes']
            matches=[x for x in rows if x.get('author_kind')=='agent' and x.get('id')==ref and x.get('text')==reply]
            if not any(x.get('text')==prompt for x in rows):raise ValueError('missing prompt')
        else:
            rows=self.call(COS,'/history/conversations/'+cid+'/turns')['items']
            matches=[x for x in rows if x.get('turn_id')==tid and x.get('reply_text')==reply and (x.get('user_text')==prompt or any(y.get('text')==prompt for y in x.get('lines') or []))]
        if len(matches)!=1:raise ValueError('reply readback failed '+role)
        sec=round(time.monotonic()-start,2)
        with (self.folder/'readbacks.jsonl').open('a') as f:
            print(json.dumps(dict(role=role,turn_id=tid,seconds=sec,marker='UAT session' if role=='MC' else 'UAT conversation',reply=reply)),file=f)

        return dict(conversation_id=cid,turn_id=tid,reply=reply,marked=True,persisted=True)
