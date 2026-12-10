"""Scoped worker credentials issued by trusted admission, never worker JSON.

This authenticates an enrolled session; it does not qualify a provider, prove
artifact access, authorize task mutations, or replace task/grant/receipt checks.
The issuer must verify the actual isolated runtime and its assignment first.
Every method borrows the caller's transaction. Lock order is existing journal
(if required), installation, parent seat/session, task enrollment, then binding
and remaining policy/qualification/grant/receipt authority.
No network endpoint, credential file, provider login or automatic activation.
"""
from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import re
import secrets
from uuid import UUID, uuid4

from .bindings import RuntimeCall, RuntimeIdentity
from .context import ActionContractError, _identifier
from .installation import EpochPin, InstallationAuthority
from .agent_directory import AgentDirectory, SessionIdentity, cutover_required, parent_links_installed


ROLES = frozenset({'executor', 'author', 'reviewer', 'publisher', 'verifier'})


@dataclass(frozen=True, repr=False)
class Subject:
    """Trusted issuer's immutable session/assignment description, not evidence."""
    principal: str
    task_id: str
    role: str
    runtime_id: str
    instance_id: str
    actor_id: str
    session_key: str
    run_id: str
    dispatch_id: str
    generation: int
    qualification_ref: str
    assignment_ref: str
    policy_version: str
    family: str
    failure_domain: str

    def __post_init__(self):
        values = asdict(self)
        generation = values.pop('generation')
        if (any(not _identifier(v) for v in values.values()) or self.role not in ROLES
                or type(generation) is not int or generation < 1):
            raise ActionContractError('enrollment_subject_invalid')

    def runtime_call(self, environment):
        return RuntimeCall(RuntimeIdentity(self.runtime_id, self.instance_id,
                                          self.actor_id, environment),
                           self.session_key, self.run_id, self.dispatch_id,
                           self.generation)


@dataclass(frozen=True, repr=False)
class IssuedCredential:
    credential_id: str
    token: str


@dataclass(frozen=True, repr=False)
class EnrollmentCheck:
    """One borrowed-transaction check, never a transferable authorization."""
    credential_id: str
    subject: Subject
    credential_expires_at: datetime
    parent: SessionIdentity | None
    parent_expires_at: datetime | None
    checked_at: datetime


def _hash(token):
    if type(token) is not str or re.fullmatch(r'[A-Za-z0-9_-]{43}', token) is None:
        raise ActionContractError('enrollment_not_authenticated')
    return hashlib.sha256(b'minimoi.enrollment.v1\0' + token.encode('ascii')).hexdigest()


class EnrollmentStore:
    """One live credential authority. No cached revocation or implicit enrollment.

    Callers pin installation/epoch independently of the DB and supply expected
    task, principal, role and assignment from trusted admission. A credential
    cannot select another scope. Task-side assignment changes and Stop must
    still be checked under their existing authority lock in this transaction.
    """
    def __init__(self, *, directory=None, pin=None):
        if (directory is None)!=(pin is None) or (directory is not None and
                (type(directory) is not AgentDirectory or type(pin) is not EpochPin)):
            raise ActionContractError('enrollment_directory_required')
        self.directory,self.pin=directory,pin
        self.installations = InstallationAuthority()

    def _parent(self,conn,pin,subject,parent_id,*,execute):
        if self.pin is not None and self.pin!=pin:
            raise ActionContractError('enrollment_directory_scope')
        if parent_id is None:
            if cutover_required(conn,pin.environment,pin.installation):
                raise ActionContractError('enrollment_parent_required')
            return None,None
        if self.directory is None:
            raise ActionContractError('enrollment_directory_required')
        parent,expiry=self.directory.check_session(conn,pin,subject.principal,parent_id,
            runtime_id=subject.runtime_id,instance_id=subject.instance_id,
            session_key=subject.session_key,seat_id=subject.actor_id,execute=execute,work_kind='task')
        return parent,expiry

    def issue(self, conn, pin: EpochPin, subject: Subject, *, expires_at: datetime,
              observation_only=False, parent_session_id=None):
        if type(subject) is not Subject:
            raise ActionContractError('enrollment_subject_invalid')
        if not isinstance(expires_at, datetime) or expires_at.utcoffset() is None:
            raise ActionContractError('enrollment_expiry_invalid')
        if type(observation_only) is not bool or (observation_only and subject.role != 'verifier'):
            raise ActionContractError('enrollment_mode_invalid')
        self.installations.check(conn, pin, execute=not observation_only)
        _,parent_expiry=self._parent(conn,pin,subject,parent_session_id,execute=not observation_only)
        if parent_expiry is not None and expires_at>parent_expiry:
            raise ActionContractError('enrollment_expiry_invalid')
        with conn.cursor() as cur:
            cur.execute("SELECT clock_timestamp(), clock_timestamp() + interval '1 hour'")
            now, maximum = cur.fetchone()
            if not now < expires_at <= maximum:
                raise ActionContractError('enrollment_expiry_invalid')
            # Lost issuance acknowledgments require revocation/new session;
            # retaining plaintext to replay a secret is deliberately unsupported.
            issued = IssuedCredential(str(uuid4()), secrets.token_urlsafe(32))
            columns=',parent_enrollment_session_id' if parent_session_id is not None else ''
            placeholder=',%s' if parent_session_id is not None else ''
            cur.execute(f'''INSERT INTO guild.mc_runtime_enrollments
                (credential_id,installation,environment,restore_epoch,principal,
                 task_id,role,runtime_id,instance_id,session_key,token_sha256,subject,expires_at,observation_only{columns})
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s{placeholder})''',
                (issued.credential_id,pin.installation,pin.environment,pin.epoch,
                 subject.principal,subject.task_id,subject.role,subject.runtime_id,
                 subject.instance_id,subject.session_key,_hash(issued.token),
                 json.dumps(asdict(subject),sort_keys=True),expires_at,observation_only)
                 + ((parent_session_id,) if parent_session_id is not None else ()))
            return issued

    def authenticate(self, conn, pin: EpochPin, token, *, principal, task_id,
                     role, assignment_ref, policy_version, mode='execute'):
        return self.authenticate_credential(conn,pin,token,principal=principal,task_id=task_id,
            role=role,assignment_ref=assignment_ref,policy_version=policy_version,mode=mode)[1]

    def authenticate_credential(self, conn, pin: EpochPin, token, *, principal, task_id,
                                role, assignment_ref, policy_version, mode='execute'):
        return self._checked(conn,pin,'token_sha256',_hash(token),principal=principal,
            task_id=task_id,role=role,assignment_ref=assignment_ref,
            policy_version=policy_version,mode=mode)

    def check_credential(self, conn, pin: EpochPin, credential_id, *, principal, task_id,
                         role, assignment_ref, policy_version, mode='execute'):
        """Trusted service evidence revalidation ONLY; this is not authentication.

        A public identifier cannot authenticate a sender. An already authenticated
        publisher may recheck the enrollment pinned in trusted retained evidence.
        Never expose this method as an ingress alternative to a bearer token.
        """
        try:
            if type(credential_id) is not str or str(UUID(credential_id)) != credential_id:
                raise ValueError()
        except ValueError:
            raise ActionContractError('enrollment_not_authenticated') from None
        return self._checked(conn,pin,'credential_id',credential_id,principal=principal,
            task_id=task_id,role=role,assignment_ref=assignment_ref,
            policy_version=policy_version,mode=mode)[1]

    def _checked(self, conn, pin, selector, value, *, principal, task_id,
                 role, assignment_ref, policy_version, mode, snapshot=False):
        if selector not in {'token_sha256','credential_id'}:
            raise ValueError('invalid internal enrollment selector')
        if (mode not in {'execute','reconcile'} or role not in ROLES
                or (mode == 'reconcile' and role != 'verifier')):
            raise ActionContractError('enrollment_mode_invalid')
        self.installations.check(conn,pin,execute=mode == 'execute')
        # Discover immutable link before taking the task-enrollment lock; parent
        # seat/session locks must precede it. Installation is already locked.
        links=parent_links_installed(conn)
        with conn.cursor() as cur:
            cur.execute(f'''SELECT subject{',parent_enrollment_session_id::text' if links else ''}
                FROM guild.mc_runtime_enrollments WHERE {selector}=%s AND installation=%s
                AND environment=%s AND restore_epoch=%s AND principal=%s AND task_id=%s AND role=%s''',
                (value,pin.installation,pin.environment,pin.epoch,principal,task_id,role))
            discovered=cur.fetchone()
            if discovered is None:raise ActionContractError('enrollment_not_authenticated')
            parent_id=discovered[1] if links else None
            parent,parent_expiry=self._parent(conn,pin,Subject(**discovered[0]),parent_id,execute=mode=='execute')
            cur.execute(f'''SELECT subject,revoked_at,expires_at,observation_only,credential_id::text
                FROM guild.mc_runtime_enrollments
                WHERE {selector}=%s AND installation=%s AND environment=%s
                 AND restore_epoch=%s AND principal=%s AND task_id=%s AND role=%s
                FOR UPDATE''', (value,pin.installation,pin.environment,pin.epoch,
                                principal,task_id,role))
            row = cur.fetchone()
            # Evaluate time AFTER the row lock: target-list expressions may have
            # been evaluated before waiting for a concurrent administrative lock.
            cur.execute('SELECT clock_timestamp()')
            now = cur.fetchone()[0]
            if (not row or row[1] is not None or row[2] <= now
                    or (parent_expiry is not None and parent_expiry<=now)):
                raise ActionContractError('enrollment_not_authenticated')
            if row[3] and mode != 'reconcile':
                raise ActionContractError('enrollment_observation_only')
            subject = Subject(**row[0])
            if row[0]!=discovered[0]:raise ActionContractError('enrollment_assignment_stale')
            if (subject.principal,subject.task_id,subject.role,
                    subject.assignment_ref,subject.policy_version) != (
                    principal,task_id,role,assignment_ref,policy_version):
                raise ActionContractError('enrollment_assignment_stale')
            checked=EnrollmentCheck(row[4],subject,row[2],parent,parent_expiry,now)
            return checked if snapshot else (row[4],subject)

    def authenticate_snapshot(self,conn,pin,token,*,principal,task_id,role,
                              assignment_ref,policy_version,mode='execute'):
        """Authenticate once; expose checked expiry/parent for current transaction.

        Consumers must add current binding/qualification/operation authorization
        and compare the entire set at one final DB clock after later waits.
        This snapshot is neither an auth cache nor permission for an outside send.
        """
        return self._checked(conn,pin,'token_sha256',_hash(token),principal=principal,
            task_id=task_id,role=role,assignment_ref=assignment_ref,
            policy_version=policy_version,mode=mode,snapshot=True)

    def check_snapshot(self,conn,pin,credential_id,*,principal,task_id,role,
                       assignment_ref,policy_version,mode='execute'):
        """Already-authenticated service recheck only; UUID is not authentication."""
        try:
            if type(credential_id) is not str or str(UUID(credential_id))!=credential_id:
                raise ValueError()
        except ValueError:
            raise ActionContractError('enrollment_not_authenticated') from None
        return self._checked(conn,pin,'credential_id',credential_id,principal=principal,
            task_id=task_id,role=role,assignment_ref=assignment_ref,
            policy_version=policy_version,mode=mode,snapshot=True)

    def read_provenance(self, conn, current_pin: EpochPin, credential_id, *,
                        principal, task_id, role='author'):
        """Historical identity ONLY, for an already authenticated trusted service.

        Expired/revoked/old-epoch records remain provenance, never authority.
        This cannot authenticate a sender or replace check_credential. Retained
        artifact identity must also match this subject before using its history.
        """
        try:
            if (role != 'author' or type(credential_id) is not str
                    or str(UUID(credential_id)) != credential_id):
                raise ValueError()
        except ValueError:
            raise ActionContractError('enrollment_provenance_unavailable') from None
        self.installations.check(conn,current_pin,execute=False)
        with conn.cursor() as cur:
            cur.execute('''SELECT subject FROM guild.mc_runtime_enrollments
                WHERE credential_id=%s AND installation=%s AND environment=%s
                 AND principal=%s AND task_id=%s AND role=%s FOR UPDATE''',
                (credential_id,current_pin.installation,current_pin.environment,
                 principal,task_id,role))
            row=cur.fetchone()
            if row is None:
                raise ActionContractError('enrollment_provenance_unavailable')
            subject=Subject(**row[0])
            if (subject.principal,subject.task_id,subject.role)!=(principal,task_id,role):
                raise ActionContractError('enrollment_provenance_unavailable')
            return subject

    def revoke(self, conn, pin: EpochPin, credential_id):
        self.installations.check(conn,pin,execute=False)
        with conn.cursor() as cur:
            cur.execute('''UPDATE guild.mc_runtime_enrollments
                SET revoked_at=COALESCE(revoked_at,clock_timestamp())
                WHERE credential_id=%s AND installation=%s AND environment=%s
                 AND restore_epoch=%s RETURNING credential_id''',
                (credential_id,pin.installation,pin.environment,pin.epoch))
            if cur.fetchone() is None:
                raise ActionContractError('enrollment_credential_unknown')
