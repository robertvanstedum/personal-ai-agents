"""Operator-file composition of canonical assignment and observed qualification.

This is trusted service configuration, never an ingress payload. Workers must
not share its OS identity or write these files. No startup enrollment/observer.
"""
from dataclasses import dataclass, asdict
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from core.mc_tools.qualified_admission import AdmissionRefused
from core.minimoi_actions.qualification import QualificationStore


def private_json(path, cap=262144):
    """Bounded no-follow read of an operator-owned, private regular file."""
    p=Path(path)
    try:
        if not p.is_absolute() or p.parent.resolve()!=p.parent:
            raise AdmissionRefused('operator_file_invalid')
        parent=p.parent.stat()
        if parent.st_uid!=os.geteuid() or parent.st_mode & 0o022:
            raise AdmissionRefused('operator_file_invalid')
        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            s=os.fstat(fd)
            if (not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_nlink!=1
                    or s.st_mode & 0o077 or s.st_size>cap):
                raise AdmissionRefused('operator_file_invalid')
            data=os.read(fd,cap+1)
            if len(data)>cap:raise AdmissionRefused('operator_file_invalid')
        finally:os.close(fd)
        def unique(pairs):
            out={}
            for key,value in pairs:
                if key in out:raise ValueError()
                out[key]=value
            return out
        result=json.loads(data,object_pairs_hook=unique)
        if type(result) is not dict:raise ValueError()
        return result
    except (OSError,ValueError,UnicodeError):
        raise AdmissionRefused('operator_file_unavailable') from None


@dataclass(frozen=True)
class Requirement:
    proposal_id: str
    mode: str
    profile: str
    image_sha256: str
    adapter_sha256: str
    config_sha256: str

    def __post_init__(self):
        if (self.mode not in ('execute','reconcile') or not self.proposal_id or not self.profile
                or any(type(x) is not str or not re.fullmatch('[0-9a-f]{64}',x)
                       for x in (self.image_sha256,self.adapter_sha256,self.config_sha256))):
            raise ValueError('invalid qualification requirement')

    @property
    def runtime_digest(self):
        value={k:getattr(self,k) for k in ('image_sha256','adapter_sha256','config_sha256')}
        value['schema']='coordinator-runtime/1'
        return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


@dataclass(frozen=True)
class StoredQualifications:
    requirements: tuple

    def __post_init__(self):
        keys=[(r.proposal_id,r.mode) for r in self.requirements]
        if not keys or len(keys)>2000 or len(keys)!=len(set(keys)):
            raise ValueError('invalid qualification requirements')

    def requirement(self,mapping,mode):
        for r in self.requirements:
            if (r.proposal_id,r.mode)==(mapping.target.proposal_id,mode):return r
        raise AdmissionRefused('qualification_requirement_missing')

    def expiry(self,conn,subject):
        # Called after check on this transaction, which retains the row lock.
        with conn.cursor() as cur:
            cur.execute('SELECT expires_at FROM guild.mc_observed_qualifications WHERE qualification_ref=%s',
                        (subject.qualification_ref,))
            row=cur.fetchone()
            if row is None:raise AdmissionRefused('qualification_unavailable')
            return row[0]

    def __call__(self,*args):
        raise AdmissionRefused('qualification_mapping_required')

    def for_mapping(self,conn,pin,subject,mode,mapping):
        r=self.requirement(mapping,mode)
        return QualificationStore().check(conn,pin,subject,profile=r.profile,
                                            runtime_digest=r.runtime_digest,mode=mode)


@dataclass(frozen=True)
class CredentialFile:
    proposal_id: str
    mode: str
    path: str


@dataclass(frozen=True)
class PrivateCredentials:
    pin: object
    files: tuple

    def __call__(self,mapping,mode,seat,reference):
        matches=[f for f in self.files if (f.proposal_id,f.mode)==(mapping.target.proposal_id,mode)]
        if len(matches)!=1:raise AdmissionRefused('qualified_credentials_missing')
        data=private_json(matches[0].path,16384)
        expected=dict(installation=self.pin.installation,environment=self.pin.environment,
            restore_epoch=self.pin.epoch,proposal_id=mapping.target.proposal_id,
            operation_id=mapping.target.operation_id,mode=mode,actor_id=seat,assignment_ref=reference)
        if data.get('scope')!=expected or set(data)!={'scope','token','binding_reference'}:
            raise AdmissionRefused('credential_file_scope')
        return data['token'],data['binding_reference']


@dataclass(frozen=True)
class CurrentPolicy:
    policy_path: str
    authority_path: str
    environment: str

    def __call__(self,conn,mapping,mode):
        from core.mc_tools.policy import PolicySource
        if conn.autocommit:raise AdmissionRefused('policy_transaction_required')
        # Existing activation authority, shared with portal startup, explicit
        # activation and lazy tool activation. Retain through the effect commit;
        # file replacement alone is not activation. Missing row never bootstraps.
        with conn.cursor() as cur:
            cur.execute('SELECT policy_version FROM guild.mc_tool_policy WHERE environment=%s FOR SHARE',
                        (self.environment,))
            active=cur.fetchone()
        policy,_=PolicySource(self.policy_path,self.authority_path).current()
        return policy.version if policy and active and active[0]==policy.version else None


def issue_observed_session(conn,admissions,proposal_id,operation_id,mode,descriptor_path,*,expires_at):
    """Offline trusted operator API; caller owns outer journal + PG transaction.

    Requires existing binding and independent stored observation. No fresh task,
    binding, grant or qualification is created. Lost issuance acknowledgments
    require revocation/new session; secrets are not retained for replay.
    """
    from core.minimoi_actions.enrollment import Subject,EnrollmentStore
    from core.minimoi_actions.binding_store import BindingStore
    from core.minimoi_actions.installation import InstallationAuthority
    admissions.guard.require_held()
    if conn.autocommit or mode not in ('execute','reconcile'):
        raise AdmissionRefused('issuer_transaction_required')
    m=admissions.mappings.get(proposal_id)
    if m is None or m.target.operation_id!=operation_id:raise AdmissionRefused('qualified_mapping_missing')
    seat,reference=admissions._assignment(m,mode)
    if mode=='execute' and seat!='mc':raise AdmissionRefused('task_control_actor_mismatch')
    admissions.check_controls(conn,m,mode)
    d=private_json(descriptor_path,16384)
    fields={'runtime_id','instance_id','session_key','run_id','dispatch_id','generation',
            'qualification_ref','family','failure_domain','binding_reference'}
    if set(d)!=fields:raise AdmissionRefused('issuer_descriptor_invalid')
    who=Subject(principal=admissions.principal,task_id=m.target.assigned_task_id,
        role='author' if mode=='execute' else 'verifier',actor_id=seat,
        assignment_ref=reference,policy_version=m.target.policy_version,
        **{k:v for k,v in d.items() if k!='binding_reference'})
    InstallationAuthority().check(conn,admissions.pin,execute=mode=='execute')
    route=admissions.directory_mapping(m,mode)
    enrollments=EnrollmentStore(directory=admissions.directory,pin=admissions.pin) if route is not None else EnrollmentStore()
    bindings=BindingStore(None)
    def validate():
        if route is not None:
            if route.binding_reference!=d['binding_reference']:raise AdmissionRefused('qualified_directory_binding')
            mapped=route.check(conn,admissions.pin,admissions.directory,who,mode=mode,read_scopes=(m.data_scope,))
            context=mapped.context
            if expires_at>mapped.expires_at:raise AdmissionRefused('issuer_expiry_invalid')
        else:
            context=bindings.borrowed_context(conn,d['binding_reference'],who.runtime_call(admissions.pin.environment))
        if (context.principal_id,context.environment,context.conversation_id,context.work_id,context.policy_version)!=(
                admissions.principal,admissions.pin.environment,m.target.conversation,m.target.context_work_id,m.target.policy_version):
            raise AdmissionRefused('qualified_context_mismatch')
        if expires_at>context.expires_at:raise AdmissionRefused('issuer_expiry_invalid')
        if admissions.policy(conn,m,mode)!=m.target.policy_version:raise AdmissionRefused('task_policy_changed')
        if not isinstance(admissions.qualified,StoredQualifications):raise AdmissionRefused('stored_qualification_required')
        admissions.qualified.for_mapping(conn,admissions.pin,who,mode,m)
    validate()
    issued=enrollments.issue(conn,admissions.pin,who,expires_at=expires_at,observation_only=mode=='reconcile',
        parent_session_id=route.parent_session_id if route is not None else None)
    validate()  # post-wait expiry/binding/current policy, all locks retained
    return issued
