"""Trusted explicit per-task route mapping; no ingress or inferred authority."""
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from uuid import UUID
from .agent_directory import AgentDirectory, SessionIdentity
from .binding_store import BindingStore
from .context import ActionContractError, _identifier, ActionContext
from .enrollment import Subject


@dataclass(frozen=True,repr=False)
class DirectoryCheck:
    parent: SessionIdentity
    context: ActionContext
    resolution: object
    expires_at: datetime


@dataclass(frozen=True,repr=False)
class DirectoryAdmission:
    principal: str
    task_id: str
    role: str
    mode: str
    parent_session_id: str
    work_kind: str
    operation: str
    profile_ref: str
    transport_ref: str
    host_ref: str
    binding_reference: str
    conversation: str
    context_work_id: str | None

    def __post_init__(self):
        try:
            valid=(str(UUID(self.parent_session_id))==self.parent_session_id)
        except (ValueError,TypeError,AttributeError):valid=False
        if (not valid or self.work_kind!='task' or self.mode not in ('execute','reconcile')
                or self.role not in ('author','executor','reviewer','publisher','verifier')
                or (self.mode=='reconcile' and self.role!='verifier')
                or any(not _identifier(getattr(self,k)) for k in ('principal','task_id','operation','profile_ref',
                    'transport_ref','host_ref','binding_reference','conversation'))
                or (self.context_work_id is not None and not _identifier(self.context_work_id))):
            raise ActionContractError('directory_admission_invalid')

    def check(self,conn,pin,directory,subject,*,mode,read_scopes):
        if (type(directory) is not AgentDirectory or type(subject) is not Subject
                or (subject.principal,subject.task_id,subject.role,mode)!=(self.principal,self.task_id,self.role,self.mode)):
            raise ActionContractError('directory_admission_scope')
        parent,expiry=directory.check_session(conn,pin,self.principal,self.parent_session_id,
            runtime_id=subject.runtime_id,instance_id=subject.instance_id,session_key=subject.session_key,
            seat_id=subject.actor_id,execute=mode=='execute',work_kind=self.work_kind)
        if mode=='reconcile' and not parent.observation_only:
            raise ActionContractError('directory_observation_parent_required')
        resolution=directory.resolve(conn,pin,self.principal,parent.seat_id,parent.card_revision,
            work_kind=self.work_kind,operation=self.operation,read_scopes=read_scopes,execute=mode=='execute')
        card=directory.read_card(conn,pin,self.principal,parent.seat_id,parent.card_revision,read_scopes=read_scopes)['card']
        if (resolution['profile_ref'],resolution['transport_ref'],card['host_ref'])!=(self.profile_ref,self.transport_ref,self.host_ref):
            raise ActionContractError('directory_admission_route')
        binding=BindingStore(None,directory=directory,pin=pin,principal=self.principal,
            parent_session_id=self.parent_session_id,work_kind=self.work_kind,observation_only=mode=='reconcile')
        context=binding.borrowed_context(conn,self.binding_reference,subject.runtime_call(pin.environment),mode=mode)
        if (context.principal_id,context.actor_id,context.conversation_id,context.work_id,context.policy_version)!=(
                self.principal,subject.actor_id,self.conversation,self.context_work_id,subject.policy_version):
            raise ActionContractError('directory_admission_context')
        expiry=min(expiry,context.expires_at)
        with conn.cursor() as cur:cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
        if expiry<=now:raise ActionContractError('directory_admission_expired')
        return DirectoryCheck(parent,context,MappingProxyType(dict(resolution,host_ref=card['host_ref'],
            work_kind=self.work_kind,operation=self.operation)),expiry)
