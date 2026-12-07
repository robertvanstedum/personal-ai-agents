"""Concrete original-ID Docker Engine, with mandatory qualified host dependencies.

No default registry/custodian. Operator.Store remains the sole launch ledger.
The registry verifies retained artifact/configuration identity; live execution
and egress qualification remain operator requirements. Custodian
owns pre-start attach, full bounded streams and original tools stdin; it must be
separately supervised. These dependencies are not task-provided dictionaries.
"""
from dataclasses import dataclass
from functools import wraps
import json
import math
import re
import threading
import time
from typing import Protocol

from services.agent_executor_operator.store import Store
from .config import CID,NAME,ResolvedLaunch,create_body,is_build,plan_copy,verify_container,verify_image,need
from .docker_api import DockerAPI,EngineUnavailable
from .physical import LinuxCgroups,PhysicalEvidence,digest


@dataclass(frozen=True)
class StreamStatus:
    container_id:str
    plan_digest:str
    prepared:bool
    from_start:bool
    healthy:bool
    complete:bool
    truncated:bool


@dataclass(frozen=True)
class Capture:
    status:StreamStatus
    stdout:bytes
    stderr:bytes


class Registry(Protocol):
    def prepare(self,plan:dict,*,deadline:float)->None:
        """Physical paths only, once from create; no launch/qualification authority."""
    def resolve(self,plan:dict,*,deadline:float)->ResolvedLaunch:
        """Verify registered exact artifacts/path identities, bounded; no grant."""


class Custodian(Protocol):
    def prepare(self,resolved:ResolvedLaunch,container_id:str,*,deadline:float)->None:
        """Attach original streams before start; no start/reattach/replay on timeout."""
    def submit_brief(self,resolved:ResolvedLaunch,container_id:str,brief:str,*,deadline:float)->None:
        """Once-only bounded spool, immutable before start, no shell/env/argv text."""
    def status(self,container_id:str,*,deadline:float)->StreamStatus:
        """Both roles: bounded tool protocol/stderr and independent capture health."""
    def close_input(self,container_id:str,*,deadline:float)->None:
        """Close only original attached tools stdin; no signal/rebind/start/retry."""
    def snapshot(self,container_id:str,limit:int,*,deadline:float)->Capture:
        """Full CLI capture from before start; never tail/rotation-as-complete."""


def bounded(method):
    @wraps(method)
    def call(self,*args,**kwargs):
        try:return method(self,*args,**kwargs)
        except EngineUnavailable:raise
        except Exception:raise EngineUnavailable('linux_engine_unavailable') from None
    return call


def open_gate(resolved,*,deadline):
    # Concrete companion implementation; absent dependency fails closed.
    from services.agent_executor_barrier.host import Gate
    return Gate.open(resolved,deadline=deadline)


class LinuxEngine:
    def __init__(self,*,api,ownership,registry,custodian,evidence,kernel,clock):
        need(type(api) is DockerAPI and type(ownership) is Store
             and type(evidence) is PhysicalEvidence and type(kernel) is LinuxCgroups)
        need(callable(getattr(registry,'resolve',None)) and callable(getattr(registry,'prepare',None)))
        need(all(callable(getattr(custodian,n,None)) for n in ('prepare','submit_brief','status','close_input','snapshot')))
        self.api,self.ownership,self.registry,self.custodian=api,ownership,registry,custodian
        need(callable(getattr(clock,'now',None)) and callable(getattr(clock,'monotonic_ns',None))
             and type(getattr(clock,'boot_id',None)) is str and bool(clock.boot_id))
        self.evidence,self.kernel,self.clock=evidence,kernel,clock
        # Host ends of second (build) gates, by original CLI container ID. In
        # memory only: a controller restart loses them, so a build launch then
        # can only be stopped, never released.
        self.build_gates={};self.build_lock=threading.Lock()

    @staticmethod
    def _remaining(deadline):
        remaining=deadline-time.monotonic();need(remaining>0)
        return min(2,remaining)

    def _request(self,method,path,deadline,body=None):
        reply=self.api.request(method,path,body=body,timeout=self._remaining(deadline))
        self._remaining(deadline)
        return reply

    def _json(self,reply):
        def pairs(values):
            out={}
            for key,value in values:
                need(key not in out);out[key]=value
            return out
        value=json.loads(reply.body,object_pairs_hook=pairs,parse_constant=lambda _:need(False))
        need(type(value) is dict)
        return value

    def _ownership(self,name):
        match=NAME.fullmatch(name) if type(name) is str else None;need(match is not None)
        row=self.ownership.get(match[1]);need(type(row) is dict)
        entry=row['roles'][match[2]]
        plan=plan_copy(entry['spec']);need(plan['name']==name and plan['labels']['operator']==row['operator']
                                       and plan['labels']['intent']==row['digest'])
        need(entry['create'] is True)
        return row,entry,plan

    def _live_allocation(self,row):
        # Same trusted clock basis as Operator._expired. Never let registry,
        # spool or attach preparation spend the remaining lease and then start.
        now=self.clock.now();mono=self.clock.monotonic_ns()
        need(now.utcoffset() is not None and type(mono) is int and mono>=0)
        wall=row.get('until_wall');until=row.get('until_ns')
        need(type(wall) in (int,float) and math.isfinite(wall)
             and type(until) is int and until>=0)
        need(row.get('boot')==self.clock.boot_id and now.timestamp()<wall and mono<until
             and not row['stop'] and not row['ambiguous'] and row['terminal'] is None)

    def _resolved(self,plan,deadline):
        resolved=self.registry.resolve(plan_copy(plan),deadline=deadline)
        need(type(resolved) is ResolvedLaunch and resolved.checked()==plan)
        self._remaining(deadline)
        return resolved

    def _actual(self,cid,deadline):
        need(type(cid) is str and CID.fullmatch(cid))
        reply=self._request('GET','/containers/'+cid+'/json',deadline);need(reply.status==200)
        actual=self._json(reply);need(actual.get('Id')==cid)
        name=actual.get('Name');need(type(name) is str and name.startswith('/'))
        row,entry,plan=self._ownership(name[1:]);need(entry['id'] in (None,cid))
        resolved=self._resolved(plan,deadline)
        verify_container(actual,resolved,cid)
        return actual,row,entry,plan,resolved

    def _status(self,cid,plan,deadline):
        status=self.custodian.status(cid,deadline=deadline)
        need(type(status) is StreamStatus and status.container_id==cid and status.plan_digest==digest(plan))
        need(all(type(getattr(status,n)) is bool for n in ('prepared','from_start','healthy','complete','truncated')))
        self._remaining(deadline)
        return status

    @bounded
    def create(self,plan):
        deadline=time.monotonic()+2;plan=plan_copy(plan)
        row,entry,expected=self._ownership(plan['name'])
        need(plan==expected and entry['id'] is None and not entry['start']
             and not row['stop'] and not row['ambiguous'] and row['terminal'] is None)
        self._live_allocation(row)
        self.registry.prepare(plan,deadline=deadline)
        self._remaining(deadline)
        resolved=self._resolved(plan,deadline)
        reply=self._request('GET','/images/'+plan['image']+'/json',deadline);need(reply.status==200)
        verify_image(self._json(reply),resolved)
        # No image pull endpoint exists. A timeout is UNKNOWN, never retried here.
        latest,latest_entry,latest_plan=self._ownership(plan['name'])
        need(latest_plan==plan and latest_entry['id'] is None and not latest_entry['start'])
        self._live_allocation(latest)
        reply=self._request('POST','/containers/create?name='+plan['name'],deadline,create_body(resolved))
        need(reply.status==201);body=self._json(reply);cid=body.get('Id')
        need(type(cid) is str and CID.fullmatch(cid) and not body.get('Warnings'))
        return cid

    @bounded
    def find(self,name):
        deadline=time.monotonic()+.5
        _,_,plan=self._ownership(name)
        reply=self._request('GET','/containers/'+name+'/json',deadline)
        if reply.status==404:return None
        need(reply.status==200);actual=self._json(reply)
        resolved=self._resolved(plan,deadline);verify_container(actual,resolved)
        _,entry,_=self._ownership(name);need(entry['id'] in (None,actual['Id']))
        return {'id':actual['Id']}

    @bounded
    def inspect(self,container_id):
        deadline=time.monotonic()+.5
        actual,row,entry,plan,resolved=self._actual(container_id,deadline)
        state=actual['State']
        # Created-never-started is not a completed exit, even if ExitCode=0.
        stopped=(state.get('Status')=='exited' and state.get('Running') is False
                 and type(state.get('Pid')) is int and state['Pid']==0
                 and type(state.get('ExitCode')) is int and type(state.get('StartedAt')) is str
                 and not state['StartedAt'].startswith('0001-') and bool(state['StartedAt'])
                 and type(state.get('FinishedAt')) is str and not state['FinishedAt'].startswith('0001-')
                 and bool(state['FinishedAt']) and entry['start'] is True)
        witness=self.evidence.load(container_id,deadline=deadline)
        # Nothing of a launch outlives the boot it ran in, whatever its control group looks like now.
        empty=stopped and (row['boot']!=self.clock.boot_id or self.kernel.empty(witness,container_id,plan,resolved))
        never=(state.get('Status')=='created' and state.get('Running') is False and state.get('Pid')==0
               and type(state.get('StartedAt')) is str and state['StartedAt'].startswith('0001-'))
        self._remaining(deadline)
        return {'id':container_id,'spec':plan,'stopped':bool(stopped),
                'exit_code':state['ExitCode'] if stopped else None,'descendants_empty':bool(empty),
                'ran':bool(stopped),'never_ran':bool(never)}

    @bounded
    def start(self,container_id,brief):
        deadline=time.monotonic()+2
        actual,row,entry,plan,resolved=self._actual(container_id,deadline)
        need(entry['id']==container_id and entry['start'] and not entry['started']
             and not row['stop'] and not row['ambiguous'] and row['terminal'] is None)
        need(not entry.get('gate_release_intent',False) and not entry.get('gate_release_sent',False)
             and not entry.get('gate_acknowledged',False))
        need(actual['State'].get('Status')=='created' and actual['State'].get('Running') is False)
        if plan['role']=='cli':
            need(type(brief) is str and 0<len(brief.encode())<=32768 and '\x00' not in brief)
            self.custodian.submit_brief(resolved,container_id,brief,deadline=deadline)
        else:need(brief is None)
        self.custodian.prepare(resolved,container_id,deadline=deadline)
        status=self._status(container_id,plan,deadline)
        need(status.prepared and status.from_start and status.healthy and not status.truncated)
        build_gate=None
        if is_build(plan) and plan['role']=='cli':
            build_gate=self._open_build_gate(row,container_id,resolved,deadline)
        try:
            self._start_gated(container_id,plan,resolved,deadline)
        except BaseException:
            if build_gate is not None:build_gate.close()
            raise
        if build_gate is not None:
            with self.build_lock:
                need(container_id not in self.build_gates);self.build_gates[container_id]=build_gate

    def _open_build_gate(self,row,container_id,resolved,deadline):
        """Anchor the CLI build-start FIFOs BEFORE the CLI container starts."""
        from services.agent_executor_build.gate import PreparationGate,MAX_PREPARATION_SECONDS
        phase=row.get('build_preparation')
        need(type(phase) is dict and phase['state']=='preparing' and phase['receipt'] is None
             and phase['release_intent'] is False and phase['release_sent'] is False)
        left=(phase['until_ns']-self.clock.monotonic_ns())/1e9;need(left>0)
        with self.build_lock:need(container_id not in self.build_gates)
        return PreparationGate.open(resolved,deadline=deadline,
                                    phase_deadline=time.monotonic()+min(left,MAX_PREPARATION_SECONDS-.001))

    def _start_gated(self,container_id,plan,resolved,deadline):
        with open_gate(resolved,deadline=deadline) as gate:
            # Docker starts only the fixed blocked helper. Workload release is
            # separately serialized with Stop below, after durable PID evidence.
            latest,latest_entry,latest_plan=self._ownership(plan['name'])
            need(latest_plan==plan and latest_entry['id']==container_id and latest_entry['start']
                 and not latest_entry['started'])
            self._live_allocation(latest)
            reply=self._request('POST','/containers/'+container_id+'/start',deadline)
            need(reply.status==204) # Never accept an already-started304.
            actual,_,_,current,resolved=self._actual(container_id,deadline)
            need(current==plan and actual['State'].get('Running') is True)
            gate.wait_ready(deadline=deadline)
            pid=actual['State'].get('Pid')
            witness=self.kernel.capture(container_id,plan,resolved,pid)
            self.evidence.retain(witness,deadline=deadline)
            need(self.evidence.load(container_id,deadline=deadline)==witness)
            need(self.kernel.capture(container_id,plan,resolved,pid)==witness)
            status=self._status(container_id,plan,deadline)
            need(status.prepared and status.from_start and status.healthy and not status.truncated)

            def eligible(row):
                self._remaining(deadline);self._live_allocation(row)
                need(row['digest']==plan['labels']['intent'] and row['operator']==plan['labels']['operator'])
                entry=row['roles'][plan['role']]
                need(entry['spec']==plan and entry['id']==container_id and entry['create'] is True
                     and entry['start'] is True and entry['started'] is False)
                return entry
            def intent(row):
                entry=eligible(row)
                need(all(entry.get(k,False) is False for k in ('gate_release_intent','gate_release_sent','gate_acknowledged')))
                entry.update(gate_release_intent=True,gate_release_sent=False,gate_acknowledged=False)
            self.ownership.update(plan['labels']['launch'],intent)
            def release(row):
                entry=eligible(row)
                need(entry['gate_release_intent'] is True and entry['gate_release_sent'] is False
                     and entry['gate_acknowledged'] is False)
                # ONLY this pre-opened nonblocking5-byte write is external to
                # Store inside its Stop-ordering transaction. Never resend.
                gate.release_once();entry['gate_release_sent']=True
            self.ownership.update(plan['labels']['launch'],release)
            gate.wait_ack(deadline=deadline)
            def acknowledge(row):
                entry=eligible(row)
                need(entry['gate_release_intent'] is True and entry['gate_release_sent'] is True
                     and entry['gate_acknowledged'] is False)
                entry['gate_acknowledged']=True
            self.ownership.update(plan['labels']['launch'],acknowledge)
            self._remaining(deadline)

    @bounded
    def build_ready(self,container_id):
        """Fresh bounded spool read; None while the copier has not finished.

        Checks the ORIGINAL tools container is still running with its retained
        cgroup witness and healthy streams, and that the CLI helper reported
        READY at the second gate. Never re-read once a receipt is recorded.
        """
        from services.agent_executor_build.preparation import ready
        deadline=time.monotonic()+2
        actual,row,entry,plan,resolved=self._actual(container_id,deadline)
        need(plan['role']=='cli' and is_build(plan) and entry['id']==container_id and entry['started'] is True
             and entry.get('gate_acknowledged') is True and actual['State'].get('Running') is True)
        self._live_allocation(row)
        phase=row.get('build_preparation')
        need(type(phase) is dict and phase['state']=='preparing' and phase['receipt'] is None
             and phase['release_intent'] is False and self.clock.monotonic_ns()<phase['until_ns'])
        with self.build_lock:gate=self.build_gates.get(container_id)
        need(gate is not None and gate.phase in ('armed','ready'))
        tool_id=row['roles']['tools']['id']
        tool,_,tool_entry,tool_plan,tool_resolved=self._actual(tool_id,deadline)
        need(tool_entry['id']==tool_id and tool_entry['started'] is True and tool_entry.get('gate_acknowledged') is True
             and tool['State'].get('Running') is True and tool_resolved.build==resolved.build)
        witness=self.evidence.load(tool_id,deadline=deadline)
        need(self.kernel.capture(tool_id,tool_plan,tool_resolved,tool['State'].get('Pid'))==witness)
        status=self._status(tool_id,tool_plan,deadline)
        need(status.prepared and status.from_start and status.healthy and not status.truncated)
        receipt=ready(tool_resolved.build)
        if receipt is None:return None
        need(re.fullmatch('[0-9a-f]{64}',receipt) is not None)
        if gate.phase=='armed':gate.wait_ready(deadline=deadline)
        self._remaining(deadline)
        return receipt

    @bounded
    def release_build(self,container_id,receipt):
        """Record receipt+intent, one GO under the Store Stop lock, then ACK.

        The gate is consumed whatever happens; unknown GO/ACK is irreversible
        and leaves the original pair to be stopped.
        """
        deadline=time.monotonic()+2
        need(type(receipt) is str and re.fullmatch('[0-9a-f]{64}',receipt) is not None)
        with self.build_lock:gate=self.build_gates.pop(container_id,None)
        need(gate is not None)
        try:
            actual,_,_,plan,_=self._actual(container_id,deadline)
            need(plan['role']=='cli' and is_build(plan) and actual['State'].get('Running') is True and gate.phase=='ready')
            launch=plan['labels']['launch']
            def eligible(row):
                self._remaining(deadline);self._live_allocation(row)
                e=row['roles']['cli'];need(e['spec']==plan and e['id']==container_id and e['started'] is True)
                phase=row.get('build_preparation')
                need(type(phase) is dict and phase['state']=='preparing' and self.clock.monotonic_ns()<phase['until_ns'])
                return phase
            def intent(row):
                phase=eligible(row)
                need(phase['receipt'] is None and phase['release_intent'] is False
                     and phase['release_sent'] is False and phase['acknowledged'] is False)
                phase.update(receipt=receipt,release_intent=True)
            self.ownership.update(launch,intent)
            def release(row):
                phase=eligible(row)
                need(phase['receipt']==receipt and phase['release_intent'] is True and phase['release_sent'] is False)
                gate.release_once();phase['release_sent']=True
            self.ownership.update(launch,release)
            gate.wait_ack(deadline=deadline)
            def acknowledge(row):
                phase=eligible(row)
                need(phase['receipt']==receipt and phase['release_sent'] is True and phase['acknowledged'] is False)
                phase.update(acknowledged=True,state='released')
            self.ownership.update(launch,acknowledge)
        finally:
            try:gate.close()
            except Exception:pass

    @bounded
    def close_input(self,container_id):
        deadline=time.monotonic()+.25
        _,_,entry,plan,_=self._actual(container_id,deadline)
        need(plan['role']=='tools' and entry['id']==container_id and entry['start'] and entry['started'])
        status=self._status(container_id,plan,deadline)
        need(status.prepared and status.from_start and status.healthy and not status.truncated)
        self.custodian.close_input(container_id,deadline=deadline)
        self._remaining(deadline)

    @bounded
    def stop(self,container_id):
        deadline=time.monotonic()+2
        with self.build_lock:gate=self.build_gates.pop(container_id,None)
        if gate is not None:
            try:gate.close()
            except Exception:pass
        actual,_,entry,_,_=self._actual(container_id,deadline)
        need(entry['id'] in (None,container_id))
        if actual['State'].get('Running') is False:
            return # Not proof; inspect(original) still must prove exit/empty.
        reply=self._request('POST','/containers/'+container_id+'/kill?signal=SIGKILL',deadline)
        need(reply.status==204)

    @bounded
    def logs(self,container_id,limit):
        deadline=time.monotonic()+.5
        need(type(limit) is int and 0<limit<=2097152)
        _,_,_,plan,_=self._actual(container_id,deadline);need(plan['role']=='cli')
        result=self.custodian.snapshot(container_id,limit,deadline=deadline)
        need(type(result) is Capture and type(result.stdout) is bytes and type(result.stderr) is bytes)
        status=result.status
        need(type(status) is StreamStatus and status.container_id==container_id and status.plan_digest==digest(plan))
        need(all(type(getattr(status,n)) is bool for n in ('prepared','from_start','healthy','complete','truncated')))
        need(len(result.stdout)+len(result.stderr)<=limit)
        # Tool transport/stderr failures also prohibit accepting CLI output.
        row,_,_=self._ownership(plan['name']);tool_id=row['roles']['tools']['id']
        need(type(tool_id) is str and CID.fullmatch(tool_id))
        tool_plan=plan_copy(row['roles']['tools']['spec'])
        tool=self._status(tool_id,tool_plan,deadline)
        healthy=(status.prepared and status.from_start and status.healthy
                 and tool.prepared and tool.from_start and tool.healthy)
        truncated=status.truncated or tool.truncated or not healthy
        # During normal CLI completion the tools process is still alive until
        # graceful EOF. CLI logs can be complete then; once tools exits require
        # its final transport/stderr drain as well.
        tool_actual,_,_,_,_=self._actual(tool_id,deadline)
        tool_drained=tool.complete or tool_actual['State'].get('Running') is True
        complete=status.complete and tool_drained and healthy and not truncated
        self._remaining(deadline)
        return result.stdout,result.stderr,bool(complete),bool(truncated)
