"""Five-method custodian using canonical authority and physical stream journal."""
import base64
import hashlib
import os
import stat
import threading
import time
from uuid import uuid4
from .authority import digest
from .custody import Session
from .wire import need,remaining,directory

FIELDS=('container_id','plan_digest','prepared','from_start','healthy','complete','truncated')

class Service:
    def __init__(self,*,authority,attach,journal,boot):
        self.authority,self.attach,self.journal,self.boot=authority,attach,journal,boot
        self.incarnation=str(uuid4());self.sessions={};self.operation=threading.Lock();self.closing=threading.Event()
    def _state(self,cid,pin,row,resolved):
        return dict(container_id=cid,plan_digest=pin,incarnation=self.incarnation,role=resolved.plan['role'],boot=self.boot,
            cap=row['intent']['output_limit_bytes'],prepared=False,from_start=False,healthy=False,
            complete=False,truncated=False,lost=False,attach_intent=False,closed=False,close_intent=False,spool=None,spool_intent=False,
            partner=row['roles']['tools']['id'] if resolved.plan['role']=='cli' else None)
    def _current(self,cid):
        session=self.sessions.get(cid)
        return session.status() if session else self.journal.load(cid)
    def _status(self,cid):
        state=self._current(cid);need(state is not None)
        if state['role']=='cli':
            tools=self._current(state['partner'])
            if not tools or not tools['healthy']:
                state.update(healthy=False,complete=False,truncated=state['truncated'] or bool(tools and tools['truncated']))
        return {key:state[key] for key in FIELDS}
    def dispatch(self,method,cid,pin,args,deadline):
        need(not self.closing.is_set())
        need(type(pin) is str and len(pin)==71 and pin.startswith('sha256:') and all(c in '0123456789abcdef' for c in pin[7:]))
        need(method in ('prepare','submit_brief','status','close_input','snapshot') and type(args) is dict)
        expected={'submit_brief':{'brief'},'snapshot':{'limit'}}.get(method,set());need(set(args)==expected)
        row,entry,resolved=self.authority.resolve(cid,pin,deadline,method in ('prepare','submit_brief'))
        if method=='status':remaining(deadline);return self._status(cid)
        if method=='snapshot':
            limit=args['limit'];need(type(limit) is int and limit==row['intent']['output_limit_bytes'])
            state=self._status(cid);need(resolved.plan['role']=='cli')
            session=self.sessions.get(cid)
            if session:
                need(session.mu.acquire(timeout=remaining(deadline)))
                try:out,err=bytes(session.stdout),bytes(session.stderr)
                finally:session.mu.release()
            else:
                original=self.journal.load(cid)
                if original['complete']:out,err=self.journal.read(cid,'stdout'),self.journal.read(cid,'stderr')
                else:out,err=b'',b''
            need(len(out)+len(err)<=limit);remaining(deadline)
            return dict(status=state,stdout_b64=base64.b64encode(out).decode(),stderr_b64=base64.b64encode(err).decode())
        if method=='close_input':
            need(resolved.plan['role']=='tools');session=self.sessions.get(cid);need(session is not None)
            session.request_close(min(deadline,time.monotonic()+.25));return None
        need(self.operation.acquire(timeout=remaining(deadline)))
        try:
            need(not self.closing.is_set())
            row,entry,resolved=self.authority.resolve(cid,pin,deadline,True)
            need(entry['start'] is True and entry['started'] is False)
            state=self.journal.load(cid)
            if state is None:
                state=self._state(cid,pin,row,resolved);self.journal.save(state,new=True)
            need(state['plan_digest']==pin and not state['lost'] and not state['complete'])
            if method=='submit_brief':
                need(resolved.plan['role']=='cli' and not state['attach_intent'])
                brief=args['brief'];need(type(brief) is str and '\0' not in brief)
                data=brief.encode();need(len(data)<=32768 and brief==row['intent']['brief'])
                # Root installer retains a root-owned 0444 placeholder BEFORE
                # create. Fill that same inode exactly once; no rename/rebind.
                fd=directory(os.path.dirname(resolved.brief_file))
                try:
                    raw=os.open(os.path.basename(resolved.brief_file),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                    try:
                        st=os.fstat(raw);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size<=32768 and stat.S_IMODE(st.st_mode)==0o444 and st.st_uid==os.geteuid())
                        content=os.read(raw,32769)
                        identity=[st.st_dev,st.st_ino,hashlib.sha256(data).hexdigest()]
                    finally:os.close(raw)
                    if state['spool'] is not None:
                        need(state['spool']==identity and content==data);remaining(deadline);return None
                    need(not state['spool_intent'] and st.st_size==0)
                    state['spool_intent']=True;state['spool_inode']=identity;self.journal.save(state)
                    raw=os.open(os.path.basename(resolved.brief_file),os.O_WRONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                    try:
                        actual=os.fstat(raw);need((actual.st_dev,actual.st_ino,actual.st_size,actual.st_nlink,stat.S_IMODE(actual.st_mode))==(st.st_dev,st.st_ino,0,1,0o444))
                        self.authority.resolve(cid,pin,deadline,True);remaining(deadline)
                        view=memoryview(data)
                        while view:
                            remaining(deadline);n=os.write(raw,view);need(n>0);view=view[n:]
                        os.fsync(raw);need(os.fstat(raw).st_size==len(data))
                    finally:os.close(raw)
                    remaining(deadline);state['spool']=identity;self.journal.save(state);return None
                finally:os.close(fd)
            need(not state['attach_intent'])
            for old,session in list(self.sessions.items()):
                if session.thread.ident and not session.thread.is_alive():del self.sessions[old]
            need(len(self.sessions)<2)
            if resolved.plan['role']=='cli':
                need(state['spool'] is not None)
                fd=directory(os.path.dirname(resolved.brief_file))
                try:
                    raw=os.open(os.path.basename(resolved.brief_file),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                    try:
                        st=os.fstat(raw);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size<=32768 and stat.S_IMODE(st.st_mode)==0o444)
                        data=os.read(raw,32769)
                        need([st.st_dev,st.st_ino,hashlib.sha256(data).hexdigest()]==state['spool'])
                    finally:os.close(raw)
                finally:os.close(fd)
            self.authority.created(cid,resolved,deadline)
            state['attach_intent']=True;self.journal.save(state)
            sock=None
            try:
                self.authority.resolve(cid,pin,deadline,True)
                sock,tail=self.attach.open(cid,deadline)
                state['healthy']=True
                session=Session(self,state,resolved,sock,tail);self.sessions[cid]=session
                if resolved.plan['role']=='cli':
                    tools=self.sessions.get(state['partner']);need(tools is not None)
                    tools.install_bridge(resolved,cid,pin)
                self.authority.resolve(cid,pin,deadline,True)
                need(not self.closing.is_set())
                session.thread.start();need(session.ready.wait(remaining(deadline)));remaining(deadline)
                need(session.status()['healthy'] and session.status()['prepared']);return None
            except BaseException:
                state.update(healthy=False,lost=True,complete=False);self.journal.save(state)
                if cid in self.sessions:self.sessions[cid].fail()
                if sock:sock.close()
                raise
        finally:self.operation.release()
    def close(self):
        self.closing.set()
        # Keep the exclusive journal lock if any operation cannot drain. Process
        # exit/supervisor containment, never another custodian, resolves that case.
        need(self.operation.acquire(timeout=2))
        try:
            sessions=list(self.sessions.values())
            for session in sessions:session.halt.set()
            for session in sessions:
                if session.thread.ident:session.thread.join(.5)
            need(not any(s.thread.is_alive() for s in sessions))
            self.journal.close()
        finally:self.operation.release()
