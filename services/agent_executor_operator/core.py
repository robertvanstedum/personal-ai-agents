"""Durable original-container operator. Engine/qualification are trusted dependencies.

No engine I/O while holding SQLite locks: independent watchdog survives a dead
or stalled controller. A launch is never repeated. It ends when each container is
proved at rest: it ran and exited with nothing left of it, or it was never asked to
start and, being stopped, never will be. An uncertain launch can end this way too, but
its output never counts as complete. A start that was asked for and left no trace stays
unknown until the host has rebooted: until then it could still arrive.
"""
from dataclasses import asdict
from functools import wraps
import base64
import json
import re
import time
import uuid


def boundary(method):
    @wraps(method)
    def call(self,*args,**kwargs):
        try:return method(self,*args,**kwargs)
        except self.c.ContractRefused:raise
        except Exception:raise self.c.OperatorUnavailable('operator_unavailable') from None
    return call


class Operator:
    def __init__(self,*,contracts,store,engine,profiles,qualification,clock,operator_id,session_id=None):
        if not callable(qualification) or not profiles:raise ValueError('trusted_qualification_required')
        if not re.fullmatch('[A-Za-z0-9_.:-]{1,128}',operator_id):raise ValueError('operator_identity_required')
        self.c,self.store,self.engine,self.profiles,self.qualification,self.clock=contracts,store,engine,tuple(profiles),qualification,clock
        self.operator_id=operator_id;self.session=session_id or str(uuid.uuid4())

    def _fail(self):raise self.c.OperatorUnavailable('operator_unavailable')

    def _intent(self,intent):
        if type(intent) is not self.c.LaunchIntent:self._fail()
        # Frozen contract already validates types/bounds; do not accept duck types.
        self.c.LaunchIntent(**asdict(intent))
        matches=[p for p in self.profiles if p.matches(intent)]
        if len(matches)!=1:self._fail()
        return matches[0]

    def _permit(self,intent,permit):
        if type(permit) is not self.c.Permit:self._fail()
        permit.validate(intent,self.clock.now())
        return min(self.c.timestamp(permit.lease_until),self.c.timestamp(intent.deadline)).timestamp()

    def _record(self,intent):
        row=self.store.get(intent.launch_id)
        if row is None or row['digest']!=intent.digest or row['operator']!=self.operator_id:self._fail()
        return row

    def _save(self,intent,fn):return self.store.update(intent.launch_id,fn)

    @staticmethod
    def _phase(r):
        return tuple((r['roles'][role]['id'],r['roles'][role]['create'],
                      r['roles'][role]['start'],r['roles'][role]['started']) for role in ('cli','tools'))

    @staticmethod
    def _settled(r):
        return r['started_ns'] is not None and all(
            e['id'] and e['create'] and e['start'] and e['started'] for e in r['roles'].values())

    @staticmethod
    def _mark_stop(r,ambiguous=False):
        # A later start acknowledgment cannot make pre-start stopped evidence
        # safe. Keep this allocation in containment even after that ack arrives.
        pending=any(e['start'] and not e['started'] for e in r['roles'].values())
        r['stop']=True
        if ambiguous or pending:r['ambiguous']=True

    def _stop(self,intent,ambiguous=False):
        return self._save(intent,lambda r:self._mark_stop(r,ambiguous))

    def _expired(self,r):
        return (r['boot']!=self.clock.boot_id or self.clock.now().timestamp()>=r['until_wall']
                or self.clock.monotonic_ns()>=r['until_ns'])

    @boundary
    def launch(self,intent,permit):
        profile=self._intent(intent)
        if self.store.get(intent.launch_id) is not None:return self.reconcile(intent,permit)
        until=self._permit(intent,permit)
        if self.qualification(profile,intent) is not True:self._fail()
        self._watchdog_ready()
        now=self.clock.monotonic_ns();wall=self.clock.now().timestamp()
        row=dict(intent=asdict(intent),digest=intent.digest,operator=self.operator_id,owner=self.session,
            boot=self.clock.boot_id,sequence=0,stop=False,ambiguous=False,terminal=None,
            until_wall=until,until_ns=now+max(0,int((until-wall)*1e9)),started_ns=None,
            roles={role:dict(spec=profile.spec(intent,self.operator_id,role),create=False,id=None,
                            start=False,started=False) for role in ('cli','tools')})
        if profile.profile_id=='claude-subscription-build-v1':
            task_remaining=max(0,int((self.c.timestamp(intent.deadline).timestamp()-wall)*1e9))
            row['build_preparation']={'state':'preparing','until_ns':now+min(60_000_000_000,intent.cap_ms*1000000,task_remaining),
                'receipt':None,'release_intent':False,'release_sent':False,'acknowledged':False}
        if not self.store.insert(intent.launch_id,row):return self.reconcile(intent,permit)
        try:
            for role in ('tools','cli'):
                row=self._record(intent)
                if row['stop'] or self._expired(row):return self.terminate(intent,'deadline')
                def creating(r):
                    if r['terminal'] is not None or r['stop'] or r['ambiguous'] or self._expired(r) or r['roles'][role]['create']:self._fail()
                    r['roles'][role]['create']=True
                self._save(intent,creating) # FULL durable create intent before engine
                cid=self.engine.create(row['roles'][role]['spec'])
                if not re.fullmatch('[0-9a-f]{64}',cid):self._fail()
                def created(r):r['roles'][role]['id']=cid
                self._save(intent,created)
                self._inspect(intent,role) # full effective config before any start
            for role in ('tools','cli'):
                self._permit(intent,permit) # expiry after create/inspection waits
                self._watchdog_ready()
                if self.qualification(profile,intent) is not True:self._fail()
                row=self._record(intent)
                if row['stop'] or self._expired(row):return self.terminate(intent,'deadline')
                def starting(r):
                    self._permit(intent,permit)
                    e=r['roles'][role]
                    if (r['terminal'] is not None or r['stop'] or r['ambiguous'] or self._expired(r)
                            or not e['create'] or not e['id'] or e['start'] or e['started']):self._fail()
                    t=self.clock.monotonic_ns()
                    if r['started_ns'] is None:r['started_ns']=t
                    r['until_ns']=min(r['until_ns'],r['started_ns']+intent.cap_ms*1000000)
                    r['roles'][role]['start']=True
                self._save(intent,starting)
                current=self._record(intent)
                self._permit(intent,permit)
                if current['terminal'] is not None or current['stop'] or current['ambiguous'] or self._expired(current):self._fail()
                self.engine.start(row['roles'][role]['id'],intent.brief if role=='cli' else None)
                def started(r):r['roles'][role]['started']=True
                self._save(intent,started)
            if profile.profile_id=='claude-subscription-build-v1':self._progress_build(intent,permit)
            return self._observe(intent)
        except Exception:
            self._stop(intent,True)
            return self._observe(intent)

    def _inspect(self,intent,role):
        r=self._record(intent);entry=r['roles'][role];cid=entry['id']
        if cid is None:
            if not entry['create']:return None
            found=self.engine.find(entry['spec']['name'])
            if found is None:return None
            cid=found.get('id')
            if not isinstance(cid,str) or not re.fullmatch('[0-9a-f]{64}',cid):self._fail()
        info=self.engine.inspect(cid)
        if info.get('id')!=cid or info.get('spec')!=entry['spec']:self._fail()
        if entry['id'] is None:
            def discover(row):
                old=row['roles'][role]['id']
                if old is not None and old!=cid:self._fail()
                row['roles'][role]['id']=cid
            self._save(intent,discover)
        return info

    @boundary
    def reconcile(self,intent,permit=None):
        profile=self._intent(intent);r=self._record(intent)
        if r['terminal'] is not None:return self._decode(r['terminal'])
        if r['owner']!=self.session or r['boot']!=self.clock.boot_id:self._stop(intent,True)
        if permit is not None:
            until=self._permit(intent,permit)
            if self.qualification(profile,intent) is not True:self._stop(intent,True)
            else:
                def renew(row):
                    # An expired/stopped lease is irreversible, not revived.
                    if row['stop'] or self._expired(row):self._mark_stop(row);return
                    row['until_wall']=until
                    lease=self.clock.monotonic_ns()+int((until-self.clock.now().timestamp())*1e9)
                    cap=(row['started_ns']+intent.cap_ms*1000000) if row['started_ns'] is not None else row['until_ns']
                    row['until_ns']=min(lease,cap)
                self._save(intent,renew)
                if profile.profile_id=='claude-subscription-build-v1':
                    try:self._progress_build(intent,permit)
                    except Exception:self._stop(intent,True)
        return self._observe(intent)

    def _progress_build(self,intent,permit):
        row=self._record(intent);phase=row.get('build_preparation')
        if phase is None:self._fail()
        if phase['state']=='released':return
        if (phase['state']!='preparing' or row['owner']!=self.session or row['stop'] or row['ambiguous']
                or row['terminal'] is not None or self._expired(row) or self.clock.monotonic_ns()>=phase['until_ns']):
            self._stop(intent);return
        self._permit(intent,permit)
        receipt=self.engine.build_ready(row['roles']['cli']['id'])
        if receipt is None:return
        if not re.fullmatch('[0-9a-f]{64}',receipt):self._fail()
        # Fresh actual authority after preparation/readiness waits. This does not
        # extend task lifetime, phase maximum, budget or an expired lease.
        if self.qualification(self._intent(intent),intent) is not True:self._fail()
        self._watchdog_ready();self._permit(intent,permit)
        self.engine.release_build(row['roles']['cli']['id'],receipt)
        # The engine records receipt, release intent, GO and ACK in this row.
        # Anything short of an acknowledged release is not model-started.
        phase=self._record(intent).get('build_preparation')
        if (phase['state']!='released' or phase['receipt']!=receipt
                or not (phase['release_intent'] and phase['release_sent'] and phase['acknowledged'])):self._fail()

    def preparation_status(self,intent):
        row=self._record(intent);phase=row.get('build_preparation')
        if phase is None:return None
        if row['stop'] or row['ambiguous']:return 'stopped'
        return 'invocation_released' if phase['state']=='released' else 'preparing'

    @boundary
    def terminate(self,intent,reason):
        if reason not in ('stop','deadline','lease','authority','output','shutdown','restart','protocol'):self._fail()
        self._record(intent);self._stop(intent,reason=='restart')
        return self._observe(intent)

    def _normal_close(self,intent,infos,phase):
        """One persisted EOF attempt; polling never sleeps or extends its grace.

        A late EOF cannot restart a container. Unlike uncertain start, missing
        EOF acknowledgment may be resolved by original-ID exit/descendant proof.
        """
        submit=False
        def closing(r):
            nonlocal submit
            if r['terminal'] is not None or r['stop'] or r['ambiguous']:return
            if self._expired(r):self._mark_stop(r);return
            if self._phase(r)!=phase or not self._settled(r):return
            if r.get('closing_tools') is not None:
                if (not r['closing_tools'].get('settled') and self.clock.monotonic_ns()>=r['closing_tools']['until_ns']):
                    r['closing_tools']['failed']=True;self._mark_stop(r)
                return
            tool=infos['tools']
            if tool and tool.get('stopped') is True:return
            if tool is None or not callable(getattr(self.engine,'close_input',None)):
                self._mark_stop(r);return
            r['closing_tools']={'id':r['roles']['tools']['id'],'boot':r['boot'],
                'until_ns':min(self.clock.monotonic_ns()+1000000000,r['until_ns']),
                'attempted':True,'acknowledged':False,'settled':False,'failed':False}
            submit=True
        r=self._save(intent,closing)
        if submit:
            try:
                # Fresh ownership check, then current durable Stop/expiry after
                # inspection waits. Concurrent Stop never waits on this call.
                tool=self._inspect(intent,'tools');r=self._record(intent)
                close=r['closing_tools']
                if (r['terminal'] is not None or r['stop'] or r['ambiguous']
                        or self._expired(r) or self._phase(r)!=phase
                        or self.clock.monotonic_ns()>=close['until_ns']):
                    if r['terminal'] is None:self._stop(intent)
                elif tool is not None and not tool.get('stopped'):
                    self.engine.close_input(close['id'])
                    def acknowledged(row):row['closing_tools']['acknowledged']=True
                    self._save(intent,acknowledged)
            except Exception:
                # No replay: retain the original one-second deadline and inspect.
                pass
        try:infos['tools']=self._inspect(intent,'tools')
        except Exception:infos['tools']=None;self._stop(intent,True)
        def finish_close(row):
            close=row.get('closing_tools');tool=infos['tools']
            if close and not close.get('settled'):
                if self.clock.monotonic_ns()>=close['until_ns']:
                    close['failed']=True;self._mark_stop(row)
                elif (not close.get('failed') and tool and tool.get('stopped') is True
                      and tool.get('descendants_empty') is True and type(tool.get('exit_code')) is int):
                    close['settled']=True
            if self._expired(row):self._mark_stop(row,row['boot']!=self.clock.boot_id)
        r=self._save(intent,finish_close)
        return r

    def _at_rest(self,r,role,info):
        """The exit code of a container that can not run (again), NEVER_STARTED if it never ran, None while unproved.

        `r` was read before `info`. Docker starts a container only when asked, and each one is asked at most once."""
        e=r['roles'][role]
        if not e['start']:
            # `starting` is saved before the engine is asked, and refuses a stopped launch. A create whose answer is
            # still out is waited for, unless its launcher gave up or is gone.
            return self.c.NEVER_STARTED if r['stop'] and (e['id'] or not e['create'] or r['ambiguous']) else None
        if not info:return None
        if (info.get('stopped') is True and info.get('descendants_empty') is True and type(info.get('exit_code')) is int
                and (e['started'] or info.get('ran') is True)):return info['exit_code']
        return self.c.NEVER_STARTED if info.get('never_ran') is True and r['boot']!=self.clock.boot_id else None

    def _observe(self,intent):
        r=self._record(intent)
        if r['terminal'] is not None:return self._decode(r['terminal'])
        if self._expired(r):r=self._stop(intent,r['boot']!=self.clock.boot_id)
        preparing=r.get('build_preparation')
        if preparing and preparing['state']!='released' and self.clock.monotonic_ns()>=preparing['until_ns']:
            r=self._stop(intent)
        phase=self._phase(r)
        infos={};bad=unread=False
        for role in ('cli','tools'):
            try:infos[role]=self._inspect(intent,role)
            except Exception:infos[role]=None;bad=True
        # A clean CLI exit closes tools stdin first; emergency paths retain
        # immediate containment. Inspection mismatch stops only verified IDs.
        cli=infos['cli']
        if preparing and preparing['state']!='released' and infos['tools'] and infos['tools'].get('stopped'):r=self._stop(intent)
        if bad:r=self._stop(intent,True)
        stdout=stderr=b'';complete=False;truncated=False
        if cli is not None:
            try:
                stdout,stderr,complete,truncated=self.engine.logs(cli['id'],intent.output_limit_bytes)
                if type(stdout) is not bytes or type(stderr) is not bytes or type(complete) is not bool or type(truncated) is not bool:self._fail()
                if len(stdout)+len(stderr)>intent.output_limit_bytes:
                    stdout=stdout[:intent.output_limit_bytes];stderr=stderr[:max(0,intent.output_limit_bytes-len(stdout))];truncated=True;complete=False
                if truncated:r=self._stop(intent)
            except Exception:unread=True;complete=False;r=self._stop(intent,True)     # nothing about whether it runs
        if cli and cli.get('stopped') and r['roles']['cli']['started']:
            if (cli.get('exit_code')==0 and cli.get('descendants_empty') is True
                    and complete and not truncated and not bad and not unread):
                r=self._normal_close(intent,infos,phase)
            else:r=self._stop(intent)
        else:r=self._record(intent)
        if r['stop']:
            for role,info in list(infos.items()):
                if info is None:continue
                try:
                    # Fresh exact ownership check immediately before bounded stop.
                    self._inspect(intent,role);self.engine.stop(info['id']);infos[role]=self._inspect(intent,role)
                except Exception:infos[role]=None;bad=True
        r=self._record(intent)
        # The stopped snapshot above can be older than this row. A delayed
        # engine.start may have returned and set started=True in between.
        # Prove the containers again after that read. A stopped snapshot
        # cannot prove the late start will not arrive.
        fresh={}
        for role in ('cli','tools'):
            try:fresh[role]=self._inspect(intent,role)
            except Exception:fresh[role]=None;bad=True
        states=[];at_rest={}
        for role in ('cli','tools'):
            cid=r['roles'][role]['id'];info=fresh.get(role)
            if info is not None and info.get('id') not in (None,cid):info=None;bad=True
            code=at_rest[role]=self._at_rest(r,role,info)
            if cid:
                stopped=bool(info and info.get('stopped') is True and info.get('descendants_empty') is True and type(info.get('exit_code')) is int)
                if code is None and stopped:code=info['exit_code']
                states.append(self.c.ContainerState(role,cid,code is not None,code))
        # Contract accepts zero or two IDs, never a partial identity claim.
        containers=tuple(states) if len(states)==2 else ()
        closing=r.get('closing_tools')
        close_resolved=(closing is None or closing.get('settled') or closing.get('failed') or r['stop'])
        # Both containers exist before either is started, so one without an ID means that nothing ever ran.
        asked=any(e['start'] for e in r['roles'].values())
        ended=bool(all(code is not None for code in at_rest.values()) and (containers or not asked)
                   and not (bad and asked) and close_resolved and self._phase(r)==phase)
        state='terminated' if ended else 'running' if (containers and not r['stop'] and not r['ambiguous'] and all(e['started'] for e in r['roles'].values()) and not bad) else 'unknown'
        # Re-read complete final logs only after both containers proved stopped.
        if ended and not unread and self._settled(r):
            try:
                stdout,stderr,complete,truncated=self.engine.logs(r['roles']['cli']['id'],intent.output_limit_bytes)
                if type(stdout) is not bytes or type(stderr) is not bytes or type(complete) is not bool or type(truncated) is not bool or len(stdout)+len(stderr)>intent.output_limit_bytes:self._fail()
            except Exception:stdout=stderr=b'';complete=False;truncated=True
        elif ended:stdout=stderr=b'';complete=False
        timing=r['boot']==self.clock.boot_id and r['started_ns'] is not None
        obs=self.c.Observation(intent.launch_id,intent.digest,self.operator_id,self.clock.boot_id,r['sequence']+1,state,containers,
            r['started_ns'] if timing else None,self.clock.monotonic_ns() if timing and state=='terminated' else None,stdout,stderr,
            bool(complete and ended and not r['ambiguous'] and not r.get('closing_tools',{}).get('failed')),truncated)
        def observed(row):
            if row['terminal'] is not None:return
            row['sequence']+=1
            closing=row.get('closing_tools')
            if closing and not closing.get('settled') and self.clock.monotonic_ns()>=closing['until_ns']:
                closing['failed']=True
                self._mark_stop(row)
            # Concurrent monitors may advance sequence; use assigned durable value.
            doc=self._encode(obs);doc['sequence']=row['sequence']
            if row['ambiguous']:doc['logs_complete']=False
            if (self._phase(row)!=phase or (row['ambiguous'] and not r['ambiguous'] and doc['state']=='terminated')
                    or (row['stop'] and doc['state']=='running')):
                doc['state']='unknown';doc['ended_ns']=None;doc['logs_complete']=False
            if closing and (closing.get('failed') or not closing.get('settled')):
                doc['logs_complete']=False
            row['observation']=doc
            if doc['state']=='terminated':row['terminal']=doc
        saved=self._save(intent,observed)
        return self._decode(saved['observation'])

    @staticmethod
    def _encode(obs):
        doc=asdict(obs)
        for k in ('stdout','stderr'):doc[k]=base64.b64encode(doc[k]).decode()
        return doc

    def _decode(self,doc):
        d=dict(doc)
        for k in ('stdout','stderr'):d[k]=base64.b64decode(d[k],validate=True)
        d['containers']=tuple(self.c.ContainerState(**c) for c in d['containers'])
        return self.c.Observation(**d)

    def _watchdog_ready(self):
        """A beat of the last second from a living watchdog. One that is only late is waited for, two seconds at most:
        the caller checks permit and expiry again afterwards, so the wait never lets anything start late."""
        import os
        end=time.monotonic()+2
        while True:
            beat=self.store.heartbeat()
            if beat is None or beat['boot']!=self.clock.boot_id or beat['pid']==os.getpid():self._fail()
            try:os.kill(beat['pid'],0)
            except OSError:self._fail()
            age=self.clock.monotonic_ns()-beat['ns']
            if 0<=age<=1000000000:return
            if age<0 or time.monotonic()>=end:self._fail()
            time.sleep(.02)

    def watchdog_once(self):
        """Separate supervisor process, same trusted store/engine, never launches."""
        import os
        self.store.heartbeat({'boot':self.clock.boot_id,'pid':os.getpid(),'ns':self.clock.monotonic_ns()})
        for row in self.store.active():
            intent=self.c.LaunchIntent(**row['intent'])
            self._observe(intent)
