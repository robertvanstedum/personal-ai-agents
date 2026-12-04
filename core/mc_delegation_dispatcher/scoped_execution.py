"""Trusted canonical Journal/installation/Stop adapter; not a request API.

Host authentication supplies the resolver's runner selector. Resolver must use real
issuer records, never tool-family/heartbeat assertions. No permissive default.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import hashlib
import json
import re

from core.minimoi_actions.context import ActionContractError

GATE=0x4D435343
_MODE=ContextVar('dispatcher_transaction_mode',default='execute')


def need(ok,code):
    if not ok:raise ActionContractError(code)


def mode(value):
    """Internal hardcoded method classification, never taken from request JSON."""
    def decorate(fn):
        @wraps(fn)
        def call(*args,**kwargs):
            token=_MODE.set(value)
            try:return fn(*args,**kwargs)
            finally:_MODE.reset(token)
        return call
    return decorate


def scope_key(principal,environment):
    return json.dumps([principal,environment],separators=(',',':'))


def gate(cur,principal,environment,*,exclusive=False):
    name='pg_advisory_xact_lock' if exclusive else 'pg_advisory_xact_lock_shared'
    cur.execute(f'SELECT {name}(%s,hashtext(%s))',(GATE,scope_key(principal,environment)))


def assignment_ref(task,role,seat):
    rows=[r for r in task.get('assignments',()) if r.get('role')==role and r.get('seat')==seat and r.get('to_revision') is None]
    need(len(rows)==1,'dispatcher_worker_assignment_missing')
    raw=json.dumps({'schema':'dispatcher-executor-assignment/1','task':task['task_id'],
        'environment':task['environment'],'data_scope':task['data_scope'],'assignment':rows[0]},sort_keys=True,separators=(',',':')).encode()
    return 'sha256:'+hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True,repr=False)
class WorkerCredential:
    token: str
    runner_id: str
    seat: str
    assignment_role: str
    runtime_id: str
    instance_id: str
    policy_version: str


class JournalDispatcherScope:
    def __init__(self,service,*,pin,principal,data_scope,worker_resolver,enrollments=None):
        from services.partnership_tasks.service import TaskService
        from core.minimoi_actions.installation import EpochPin
        from core.minimoi_actions.enrollment import EnrollmentStore
        need(type(service) is TaskService and type(pin) is EpochPin and callable(worker_resolver),'dispatcher_scope_configuration')
        need(pin.environment==service.environment,'dispatcher_environment_mismatch')
        self.service,self.pin,self.principal,self.data_scope=service,pin,principal,data_scope
        self.resolve_worker=worker_resolver
        need(enrollments is None or (type(enrollments) is EnrollmentStore and enrollments.pin==pin
             and enrollments.directory is not None),'dispatcher_enrollment_configuration')
        self.enrollments=enrollments if enrollments is not None else EnrollmentStore()
        self._checks=ContextVar('dispatcher_expiry_'+str(id(self)),default=None)
        self._held=ContextVar('dispatcher_journal_'+str(id(self)),default=False)

    @contextmanager
    def guard(self):
        if self._held.get():
            yield
            return
        journal=self.service.journal
        with journal._locked():
            journal._refresh()
            token=self._held.set(True)
            try:yield
            finally:self._held.reset(token)

    def through_root_admission(self,root_adapter,store,operation_id,bundle_digest,task_id,fence,attempt,admit):
        """Host wiring bridge: borrow only the actual known root adapter's callback.
        Existing HarnessDispatcher._admit may be the trusted admit callback; this
        wrapper is not an ingress proof or a caller-asserted lock-held boolean.
        """
        from services.partnership_tasks.root_admission import JournalRootAdmission
        need(type(root_adapter) is JournalRootAdmission and root_adapter.service is self.service,'dispatcher_journal_mismatch')
        def borrowed(ob,proof):
            token=self._held.set(True)
            try:return admit(ob,proof)
            finally:self._held.reset(token)
        return root_adapter.run(store,operation_id,bundle_digest,task_id,fence,attempt,borrowed)

    @contextmanager
    def transaction_checks(self,conn,*,retain=False):
        parent=self._checks.get()
        checks=[]; token=self._checks.set(checks)
        try:
            yield
            # Already-owned enrollment rows: no new lock order. DB clock is
            # sampled again after every downstream route/grant/receipt wait.
            for selected,expected in checks:
                task,_=self.task(expected['task_id'])
                current=self.resolve_worker(conn,task,selected.runner_id)
                need(type(current) is WorkerCredential and current==selected,'dispatcher_worker_changed')
                self.enrollments.authenticate(conn,self.pin,selected.token,**expected)
            if retain and parent is not None:parent.extend(checks)
        finally:self._checks.reset(token)

    def check_transaction(self,conn,store):
        from core.minimoi_actions.installation import InstallationAuthority
        need(self._held.get(),'dispatcher_journal_not_held')
        need((store.principal,store.environment)==(self.principal,self.pin.environment),'dispatcher_scope_mismatch')
        InstallationAuthority().check(conn,self.pin,execute=_MODE.get()=='execute')

    def task(self,task_id):
        need(self._held.get(),'dispatcher_journal_not_held')
        chain=[];task=None;current=task_id
        while current:
            need(type(current) is str and re.fullmatch(r'[A-Za-z0-9_-]+',current) and current not in chain and len(chain)<65,'dispatcher_ancestry_invalid')
            row=self.service.journal.read('tasks/'+current+'.json')
            need(row is not None and row['task_id']==current and row['environment']==self.pin.environment and row['data_scope']==self.data_scope,'dispatcher_task_scope')
            need((row.get('waiting') or {}).get('reason')!='lead_unavailable','dispatcher_lead_unavailable')
            need(row['state'] in ('submitted','working'),'dispatcher_task_not_executable')
            chain.append(current)
            if task is None:task=row
            current=row.get('parent_ref')
        return task,tuple(chain[1:])

    def check_item(self,cur,store,item,runner_id=None):
        from core.minimoi_actions.scoped_control import ScopedControls, ExecutionScope
        from core.minimoi_actions.installation import InstallationAuthority
        need(self._held.get(),'dispatcher_journal_not_held')
        InstallationAuthority().check(cur.connection,self.pin,execute=True)
        if item.get("grant_id") is not None:
            InstallationAuthority().check_grant(cur.connection,self.pin,str(item["grant_id"]),store.principal)
        card=item.get('card_id')
        need(type(card) is str and bool(card),'dispatcher_task_unmapped')
        cur.execute("""SELECT task_id,digest,fence FROM guild.mc_task_operations
            WHERE principal=%s AND environment=%s AND card_id=%s AND kind='admit_bundle' AND applied""",
            (store.principal,store.environment,card))
        rows=cur.fetchall();need(len(rows)==1,'dispatcher_task_unmapped')
        task,ancestors=self.task(rows[0]['task_id'])
        need(task['fence_generation']==rows[0]['fence'],'dispatcher_task_fenced')
        # Actual exact current task/card evidence, not a parsed job ID.
        card_fact=(item.get('facts') or {}).get('card') or {}
        if card_fact.get('digest') is not None:
            need(card_fact['digest']==rows[0]['digest'],'dispatcher_card_digest_mismatch')
        selected=self.resolve_worker(cur.connection,task,runner_id)
        need(type(selected) is WorkerCredential and (runner_id is None or selected.runner_id==runner_id),'dispatcher_worker_unresolved')
        need(selected.assignment_role in ('holder','verifier','delegate','contributor','duty'),'dispatcher_worker_role_invalid')
        reference=assignment_ref(task,selected.assignment_role,selected.seat)
        subject=self.enrollments.authenticate(cur.connection,self.pin,selected.token,principal=store.principal,
            task_id=task['task_id'],role='executor',assignment_ref=reference,policy_version=selected.policy_version)
        need((subject.actor_id,subject.runtime_id,subject.instance_id)==(selected.seat,selected.runtime_id,selected.instance_id),'dispatcher_worker_identity_mismatch')
        holder=self._seat(task,'holder')
        lead_task=task if not ancestors else self.service.journal.read('tasks/'+ancestors[0]+'.json')
        lead=self._seat(lead_task,'lead')
        for seat in sorted({selected.seat,holder,lead}):
            ScopedControls().check(cur.connection,self.pin,ExecutionScope(store.principal,task['task_id'],seat,ancestors))
        # Resolver and enrollment row waits cannot bypass a concurrent revoke:
        # authority locks remain held; re-evaluate expiry after every wait.
        self.enrollments.authenticate(cur.connection,self.pin,selected.token,principal=store.principal,
            task_id=task['task_id'],role='executor',assignment_ref=reference,policy_version=selected.policy_version)
        checks=self._checks.get()
        need(checks is not None,'dispatcher_transaction_required')
        checks.append((selected,dict(principal=store.principal,task_id=task['task_id'],
            role='executor',assignment_ref=reference,policy_version=selected.policy_version)))
        return task['task_id']

    @staticmethod
    def _seat(task,role):
        rows=[r for r in task.get('assignments',()) if r.get('role')==role and r.get('to_revision') is None]
        need(len(rows)==1 and rows[0]['seat']==task[role],'dispatcher_assignment_stale')
        return rows[0]['seat']

    def activate(self,connect):
        """Operator-only explicit cutover; never called at startup or by worker API."""
        from core.minimoi_actions.installation import InstallationAuthority
        with self.guard():
            conn=connect()
            try:
                need(not conn.autocommit and conn.get_transaction_status()==0,'dispatcher_transaction_required')
                with conn,conn.cursor() as cur:
                    cur.execute('SHOW transaction_isolation')
                    need(cur.fetchone()[0]=='read committed','dispatcher_isolation_required')
                    gate(cur,self.principal,self.pin.environment,exclusive=True)
                    InstallationAuthority().check(conn,self.pin,execute=True)
                    cur.execute('SELECT installation FROM guild.mc_dispatcher_cutovers WHERE principal_id=%s AND environment=%s',(self.principal,self.pin.environment))
                    old=cur.fetchone()
                    if old:
                        need(old[0]==self.pin.installation,'dispatcher_cutover_conflict')
                        return 'already_active'
                    cur.execute('INSERT INTO guild.mc_dispatcher_cutovers(principal_id,environment,installation,activated_epoch) VALUES(%s,%s,%s,%s)',
                        (self.principal,self.pin.environment,self.pin.installation,self.pin.epoch))
                    return 'activated'
            finally:conn.close()
