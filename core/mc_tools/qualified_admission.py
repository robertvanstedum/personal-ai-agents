"""Unactivated qualified route composition; no default qualification authority.

Trusted routing constructs one immutable target and supplies a resolver that
locks/revalidates ACTUAL assignment and qualification on the borrowed conn.
No worker JSON may construct either. Resolver must not commit/open another write
transaction or acquire a journal in reverse order. Journal composition requires
an enclosing approved guard before installation. Enrollment proves credentials,
not qualification, approval, assignment or artifact access.
"""
from dataclasses import dataclass, asdict
from contextlib import nullcontext
from datetime import datetime
from uuid import UUID
import re
import json

from core.minimoi_actions.binding_store import BindingStore
from core.minimoi_actions.context import ActionContractError, _identifier, _aware
from core.minimoi_actions.enrollment import EnrollmentStore, Subject
from core.minimoi_actions.agent_directory import AgentDirectory
from core.minimoi_actions.directory_admission import DirectoryAdmission
from core.minimoi_actions.installation import AUTHORITY, EpochPin


class AdmissionRefused(ActionContractError):
    """Known per-item authority refusal; no DB/infrastructure error swallowing."""


@dataclass(frozen=True)
class AdmissionTarget:
    principal: str
    conversation: str
    assigned_task_id: str       # TaskService ID; NEVER inferred from Guild job ID
    context_work_id: str | None # Explicit mapping, including intentional None
    proposal_id: str
    operation_id: str
    request_digest: str         # exact canonical job-start request arguments
    assignment_ref: str
    policy_version: str
    role: str
    task_control_version: str | None = None
    task_data_scope: str | None = None

    def __post_init__(self):
        if (not all(_identifier(x) for x in (self.principal,self.conversation,self.assigned_task_id,
                self.assignment_ref,self.policy_version)) or self.role not in ('author','verifier')
                or (self.context_work_id is not None and not _identifier(self.context_work_id))
                or re.fullmatch('[0-9a-f]{64}',self.request_digest or '') is None):
            raise ActionContractError('qualified_target_invalid')
        if ((self.task_control_version is None) != (self.task_data_scope is None)
                or (self.task_control_version is not None and
                    (re.fullmatch(r'[0-9]+:[0-9]+',self.task_control_version) is None
                     or not _identifier(self.task_data_scope)))):
            raise ActionContractError('qualified_task_mapping_invalid')
        for name in ('proposal_id','operation_id'):
            object.__setattr__(self,name,str(UUID(str(getattr(self,name)))))


@dataclass(frozen=True)
class Qualification:
    """Resolver's current locked evidence, not an enrollment self-assertion."""
    target: AdmissionTarget
    subject: Subject
    expires_at: datetime
    evidence_ref: str
    allowed: bool


class QualifiedAdmission:
    def __init__(self, *, pin: EpochPin, target: AdmissionTarget, token, binding_reference,
                 resolve, outer_guard=None,directory=None,directory_admission=None):
        if type(pin) is not EpochPin or type(target) is not AdmissionTarget or not callable(resolve):
            raise ActionContractError('qualified_resolver_required')
        self.outer_guard = outer_guard or nullcontext
        self.pin,self.target=pin,target
        self._token,self._reference,self._resolve=token,binding_reference,resolve
        if (directory is None)!=(directory_admission is None) or (directory is not None and
                (type(directory) is not AgentDirectory or type(directory_admission) is not DirectoryAdmission
                 or (directory_admission.principal,directory_admission.task_id,directory_admission.role,
                     directory_admission.binding_reference,directory_admission.conversation,directory_admission.context_work_id)
                    !=(target.principal,target.assigned_task_id,target.role,binding_reference,target.conversation,target.context_work_id))):
            raise ActionContractError('qualified_directory_configuration')
        self.directory,self.directory_admission=directory,directory_admission
        self._enrollments=EnrollmentStore(directory=directory,pin=pin) if directory is not None else EnrollmentStore()
        # Borrowed API must never invoke this connection factory.
        self._bindings=BindingStore(lambda: (_ for _ in ()).throw(RuntimeError('borrow only')))

    def check(self, conn, *, conversation, mode='execute'):
        try:
            return self._check(conn, conversation=conversation, mode=mode)
        except ActionContractError as exc:
            raise AdmissionRefused(str(exc)) from None

    def _check(self, conn, *, conversation, mode='execute'):
        t=self.target
        if (mode,t.role) not in (('execute','author'),('reconcile','verifier')):
            raise ActionContractError('qualified_mode_invalid')
        if conversation != t.conversation:
            raise ActionContractError('qualified_scope_mismatch')
        def authenticate():
            checked=self._enrollments.authenticate_snapshot(conn,self.pin,self._token,principal=t.principal,
                task_id=t.assigned_task_id,role=t.role,assignment_ref=t.assignment_ref,
                policy_version=t.policy_version,mode=mode)
            subject=checked.subject
            if self.directory_admission is not None:
                mapped=self.directory_admission.check(conn,self.pin,self.directory,subject,mode=mode,
                    read_scopes=(t.task_data_scope,))
                if checked.parent!=mapped.parent:raise ActionContractError('qualified_parent_mismatch')
                context=mapped.context
            else:
                context=self._bindings.borrowed_context(conn,self._reference,subject.runtime_call(self.pin.environment))
            if (context.principal_id,context.environment,context.conversation_id,context.work_id,
                    context.policy_version) != (t.principal,self.pin.environment,t.conversation,
                    t.context_work_id,t.policy_version):
                raise ActionContractError('qualified_context_mismatch')
            return subject,context,checked
        subject,context,checked=authenticate()
        evidence=self._resolve(conn,t,subject,context,mode)
        if (type(evidence) is not Qualification or evidence.allowed is not True
                or evidence.target != t or evidence.subject != subject
                or not _identifier(evidence.evidence_ref) or not _aware(evidence.expires_at)):
            raise ActionContractError('qualification_not_current')
        # Resolver may have waited. Repeat credential/binding expiry and live
        # cancellation checks while all authority locks remain held.
        subject_after,context_after,checked_after=authenticate()
        with conn.cursor() as cur:
            cur.execute('SELECT clock_timestamp()')
            if cur.fetchone()[0] >= min(evidence.expires_at,context_after.expires_at,checked_after.credential_expires_at,
                    checked_after.parent_expires_at or checked_after.credential_expires_at):
                raise ActionContractError('qualification_expired')
        if (subject_after,context_after)!=(subject,context):
            raise ActionContractError('qualified_context_changed')
        return context

    def check_handler(self, handler):
        if (handler.principal,handler.environment)!=(self.target.principal,self.pin.environment):
            raise ActionContractError('qualified_scope_mismatch')

    def _scope(self):
        scope = asdict(self.target)
        # Current verifier/assignment can differ after restore or handoff. The
        # original target mapping/request cannot. Resolver checks current role.
        scope.pop('role'); scope.pop('assignment_ref')
        for field in ('task_control_version','task_data_scope'):
            if scope[field] is None:scope.pop(field)
        return dict(installation=self.pin.installation, environment=self.pin.environment, **scope)

    def check_proposal(self, proposal):
        from .job_starts import KINDS, request
        if proposal is None: return
        t=self.target
        if self.directory_admission is not None and self.directory_admission.operation!=request(proposal).operation:
            raise ActionContractError('qualified_directory_operation')
        marker = proposal.get('qualified_admission')
        if proposal['state'] == 'confirmed' and marker is None:
            raise ActionContractError('qualified_requirement_missing')
        if marker is not None and marker.get('scope') != self._scope():
            raise ActionContractError('qualified_requirement_mismatch')
        if (proposal['kind'] not in KINDS or
                (proposal['principal_id'],proposal['environment'],proposal['conversation_id'],
                 str(proposal['proposal_id']),str(proposal['operation_id'])) !=
                (t.principal,self.pin.environment,t.conversation,t.proposal_id,t.operation_id)
                or request(proposal).arguments_sha256 != t.request_digest):
            raise ActionContractError('qualified_proposal_mismatch')

    def issue(self, conn, store, definition):
        t=self.target
        context=self.check(conn,conversation=t.conversation)
        from core.minimoi_actions.receipts import _cursor
        from .job_starts import request
        with _cursor(conn) as cur:
            cur.execute('''SELECT * FROM guild.mc_tool_proposals WHERE proposal_id=%s
                AND principal_id=%s AND environment=%s FOR UPDATE''',
                (t.proposal_id,t.principal,self.pin.environment))
            proposal = cur.fetchone()
        if proposal is None:
            raise ActionContractError('qualified_proposal_mismatch')
        self.check_proposal(proposal)
        req = request(proposal)
        if (definition.capability,definition.capability_version,definition.owner_turn_ids) != (
                req.operation,req.operation_version,tuple(dict.fromkeys((proposal['owner_turn_id'],context.turn_id)))):
            raise ActionContractError('qualified_issuance_mismatch')
        if (t.role!='author' or context.actor_id!='mc' or definition.actor_ids!=('mc',)
                or context.turn_id not in definition.owner_turn_ids
                or (definition.principal_id,definition.environment,definition.conversation_id,
                    definition.proposal_id,definition.approved_operation_id,definition.policy_version,
                    definition.argument_digests) != (t.principal,self.pin.environment,t.conversation,
                    t.proposal_id,t.operation_id,t.policy_version,(t.request_digest,))):
            raise ActionContractError('qualified_issuance_mismatch')
        result = AUTHORITY.issue_grant(conn,self.pin,store,definition)
        marker = dict(scope=self._scope(), approval_assignment_ref=t.assignment_ref)
        with conn.cursor() as cur:
            cur.execute('''UPDATE guild.mc_tool_proposals SET qualified_admission=%s::jsonb
                WHERE proposal_id=%s AND principal_id=%s AND environment=%s
                 AND (qualified_admission IS NULL OR qualified_admission=%s::jsonb)
                RETURNING proposal_id''',
                (json.dumps(marker),t.proposal_id,t.principal,self.pin.environment,json.dumps(marker)))
            if cur.fetchone() is None:
                raise ActionContractError('qualified_requirement_conflict')
        self.check(conn,conversation=t.conversation) # issuance lock waits may expire authority
        return result
