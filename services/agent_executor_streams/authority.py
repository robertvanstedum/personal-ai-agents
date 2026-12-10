"""Canonical retained ownership/registry and Linux original-peer evidence."""
import hashlib
import json
import os
import sqlite3
import time
from .wire import CID,OUTPUT,decode,need,peer,remaining

def digest(plan):return 'sha256:'+hashlib.sha256(json.dumps(plan,sort_keys=True,separators=(',',':')).encode()).hexdigest()

class Authority:
    def __init__(self,ownership,registry,api,evidence,kernel):
        from services.agent_executor_operator.store import Store
        from services.agent_executor_linux.docker_api import DockerAPI
        from services.agent_executor_linux.physical import PhysicalEvidence,LinuxCgroups
        need(type(ownership) is Store and type(api) is DockerAPI)
        need(type(evidence) is PhysicalEvidence and type(kernel) is LinuxCgroups)
        need(callable(getattr(registry,'resolve',None)))
        self.ownership,self.registry,self.api,self.evidence,self.kernel=ownership,registry,api,evidence,kernel
    def pin(self,cid,deadline):
        return digest(self.resolve(cid,None,deadline)[2].plan)
    def resolve(self,cid,expected,deadline,execute=False):
        from services.agent_executor_linux.config import ResolvedLaunch
        need(type(cid) is str and CID.fullmatch(cid));remaining(deadline)
        # Bounded read-only lookup includes terminal original allocations for Stop/readback.
        c=sqlite3.connect(self.ownership.path.as_uri()+'?mode=ro',uri=True,timeout=min(.05,remaining(deadline)))
        try:rows=c.execute('SELECT body FROM allocations LIMIT 257').fetchall()
        finally:c.close()
        need(len(rows)<=256);matches=[]
        for raw, in rows:
            row=decode(raw.encode())
            for role,entry in row['roles'].items():
                if entry['id']==cid:matches.append((row,role,entry))
        need(len(matches)==1);row,role,entry=matches[0];plan=entry['spec']
        need(entry['create'] is True and plan['role']==role and plan['labels']['operator']==row['operator'] and plan['labels']['intent']==row['digest'])
        need(expected is None or expected==digest(plan));cap=row['intent']['output_limit_bytes'];need(type(cap) is int and 0<cap<=OUTPUT)
        resolved=self.registry.resolve(plan,deadline=deadline)
        need(type(resolved) is ResolvedLaunch and resolved.checked()==plan);remaining(deadline)
        if execute:
            c=sqlite3.connect(self.ownership.path.as_uri()+'?mode=ro',uri=True,timeout=min(.05,remaining(deadline)))
            try:latest=c.execute('SELECT body FROM allocations WHERE id=?',(plan['labels']['launch'],)).fetchone()
            finally:c.close()
            need(latest is not None);current=decode(latest[0].encode())
            need(current['roles'][role]['id']==cid and current['roles'][role]['spec']==plan)
            self.admit(current);row=current;entry=row['roles'][role]
            remaining(deadline)
        return row,entry,resolved
    def admit(self,row):
        need(not row['stop'] and not row['ambiguous'] and row['terminal'] is None)
        need(row['boot']==self.kernel._boot() and time.monotonic_ns()<row['until_ns'] and time.time()<row['until_wall'])
    def created(self,cid,resolved,deadline):
        from services.agent_executor_linux.config import verify_container
        reply=self.api.request('GET','/containers/'+cid+'/json',timeout=remaining(deadline));need(reply.status==200)
        actual=decode(reply.body);verify_container(actual,resolved,cid)
        need(actual['State']['Status']=='created' and actual['State']['Running'] is False)
        remaining(deadline)
    def exited(self,cid,resolved,deadline):
        from services.agent_executor_linux.config import verify_container
        reply=self.api.request('GET','/containers/'+cid+'/json',timeout=remaining(deadline));need(reply.status==200)
        a=decode(reply.body);verify_container(a,resolved,cid);s=a['State']
        need(s['Status']=='exited' and s['Running'] is False and s['Pid']==0 and not s['StartedAt'].startswith('0001-'))
        remaining(deadline)
    def bridge_peer(self,sock,cid,expected,deadline):
        row,entry,resolved=self.resolve(cid,expected,deadline,True);need(entry['start'])
        pid,uid,_=peer(sock);need(uid==resolved.plan['uid'] and pid>0)
        witness=self.evidence.load(cid,deadline=deadline);need(witness is not None)
        # Helper is a descendant, not necessarily container init. Capture validates
        # host PID membership/start ticks against the same original scope twice.
        current=self.kernel.capture(cid,resolved.plan,resolved,pid)
        fields=('container_id','plan_digest','boot','mount_id','mount_device','parent_path','parent_dev','parent_ino','member_path')
        need(all(getattr(current,k)==getattr(witness,k) for k in fields))
        again=self.kernel.capture(cid,resolved.plan,resolved,pid);need(current==again)
        remaining(deadline)
