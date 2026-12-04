"""Private Unix one-request control server. Four bounded connections, no retry."""
import base64
import math
import os
import socket
import stat
import threading
import time
from dataclasses import asdict
from .authority import digest
from .wire import REQUEST,RESPONSE,CID,Unavailable,need,peer,receive,send,remaining,private_directory

class Server:
    def __init__(self,service,path,controller_uid):
        need(type(controller_uid) is int and controller_uid>=0)
        self.service,self.path,self.uid=service,path,controller_uid;self.stop=threading.Event();self.slots=threading.BoundedSemaphore(4)
        self.workers=set();self.mu=threading.Lock();self.listener=None
    def serve(self,ready=None):
        fd=private_directory(os.path.dirname(self.path));listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            # Never unlink an existing endpoint: installer must establish clean
            # socket ownership after the previous supervisor is proven dead.
            need(not os.path.lexists(self.path));listener.bind(self.path);os.chmod(self.path,0o600)
            os.chown(self.path,self.uid,-1);listener.listen(4);listener.settimeout(.1);self.listener=listener
            if ready:ready.set()
            while not self.stop.is_set():
                try:client,_=listener.accept()
                except socket.timeout:continue
                if not self.slots.acquire(False):client.close();continue
                t=threading.Thread(target=self.handle,args=(client,),daemon=True)
                with self.mu:self.workers.add(t)
                t.start()
        finally:
            listener.close();os.close(fd)
            # Path is retained for supervisor-managed cleanup, never auto reuse.
    def handle(self,client):
        deadline=time.monotonic()+2
        try:
            need(peer(client)[1] in (0,self.uid))
            request=receive(client,REQUEST,deadline)
            need(type(request) is dict and set(request)=={'v','method','container_id','plan_digest','budget_ms','args'})
            need(type(request['v']) is int and request['v']==1)
            budget=request['budget_ms'];need(type(budget) is int and 0<budget<=2000)
            deadline=min(deadline,time.monotonic()+budget/1000)
            if request['method']=='close_input':deadline=min(deadline,time.monotonic()+.25)
            need(type(request['plan_digest']) is str and len(request['plan_digest'])==71 and request['plan_digest'].startswith('sha256:'))
            need(type(request['container_id']) is str and CID.fullmatch(request['container_id']))
            args=request['args']
            if request['method']=='submit_brief':
                need(type(args) is dict and set(args)=={'brief_b64'} and type(args['brief_b64']) is str and len(args['brief_b64'])<=43692)
                raw=base64.b64decode(args['brief_b64'],validate=True);need(len(raw)<=32768)
                args={'brief':raw.decode('utf8')}
            result=self.service.dispatch(request['method'],request['container_id'],request['plan_digest'],args,deadline)
            send(client,dict(v=1,ok=True,result=result),RESPONSE,deadline)
        except Exception:
            try:send(client,dict(v=1,ok=False,error='unavailable'),RESPONSE,deadline)
            except Exception:pass
        finally:
            client.close();self.slots.release()
            with self.mu:self.workers.discard(threading.current_thread())
    def close(self):self.stop.set();self.service.closing.set()
    def drain(self):
        self.close()
        until=time.monotonic()+2
        with self.mu:workers=list(self.workers)
        for worker in workers:worker.join(max(0,until-time.monotonic()))
        need(not any(w.is_alive() for w in workers))

class Client:
    """Existing Custodian interface; fixed installation endpoint and authority."""
    def __init__(self,path,server_uid,authority):
        need(type(server_uid) is int and server_uid>=0)
        self.path,self.uid,self.authority=path,server_uid,authority
    def _call(self,method,cid,args,deadline,resolved=None):
        # Caller-supplied ResolvedLaunch must match actual canonical registration.
        # ID lookup is performed using a retained plan selected by trusted code.
        pin=digest(resolved.plan) if resolved is not None else self._pin(cid,deadline)
        _,_,current=self.authority.resolve(cid,pin,deadline)
        if resolved is not None:need(current==resolved)
        budget=min(remaining(deadline),.25 if method=='close_input' else 2)
        if method=='submit_brief':
            raw=args['brief'].encode('utf8');need(len(raw)<=32768)
            args={'brief_b64':base64.b64encode(raw).decode('ascii')}
        request=dict(v=1,method=method,container_id=cid,plan_digest=pin,budget_ms=max(1,int(budget*1000)),args=args)
        st=os.lstat(self.path);need(stat.S_ISSOCK(st.st_mode) and st.st_uid==self.uid and not st.st_mode&0o077)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
            sock.settimeout(remaining(deadline));sock.connect(self.path);need(peer(sock)[1]==self.uid)
            send(sock,request,REQUEST,deadline);answer=receive(sock,RESPONSE,deadline)
        remaining(deadline);need(type(answer) is dict and answer.get('v')==1 and answer.get('ok') is True and set(answer)=={'v','ok','result'})
        return answer['result']
    def _pin(self,cid,deadline):return self.authority.pin(cid,deadline)
    def prepare(self,resolved,container_id,*,deadline):return self._call('prepare',container_id,{},deadline,resolved)
    def submit_brief(self,resolved,container_id,brief,*,deadline):return self._call('submit_brief',container_id,{'brief':brief},deadline,resolved)
    def status(self,container_id,*,deadline):
        from services.agent_executor_linux.adapter import StreamStatus
        return StreamStatus(**self._call('status',container_id,{},deadline))
    def close_input(self,container_id,*,deadline):return self._call('close_input',container_id,{},deadline)
    def snapshot(self,container_id,limit,*,deadline):
        from services.agent_executor_linux.adapter import Capture,StreamStatus
        value=self._call('snapshot',container_id,{'limit':limit},deadline)
        need(set(value)=={'status','stdout_b64','stderr_b64'})
        out=base64.b64decode(value['stdout_b64'],validate=True);err=base64.b64decode(value['stderr_b64'],validate=True)
        need(len(out)+len(err)<=limit)
        return Capture(StreamStatus(**value['status']),out,err)
