"""Explicit trusted executor enrollment; no listener, startup issuance or grants.

Compose with the door's actual host inventory and operator-installed exact task
mapping. Credential files belong only to the controller OS identity. This module
never observes/qualifies a runtime itself or infers seats from tool families.
"""
from dataclasses import dataclass
import copy
import os
from pathlib import Path
import stat
from datetime import datetime
import json
import re
from types import SimpleNamespace,MappingProxyType

from core.mc_delegation_dispatcher.scoped_execution import JournalDispatcherScope,WorkerCredential,assignment_ref,gate,need
from core.minimoi_actions.binding_store import BindingStore
from core.minimoi_actions.enrollment import Subject,EnrollmentStore
from core.minimoi_actions.agent_directory import AgentDirectory,SessionIdentity
from core.minimoi_actions.installation import InstallationAuthority
from core.minimoi_actions.scoped_control import ScopedControls,ExecutionScope
from services.agent_coordinator.installed_admission import private_json,CurrentPolicy,StoredQualifications,Requirement


@dataclass(frozen=True)
class ExecutorMapping:
    task_id: str
    host_id: str
    assignment_role: str
    seat: str
    proposal_id: str
    conversation: str
    work_id: str
    policy_version: str
    descriptor_path: str
    credential_path: str
    parent_session_id: str | None = None
    work_kind: str | None = None
    operation: str | None = None

    @property
    def target(self):
        # Existing StoredQualifications selects the explicit proposal requirement.
        return SimpleNamespace(proposal_id=self.proposal_id)


@dataclass(frozen=True,repr=False)
class ExecutorSnapshot:
    subject: Subject
    credential_id: str
    binding_reference: str
    parent: SessionIdentity | None
    card_resolution: object
    requirement: Requirement
    expires_at: datetime
    checked_at: datetime


class ExecutorAdmissions:
    def __init__(self,service,*,pin,principal,data_scope,hosts,mappings,policy,qualified,directory=None,
                 continuation_verifier=None):
        need(type(policy) is CurrentPolicy and type(qualified) is StoredQualifications,'executor_authority_required')
        need(policy.environment==pin.environment,'executor_environment_mismatch')
        need(type(hosts) is dict and bool(hosts) and all(type(k) is str and re.fullmatch(r'[A-Za-z0-9._-]{1,56}',k)
            and type(v) is str and re.fullmatch('[0-9a-f]{64}',v) for k,v in hosts.items())
            and len(set(hosts.values()))==len(hosts),'executor_host_inventory_invalid')
        need(directory is None or type(directory) is AgentDirectory,'executor_directory_required')
        records=tuple(mappings)
        need(0<len(records)<=1000 and all(type(m) is ExecutorMapping for m in records),'executor_mapping_invalid')
        need(len({m.task_id for m in records})==len(records),'executor_mapping_ambiguous')
        for m in records:
            need(m.host_id in hosts and m.assignment_role in ('holder','verifier','delegate','contributor','duty')
                and all(type(x) is str and bool(x) for k,x in vars(m).items()
                        if k not in ('parent_session_id','work_kind','operation')),'executor_mapping_invalid')
            need((directory is None and m.parent_session_id is None and m.work_kind is None and m.operation is None)
                 or (directory is not None and type(m.parent_session_id) is str
                     and m.work_kind=='task' and m.operation in ('delegate.start_research','delegate.start_build')),'executor_directory_mapping')
            qualified.requirement(m,'execute')
        self.pin,self.principal=pin,principal
        self.directory,self.data_scope=directory,data_scope
        self.enrollments=EnrollmentStore(directory=directory,pin=pin) if directory is not None else EnrollmentStore()
        self.policy,self.qualified=policy,qualified
        self.hosts=hosts  # SAME trusted inventory object supplied to server.answer.
        self._host_pin=dict(hosts)
        self._mappings={m.task_id:m for m in records}
        self._descriptors={m.task_id:private_json(m.descriptor_path,16384) for m in records}
        self._credentials={}
        # Owner-question resumes use the same mapping, credential file and
        # authority checks as ordinary work. Without a trusted continuation
        # verifier the scope refuses every question continuation.
        self.scope=JournalDispatcherScope(service,pin=pin,principal=principal,data_scope=data_scope,worker_resolver=self.resolve,
            enrollments=self.enrollments if directory is not None else None,
            question_worker_resolver=self.resolve_question,continuation_verifier=continuation_verifier)

    def _identity(self,task_id,question=None):
        need(self.scope._held.get(),'dispatcher_journal_not_held')
        m=self._mappings.get(task_id)
        need(m is not None,'executor_mapping_missing')
        need(self.hosts.get(m.host_id)==self._host_pin[m.host_id],'executor_host_changed')
        if question is None:task,ancestors=self.scope.task(task_id)
        else:
            # Exact canonical question binding: waiting before ACK, or the
            # pending-resume barrier's own task after it. Rereads the Journal.
            task,ancestors=self.scope.question_task(question)
            need(task['task_id']==task_id,'executor_task_changed')
        descriptor=private_json(m.descriptor_path,16384)
        need(descriptor==self._descriptors[task_id],'executor_descriptor_changed')
        fields={'runtime_id','instance_id','session_key','run_id','dispatch_id','generation',
                'qualification_ref','family','failure_domain','binding_reference'}
        need(set(descriptor)==fields,'executor_descriptor_invalid')
        reference=assignment_ref(task,m.assignment_role,m.seat)
        who=Subject(principal=self.principal,task_id=task_id,role='executor',actor_id=m.seat,
            assignment_ref=reference,policy_version=m.policy_version,
            **{k:v for k,v in descriptor.items() if k!='binding_reference'})
        return m,task,ancestors,who,descriptor['binding_reference']

    def _authorities(self,conn,m,task,ancestors,who,binding):
        InstallationAuthority().check(conn,self.pin,execute=True)
        holder=self.scope._seat(task,'holder')
        lead_task=task if not ancestors else self.scope.service.journal.read('tasks/'+ancestors[0]+'.json')
        lead=self.scope._seat(lead_task,'lead')
        for seat in sorted({m.seat,holder,lead}):
            ScopedControls().check(conn,self.pin,ExecutionScope(self.principal,task['task_id'],seat,ancestors))
        parent=None;parent_expiry=None;resolution=None
        bindings=BindingStore(None)
        if self.directory is not None:
            parent,parent_expiry=self.directory.check_session(conn,self.pin,self.principal,m.parent_session_id,
                runtime_id=who.runtime_id,instance_id=who.instance_id,session_key=who.session_key,
                seat_id=who.actor_id,work_kind=m.work_kind)
            resolution=self.directory.resolve(conn,self.pin,self.principal,m.seat,parent.card_revision,
                work_kind=m.work_kind,operation=m.operation,read_scopes=(self.data_scope,))
            card=self.directory.read_card(conn,self.pin,self.principal,m.seat,parent.card_revision,read_scopes=(self.data_scope,))['card']
            need(resolution['profile_ref']==self.qualified.requirement(m,'execute').profile
                 and card['host_ref']==m.host_id,'executor_directory_route')
            resolution=dict(resolution,host_ref=card['host_ref'],work_kind=m.work_kind,operation=m.operation)
            bindings=BindingStore(None,directory=self.directory,pin=self.pin,principal=self.principal,
                parent_session_id=m.parent_session_id,work_kind=m.work_kind)
        context=bindings.borrowed_context(conn,binding,who.runtime_call(self.pin.environment))
        need((context.principal_id,context.environment,context.conversation_id,context.work_id,context.policy_version)==
            (self.principal,self.pin.environment,m.conversation,m.work_id,m.policy_version),'executor_context_mismatch')
        need(self.policy(conn,m,'execute')==m.policy_version,'executor_policy_changed')
        need(self.qualified.for_mapping(conn,self.pin,who,'execute',m) is True,'executor_qualification_missing')
        expiry=min(context.expires_at,self.qualified.expiry(conn,who))
        if parent_expiry is not None:expiry=min(expiry,parent_expiry)
        with conn.cursor() as cur:cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
        need(expiry>now,'executor_authority_expired')
        return expiry,parent,resolution

    def _file_scope(self,m,who,binding):
        scope=dict(installation=self.pin.installation,environment=self.pin.environment,restore_epoch=self.pin.epoch,
            principal=self.principal,task_id=m.task_id,host_id=m.host_id,runner_id=m.host_id+':runner',
            assignment_role=m.assignment_role,actor_id=m.seat,assignment_ref=who.assignment_ref,
            runtime_id=who.runtime_id,instance_id=who.instance_id,policy_version=m.policy_version,binding_reference=binding)
        if self.directory is not None:
            scope.update(parent_session_id=m.parent_session_id,work_kind=m.work_kind,operation=m.operation)
        return scope

    def issue(self,conn,task_id,*,expires_at):
        """Operator-only borrowed transaction; caller already holds scope.guard.

        Returns credential and private-file document; caller must durably store
        ONLY under controller identity and commit, or discard/revoke on failure.
        No DB plaintext replay, no creation of bindings/qualification/work grants.
        """
        need(isinstance(expires_at,datetime) and expires_at.utcoffset() is not None,'executor_expiry_invalid')
        need(not conn.autocommit and conn.get_transaction_status()==0,'executor_idle_transaction_required')
        need(self.scope._held.get(),'dispatcher_journal_not_held')
        with conn.cursor() as cur:
            cur.execute('SHOW transaction_isolation')
            need(cur.fetchone()[0]=='read committed','dispatcher_isolation_required')
            gate(cur,self.principal,self.pin.environment)
            cur.execute('SELECT installation FROM guild.mc_dispatcher_cutovers WHERE principal_id=%s AND environment=%s',(self.principal,self.pin.environment))
            marker=cur.fetchone()
            need(marker is None or marker[0]==self.pin.installation,'dispatcher_cutover_conflict')
        m,task,ancestors,who,binding=self._identity(task_id)
        maximum,_,_=self._authorities(conn,m,task,ancestors,who,binding)
        need(expires_at<=maximum,'executor_expiry_invalid')
        issued=self.enrollments.issue(conn,self.pin,who,expires_at=expires_at,parent_session_id=m.parent_session_id)
        need(expires_at<=self._authorities(conn,m,task,ancestors,who,binding)[0],'executor_expiry_invalid')
        self.enrollments.authenticate(conn,self.pin,issued.token,principal=self.principal,task_id=task_id,role='executor',assignment_ref=who.assignment_ref,policy_version=m.policy_version)
        return issued,dict(scope=self._file_scope(m,who,binding),token=issued.token,credential_id=issued.credential_id)

    def issue_to_file(self,connect,task_id,*,expires_at):
        """Explicit controller-only durable installation; no overwrite or activation.

        New private file is fsynced before DB commit while Journal excludes
        consumers. On failure remove only our inode. An uncertain DB commit
        requires operator revocation/new session, never automatic retry.
        """
        with self.scope.guard():
            m=self._mappings.get(task_id)
            need(m is not None,'executor_mapping_missing')
            path=Path(m.credential_path)
            need(path.is_absolute() and path.parent.resolve()==path.parent,'executor_credential_path')
            directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            conn=None;created=None
            try:
                parent=os.fstat(directory)
                need(parent.st_uid==os.geteuid() and not parent.st_mode & 0o077,'executor_credential_directory')
                try:os.stat(path.name,dir_fd=directory,follow_symlinks=False)
                except FileNotFoundError:pass
                else:raise FileExistsError('executor_credential_exists')
                conn=connect()
                with conn:
                    issued,data=self.issue(conn,task_id,expires_at=expires_at)
                    fd=os.open(path.name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=directory)
                    try:
                        created=os.fstat(fd).st_ino
                        raw=json.dumps(data,sort_keys=True,separators=(',',':')).encode()
                        with os.fdopen(fd,'wb',closefd=False) as stream:
                            stream.write(raw);stream.flush();os.fsync(fd)
                    finally:os.close(fd)
                    os.fsync(directory)
                    task,_=self.scope.task(task_id)
                    self.resolve(conn,task,m.host_id+':runner')
                return issued.credential_id
            except BaseException:
                if created is not None:
                    try:current=os.stat(path.name,dir_fd=directory,follow_symlinks=False)
                    except FileNotFoundError:current=None
                    if current is not None and stat.S_ISREG(current.st_mode) and current.st_ino==created:
                        os.unlink(path.name,dir_fd=directory);os.fsync(directory)
                raise
            finally:
                if conn is not None:conn.close()
                os.close(directory)

    def _checked(self,conn,task,runner_id,question=None):
        m,current,ancestors,who,binding=self._identity(task['task_id'],question)
        need(current==task,'executor_task_changed')
        need(runner_id is None or runner_id==m.host_id+':runner','executor_runner_mismatch')
        data=private_json(m.credential_path,16384)
        need(set(data)=={'scope','token','credential_id'} and data['scope']==self._file_scope(m,who,binding),'executor_credential_scope')
        # Freeze first loaded credential. Detect file replacement BEFORE any new
        # enrollment/binding/qualification lock on final resolution. Rotation is
        # an explicit new controller composition, never an in-flight identity swap.
        previous=self._credentials.setdefault(m.task_id,copy.deepcopy(data))
        need(data==previous,'executor_credential_changed')
        checked=self.enrollments.authenticate_snapshot(conn,self.pin,data['token'],principal=self.principal,
            task_id=m.task_id,role='executor',assignment_ref=who.assignment_ref,policy_version=m.policy_version)
        need(checked.credential_id==data['credential_id'] and checked.subject==who,'executor_identity_mismatch')
        maximum,parent,resolution=self._authorities(conn,m,current,ancestors,who,binding)
        if self.directory is not None:
            need(parent==checked.parent and parent.enrollment_session_id==m.parent_session_id,'executor_parent_mismatch')
        expiry=min(maximum,checked.credential_expires_at)
        if checked.parent_expires_at is not None:expiry=min(expiry,checked.parent_expires_at)
        with conn.cursor() as cur:cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
        need(expiry>now,'executor_authority_expired')
        selected=WorkerCredential(data['token'],m.host_id+':runner',m.seat,m.assignment_role,who.runtime_id,who.instance_id,m.policy_version)
        return selected,ExecutorSnapshot(who,checked.credential_id,binding,parent,MappingProxyType(resolution) if resolution is not None else None,self.qualified.requirement(m,'execute'),expiry,now),m

    def resolve(self,conn,task,runner_id):
        return self._checked(conn,task,runner_id)[0]

    def resolve_question(self,conn,binding,runner_id):
        """Pending owner-question resolver (scope's question_worker_resolver).

        Same installed mapping, credential file, enrollment, directory, policy,
        qualification and scoped-Stop checks as resolve(); only the task is read
        through the exact canonical question binding. Called at the pending
        check and again at the final transaction revalidation.
        """
        task,_=self.scope.question_task(binding)
        return self._checked(conn,task,runner_id,binding)[0]

    def checked_snapshot(self,conn,task,runner_id,*,work_kind,operation):
        """Current borrowed transaction only; never cache as execution authority."""
        need(self.directory is not None,'executor_directory_required')
        selected,snapshot,m=self._checked(conn,task,runner_id)
        need((work_kind,operation)==(m.work_kind,m.operation),'executor_directory_operation')
        return snapshot
