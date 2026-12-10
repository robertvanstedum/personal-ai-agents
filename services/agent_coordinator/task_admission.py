"""Canonical TaskService assignment -> qualified job-start composition.

No task controller, qualifier registry, provider or caller-selected mapping.
All mapping/credentials/policy/qualification sources are trusted constructor
inputs. Journal writer exclusion spans the caller's actual PG commit.
"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from types import SimpleNamespace
import os
import stat
import threading

from core.agent_publisher.enrolled import assignment
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.agent_directory import AgentDirectory
from core.minimoi_actions.directory_admission import DirectoryAdmission
from core.mc_tools.qualified_admission import AdmissionTarget, QualifiedAdmission, Qualification, AdmissionRefused
from services.partnership_tasks.journal import Journal
from .local_gate import file_lock


class TaskJournalGuard:
    """Same thread+OS writer lock as Journal, bounded and reentrant per thread."""
    def __init__(self, journal, *, timeout_s=.5, max_bytes=4*1024*1024, max_files=1000):
        if not .01 <= timeout_s <= 3 or not 1 <= max_files <= 10000 or not 1024 <= max_bytes <= 16*1024*1024:
            raise ValueError('invalid journal bounds')
        self.journal,self.timeout_s,self.max_bytes,self.max_files=journal,timeout_s,max_bytes,max_files
        self._held=threading.local()

    def __getstate__(self):
        j=self.journal
        return (str(j.root),j._schema,j._clock,j._doc_dirs,self.timeout_s,self.max_bytes,self.max_files)

    def __setstate__(self, state):
        root,schema,clock,dirs,timeout,limit,count=state
        self.__init__(Journal(root,result_schema=schema,clock=clock,doc_dirs=dirs),
                      timeout_s=timeout,max_bytes=limit,max_files=count)

    def require_held(self):
        if not getattr(self._held,'depth',0):
            raise AdmissionRefused('task_guard_required')

    def _bounded(self):
        count=0
        # Validate bounded input under the actual writer lock, before _refresh.
        for folder in ('journal',*self.journal._doc_dirs):
            path=self.journal.root/folder
            if path.is_symlink():raise AdmissionRefused('task_store_bounds')
            if not path.exists():continue
            if not path.is_dir():raise AdmissionRefused('task_store_bounds')
            with os.scandir(path) as entries:
                for entry in entries:
                    count+=1
                    info=entry.stat(follow_symlinks=False)
                    if count>self.max_files or not stat.S_ISREG(info.st_mode) or info.st_size>self.max_bytes:
                        # Never open a FIFO/device/socket/directory via _refresh.
                        raise AdmissionRefused('task_store_bounds')

    @contextmanager
    def __call__(self):
        depth=getattr(self._held,'depth',0)
        if depth:
            self._held.depth=depth+1
            try:yield
            finally:self._held.depth=depth
            return
        if not self.journal._thread_lock.acquire(timeout=self.timeout_s):
            raise AdmissionRefused('task_lock_busy')
        try:
            try:
                with file_lock(str(self.journal.root/'journal/.lock'),self.timeout_s,create=False):
                    self._bounded();self.journal._refresh();self._held.depth=1
                    try:yield
                    finally:self._held.depth=0
            except TimeoutError:
                raise AdmissionRefused('task_lock_busy') from None
        finally:self.journal._thread_lock.release()


@dataclass(frozen=True)
class TaskJobMapping:
    target: AdmissionTarget
    control_version: str
    data_scope: str

    def __post_init__(self):
        import re
        if (type(self.target) is not AdmissionTarget or self.target.role!='author'
                or re.fullmatch(r'[0-9]+:[0-9]+',self.control_version or '') is None
                or not self.data_scope or len(self.data_scope)>200):
            raise ValueError('invalid trusted task mapping')


class CanonicalTaskAdmissions:
    def __init__(self, *, pin, principal, journal, mappings, credentials, policy, qualified,directory=None,directory_mappings=None):
        if not all(callable(x) for x in (credentials,policy,qualified)):
            raise ValueError('trusted credentials/policy/qualification sources required')
        records=tuple(mappings)
        if len(records)>1000 or any(type(m) is not TaskJobMapping or m.target.principal!=principal for m in records):
            raise ValueError('invalid trusted mappings')
        self.mappings={m.target.proposal_id:m for m in records}
        if len(self.mappings)!=len(records):raise ValueError('duplicate proposal mapping')
        self.pin,self.principal=pin,principal
        self.guard=TaskJournalGuard(journal)
        self.credentials,self.policy,self.qualified=credentials,policy,qualified
        if (directory is None)!=(directory_mappings is None) or (directory is not None and
                (type(directory) is not AgentDirectory or type(directory_mappings) is not dict)):
            raise ValueError('invalid directory mapping configuration')
        self.directory=directory;self.directory_mappings=dict(directory_mappings or {})
        for key,route in self.directory_mappings.items():
            if type(key) is not tuple or len(key)!=2 or key[0] not in self.mappings or type(route) is not DirectoryAdmission:
                raise ValueError('invalid directory mapping')
            m=self.mappings[key[0]]
            if (route.principal,route.task_id,route.mode,route.role,route.conversation,route.context_work_id)!=(
                    principal,m.target.assigned_task_id,key[1],'author' if key[1]=='execute' else 'verifier',
                    m.target.conversation,m.target.context_work_id):raise ValueError('directory mapping scope')

    def directory_mapping(self,mapping,mode):
        if self.directory is None:return None
        route=self.directory_mappings.get((mapping.target.proposal_id,mode))
        if route is None:raise AdmissionRefused('qualified_directory_mapping_missing')
        from .installed_admission import StoredQualifications
        if not isinstance(self.qualified,StoredQualifications) or route.profile_ref!=self.qualified.requirement(mapping,mode).profile:
            raise AdmissionRefused('qualified_directory_profile')
        return route

    def _assignment(self, mapping, mode):
        self.guard.require_held()
        role='publisher' if mode=='execute' else 'verifier'
        pub=SimpleNamespace(task_id=mapping.target.assigned_task_id,environment=self.pin.environment,
                            control_version=mapping.control_version)
        try:
            import re
            if re.fullmatch(r'[A-Za-z0-9_-]+',pub.task_id) is None:raise AdmissionRefused('task_scope')
            task=self.guard.journal.read('tasks/'+pub.task_id+'.json')
            if mode=='execute':
                from services.partnership_tasks.question_service import pending_resume
                from services.partnership_tasks.journal import Refused
                try:
                    if pending_resume(self.guard.journal,task):raise AdmissionRefused('question_resume_pending')
                except Refused:
                    raise AdmissionRefused('question_ancestry_invalid') from None
            seat,reference=assignment(self.guard.journal,pub,role,mapping.data_scope,executing=mode=='execute')
            if mode=='execute':
                chain=[task]
                if task.get('parent_ref'):
                    chain.append(self.guard.journal.read('tasks/'+task['parent_ref']+'.json'))
                if any(t.get('waiting') and t['waiting'].get('reason')=='lead_unavailable' for t in chain):
                    raise AdmissionRefused('task_lead_blocked')
                if any(t['state'] in ('completed','failed','canceled','rejected') for t in chain):
                    raise AdmissionRefused('task_terminal')
                if task['state']!='working':
                    raise AdmissionRefused('task_not_working')
        except ValueError as exc:
            # Publisher contract errors are fixed safe vocabulary, not DB errors.
            raise AdmissionRefused(str(exc)) from None
        return seat,reference

    def build(self, proposal_id, operation_id, *, mode):
        """Called by trusted route, under outer guard, never from worker mapping JSON."""
        self.guard.require_held()
        m=self.mappings.get(str(proposal_id))
        if m is None or m.target.operation_id!=str(operation_id):
            raise AdmissionRefused('qualified_mapping_missing')
        seat,reference=self._assignment(m,mode)
        target=replace(m.target,role='author' if mode=='execute' else 'verifier',assignment_ref=reference,
                       task_control_version=m.control_version,task_data_scope=m.data_scope)
        credential=self.credentials(m,mode,seat,reference)
        if not isinstance(credential,tuple) or len(credential)!=2 or not all(isinstance(x,str) and x for x in credential):
            raise AdmissionRefused('qualified_credentials_missing')
        token,binding_reference=credential
        return QualifiedAdmission(pin=self.pin,target=target,token=token,binding_reference=binding_reference,
            resolve=self.resolve,outer_guard=self.guard,directory=self.directory,directory_admission=self.directory_mapping(m,mode))

    def resolve(self, conn, target, subject, context, mode):
        self.guard.require_held()
        m=self.mappings.get(target.proposal_id)
        if m is None:raise AdmissionRefused('qualified_mapping_missing')
        seat,reference=self._assignment(m,mode)
        expected=replace(m.target,role='author' if mode=='execute' else 'verifier',assignment_ref=reference,
                         task_control_version=m.control_version,task_data_scope=m.data_scope)
        if target!=expected or subject.actor_id!=seat or subject.assignment_ref!=reference:
            raise AdmissionRefused('task_assignment_changed')
        if mode=='execute' and seat!='mc':
            # Existing exact owner-command issuer is MC, not artifact holder.
            raise AdmissionRefused('task_control_actor_mismatch')
        self.check_controls(conn,m,mode)
        if self.policy(conn,m,mode)!=target.policy_version:
            raise AdmissionRefused('task_policy_changed')
        self.directory_mapping(m,mode)
        qualify=getattr(self.qualified,'for_mapping',None)
        observed=(qualify(conn,self.pin,subject,mode,m) if qualify is not None
                  else self.qualified(conn,self.pin,subject,mode))
        if observed is not True:
            raise AdmissionRefused('task_qualification_missing')
        expiry=getattr(self.qualified,'expiry',None)
        until=min(context.expires_at,expiry(conn,subject)) if expiry is not None else context.expires_at
        return Qualification(target,subject,until,subject.qualification_ref,True)

    def check_controls(self,conn,mapping,mode):
        """Current ancestry and actual requested executor, never MC identity alone.

        Journal exclusion spans this borrowed transaction. Outcome reconciliation
        remains permitted after Stop; it must not start or resume execution.
        """
        self.guard.require_held()
        if mode=='reconcile':return
        if mode!='execute':raise AdmissionRefused('control_mode_invalid')
        import re
        from core.minimoi_actions.scoped_control import ScopedControls,ExecutionScope
        from core.minimoi_actions.receipts import _cursor
        from core.mc_tools.job_starts import request
        target=mapping.target
        seat,_=self._assignment(mapping,mode)
        chain=[];current=target.assigned_task_id
        while current:
            if (len(chain)>=65 or current in chain or
                    re.fullmatch(r'[A-Za-z0-9_-]+',current) is None):
                raise AdmissionRefused('control_ancestry_invalid')
            task=self.guard.journal.read('tasks/'+current+'.json')
            if not task or (task['environment'],task['data_scope'])!=(self.pin.environment,mapping.data_scope):
                raise AdmissionRefused('control_ancestry_invalid')
            if not chain:holder=task['holder']
            chain.append(current);current=task.get('parent_ref')
        with _cursor(conn) as cur:
            cur.execute('''SELECT * FROM guild.mc_tool_proposals WHERE proposal_id=%s AND operation_id=%s
                AND principal_id=%s AND environment=%s''',
                (target.proposal_id,target.operation_id,self.principal,self.pin.environment))
            proposal=cur.fetchone()
        if proposal is None or request(proposal).arguments_sha256!=target.request_digest:
            raise AdmissionRefused('control_proposal_changed')
        agent=proposal['payload'].get('agent')
        try:
            # The canonical holder, accountable lead and requested job agent may
            # differ. A stopped seat in any of those roles prevents a new job.
            for actor in sorted(set((seat,holder,agent))):
                ScopedControls().check(conn,self.pin,ExecutionScope(self.principal,
                    target.assigned_task_id,actor,tuple(chain[1:])))
        except ActionContractError as exc:
            raise AdmissionRefused(str(exc)) from None
        except (TypeError,ValueError):
            raise AdmissionRefused('control_scope_invalid') from None


@dataclass(frozen=True)
class QualifiedJobResolver:
    """Per-proposal composition over the existing local resolver; no new scheduler."""
    local: object
    admissions: CanonicalTaskAdmissions

    @property
    def config(self):return self.local.config
    def transaction_guard(self):return self.admissions.guard()
    def handler(self,connect):return self.local.handler(connect)

    def handler_for(self,connect,proposal,operation):
        from core.minimoi_actions.receipts import _cursor
        if ((self.config.installation,self.config.environment,self.config.principal) !=
                (self.admissions.pin.installation,self.admissions.pin.environment,self.admissions.principal)):
            raise AdmissionRefused('qualified_resolver_scope')
        with self.transaction_guard():
            conn=connect()
            try:
                with conn,_cursor(conn) as cur:
                    cur.execute('''SELECT p.*,r.state AS receipt_state FROM guild.mc_tool_proposals p
                        LEFT JOIN guild.mc_action_receipts r ON r.operation_id=p.operation_id
                         AND r.principal_id=p.principal_id AND r.environment=p.environment
                        WHERE p.proposal_id=%s AND p.operation_id=%s AND p.principal_id=%s AND p.environment=%s''',
                        (proposal,operation,self.config.principal,self.config.environment))
                    p=cur.fetchone()
                    if p is None:raise AdmissionRefused('qualified_mapping_missing')
                    handler=self.local.handler(connect)
                    if p.get('qualified_admission') is None and p['state']=='confirmed':
                        return handler # existing legacy admission remains its original route
                    mode='execute' if p['receipt_state'] in (None,'prepared') else 'reconcile'
                    admission=self.admissions.build(proposal,operation,mode=mode)
                    try:
                        admission.check_proposal(p)
                    except ActionContractError as exc:
                        if str(exc) not in ('qualified_requirement_mismatch','qualified_requirement_missing','qualified_proposal_mismatch'):
                            raise
                        raise AdmissionRefused(str(exc)) from None
                    handler.admission=admission
                    return handler
            finally:conn.close()
