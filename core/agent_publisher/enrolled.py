"""Enrollment-backed publisher callbacks; no ingress or new authority tables.

Construct only in trusted broker/publisher processes. Policy and qualification
sources are REQUIRED operator-owned interfaces, never request callbacks/claims.
They must retain any authority locks on the supplied connection until commit.
The task journal guard precedes installation, policy/enrollment and effect locks.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import re
import json

from core.minimoi_actions.enrollment import EnrollmentStore, Subject
from core.minimoi_actions.agent_directory import AgentDirectory
from core.minimoi_actions.directory_admission import DirectoryAdmission
from core.minimoi_actions.installation import EpochPin
from core.minimoi_actions.context import ActionContractError
from .contracts import Identity, require, identifier, uuid, validate_quality
from .retained import JournalRepository, decode_quality, encoded, verify_quality_binding, verify_producer

ROLES = {'author': ('author', 'holder'), 'test': ('executor', 'verifier'),
         'review': ('reviewer', 'verifier'), 'publisher': ('publisher', 'lead'),
         'verifier': ('verifier', 'lead')}


@dataclass(frozen=True)
class Policy:
    version: str
    required_checks: tuple[str, ...]
    different_review_family: bool
    different_failure_domain: bool

    def __post_init__(self):
        require(identifier(self.version) and type(self.required_checks) is tuple
                and bool(self.required_checks) and len(set(self.required_checks)) == len(self.required_checks)
                and all(identifier(x) for x in self.required_checks)
                and type(self.different_review_family) is bool
                and type(self.different_failure_domain) is bool, 'policy_invalid')


def assignment(journal, pub, role, data_scope, *, executing):
    """Read existing active assignment interval, under the journal writer guard.

    Enrollment issuance must use this exact reference, not a caller's seat string.
    This bounded adapter supports one current holder and verifier per task.
    """
    require(role in ROLES and re.fullmatch(r'[A-Za-z0-9_-]+', pub.task_id) is not None, 'assignment_role')
    task = journal.read('tasks/'+pub.task_id+'.json')
    require(task is not None and task['environment'] == pub.environment
            and task['data_scope'] == data_scope, 'task_scope')
    if executing:
        require(pub.control_version == f"{task['revision']}:{task['fence_generation']}"
                and task['state'] in ('working', 'completed'), 'task_fenced')
    owner = task
    field = ROLES[role][1]
    parent = task.get('parent_ref')
    if field == 'lead' and parent:
        require(re.fullmatch(r'[A-Za-z0-9_-]+', parent) is not None, 'assignment_parent')
        owner = journal.read('tasks/'+parent+'.json')
        require(owner is not None and owner['environment'] == pub.environment
                and owner['data_scope'] == data_scope, 'assignment_parent')
    rows = [r for r in owner.get('assignments', ()) if r.get('role') == field and r.get('to_revision') is None]
    require(len(rows) == 1 and identifier(rows[0].get('seat')), 'assignment_missing')
    row = rows[0]
    if field in ('holder', 'lead'):
        require(row['seat'] == owner[field], 'assignment_stale')
    reference = 'sha256:' + hashlib.sha256(encoded({
        'task': pub.task_id, 'owner_task': parent if owner is not task else pub.task_id,
        'environment': pub.environment, 'data_scope': data_scope, 'role': role, 'assignment': row})).hexdigest()
    return row['seat'], reference


@dataclass(frozen=True,repr=False)
class ParticipantCheck:
    identity: Identity
    enrollment: object
    binding_expires_at: object
    qualification_expires_at: object
    checked_at: object


class EnrolledAuthority:
    """Usable EvidenceBroker.resolve and JournalRepository.authenticate adapter.

    policy(conn,pub,mode)->Policy and qualified(conn,pin,subject,mode)->True
    must read actual trusted current authority. Omission or non-True qualification
    refuses. credentials(mode)->token is publisher-local, never worker selected.
    No plaintext credentials are written to retained artifacts or evidence.
    """
    def __init__(self, connect, *, pin, journal, retained, data_scope,
                 policy, qualified, credentials, enrollments=None,directory=None,directory_routes=None):
        require(type(pin) is EpochPin and all(callable(x) for x in (policy, qualified, credentials)),
                'authority_configuration')
        self.connect, self.pin, self.journal, self.kept = connect, pin, journal, retained
        self.data_scope, self.policy, self.qualified, self.credentials = data_scope, policy, qualified, credentials
        require((directory is None)==(directory_routes is None) and (directory is None or
                (type(directory) is AgentDirectory and type(directory_routes) is dict)), 'directory_configuration')
        self.directory=directory;self.directory_routes=dict(directory_routes or {})
        for key,route in self.directory_routes.items():
            require(type(key) is tuple and len(key)==4 and key[2] in ROLES
                    and type(route) is DirectoryAdmission and
                    (route.principal,route.task_id,route.role,route.mode)==(key[0],key[1],ROLES[key[2]][0],key[3]),
                    'directory_mapping_scope')
        if directory is not None:
            require(enrollments is None or (type(enrollments) is EnrollmentStore and
                    enrollments.directory is directory and enrollments.pin==pin),'directory_enrollment_configuration')
            self.enrollments=enrollments if enrollments is not None else EnrollmentStore(directory=directory,pin=pin)
        else:
            self.enrollments = enrollments if enrollments is not None else EnrollmentStore()
        # Reuse the exact existing journal guard; no alternate task lock or view.
        self.guard = JournalRepository(retained, journal, None, data_scope=data_scope,
                                       authenticate=self.authenticate).transaction_guard

    @contextmanager
    def transaction(self):
        with self.guard():
            conn = self.connect()
            try:
                require(not conn.autocommit, 'transaction_required')
                with conn:
                    yield conn
            finally:
                conn.close()

    def _policy(self, conn, pub, mode):
        require((pub.installation_id, pub.environment) == (self.pin.installation, self.pin.environment),
                'installation_scope')
        if mode == 'execute':
            require(pub.restore_epoch == self.pin.epoch, 'installation_epoch')
        self.enrollments.installations.check(conn, self.pin, execute=mode == 'execute')
        policy = self.policy(conn, pub, mode)
        require(type(policy) is Policy, 'policy_missing')
        if mode == 'execute':
            require(policy.required_checks == pub.required_checks, 'check_profile_mismatch')
        return policy

    def _expected(self, pub, role, policy, mode):
        seat, reference = assignment(self.journal, pub, role, self.data_scope, executing=mode == 'execute')
        return seat, dict(principal=pub.principal_id, task_id=pub.task_id,
                          role=ROLES[role][0], assignment_ref=reference,
                          policy_version=policy.version, mode=mode)

    def _identity(self, conn, subject, credential_id, seat, mode):
        require(uuid(credential_id) and subject.actor_id == seat, 'enrollment_actor')
        require(self.qualified(conn, self.pin, subject, mode) is True, 'runtime_unqualified')
        return Identity(subject.actor_id, credential_id, subject.family, subject.failure_domain)

    def _participant(self,conn,pub,checked,seat,role,mode):
        subject=checked.subject;bound=None;qualified_until=None
        if self.directory is not None:
            route=self.directory_routes.get((pub.principal_id,pub.task_id,role,mode))
            require(route is not None,'directory_mapping_missing')
            if role in ('publisher','verifier'):
                require(route.operation==pub.request.operation,'directory_operation_mismatch')
            mapped=route.check(conn,self.pin,self.directory,subject,mode=mode,read_scopes=(self.data_scope,))
            require(mapped.parent==checked.parent,'directory_parent_mismatch')
            bound=mapped.expires_at
        identity=self._identity(conn,subject,checked.credential_id,seat,mode)
        if self.directory is not None:
            # Exact independently recorded qualification already checked above;
            # bind its profile to the installed directory card, retain its lock.
            with conn.cursor() as cur:
                cur.execute('''SELECT profile,expires_at FROM guild.mc_observed_qualifications
                    WHERE qualification_ref=%s AND installation=%s AND environment=%s AND restore_epoch=%s
                    AND subject=%s::jsonb AND revoked_at IS NULL FOR UPDATE''',
                    (subject.qualification_ref,self.pin.installation,self.pin.environment,self.pin.epoch,
                     json.dumps(asdict(subject),sort_keys=True)))
                row=cur.fetchone()
            require(row is not None and row[0]==route.profile_ref,'directory_qualification_profile')
            qualified_until=row[1]
        with conn.cursor() as cur:cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
        limits=[checked.credential_expires_at]+[x for x in (checked.parent_expires_at,bound,qualified_until) if x is not None]
        require(min(limits)>now,'participant_authority_expired')
        return ParticipantCheck(identity,checked,bound,qualified_until,now)

    def token_snapshot(self,conn,pub,token,role,policy,mode):
        """Current borrowed transaction only; includes no plaintext credentials."""
        seat,expected=self._expected(pub,role,policy,mode)
        checked=self.enrollments.authenticate_snapshot(conn,self.pin,token,**expected)
        return self._participant(conn,pub,checked,seat,role,mode)

    def _token(self, conn, pub, token, role, policy, mode):
        return self.token_snapshot(conn,pub,token,role,policy,mode).identity

    def resolve(self, token, role, pub):
        require(role in ('author', 'test', 'review'), 'evidence_role')
        with self.transaction() as conn:
            policy = self._policy(conn, pub, 'execute')
            return self._token(conn, pub, token, role, policy, 'execute')

    def _retained_snapshot(self, conn, pub, who, role, policy):
        require(type(who) is Identity and uuid(who.session), 'evidence_enrollment')
        seat, expected = self._expected(pub, role, policy, 'execute')
        checked=self.enrollments.check_snapshot(conn,self.pin,who.session,**expected)
        participant=self._participant(conn,pub,checked,seat,role,'execute')
        require(participant.identity==who,'evidence_identity_changed')
        return participant

    def _retained_identity(self,conn,pub,who,role,policy):
        return self._retained_snapshot(conn,pub,who,role,policy).enrollment.subject

    def _delivered(self, pub, who, role):
        expected = encoded({'publication': pub.request.arguments_sha256,
                            'artifact': pub.artifact_sha256, 'identity': asdict(who)})
        require(self.kept.resolve(pub.scope[:2], 'delivery',
            [pub.request.arguments_sha256, asdict(who), role, pub.artifact_sha256]) == expected,
            'artifact_not_delivered')

    def authenticate(self, conn, pub, mode):
        """Borrow publisher transaction; caller MUST hold journal guard through commit."""
        require(mode in ('execute', 'reconcile'), 'authority_mode')
        policy = self._policy(conn, pub, mode)
        role = 'publisher' if mode == 'execute' else 'verifier'
        participants=[self.token_snapshot(conn,pub,self.credentials(mode),role,policy,mode)]
        if mode == 'reconcile':
            # Observer checks its own current authority, not old work credentials.
            # This branch never prepares/dispatches a grant or checks old quality.
            return policy.version
        self._controls(conn,pub)
        verify_quality_binding(self.kept, pub)
        evidence = decode_quality(self.kept.resolve(pub.scope[:2], 'quality', pub.quality_ref))
        validate_quality(pub, evidence)
        author_check=self._retained_snapshot(conn,pub,evidence.author,'author',policy)
        participants.append(author_check);author=author_check.enrollment.subject
        original_identity = verify_producer(self.kept, pub, evidence.author)
        original_subject = author
        if original_identity != evidence.author:
            provenance = getattr(self.enrollments, 'read_provenance', None)
            require(callable(provenance), 'original_provenance_unavailable')
            original_subject = provenance(conn, self.pin, original_identity.session,
                principal=pub.principal_id, task_id=pub.task_id, role='author')
            require(type(original_subject) is Subject and Identity(original_subject.actor_id,
                    original_identity.session, original_subject.family, original_subject.failure_domain)
                    == original_identity, 'original_provenance_changed')
        verifier_seat, _ = assignment(self.journal, pub, 'review', self.data_scope, executing=True)
        require(len(evidence.reviews) == 1 and evidence.reviews[0].reviewer.actor == verifier_seat,
                'required_reviewer_set')
        for role, people in (('test', (c.runner for c in evidence.checks)),
                             ('review', (r.reviewer for r in evidence.reviews))):
            for who in people:
                checked=self._retained_snapshot(conn,pub,who,role,policy)
                participants.append(checked);subject=checked.enrollment.subject
                # UUID uniqueness alone cannot turn the same runtime session into
                # independent work, even if issued different role credentials.
                require(all((subject.runtime_id, subject.instance_id, subject.session_key) !=
                        (origin.runtime_id, origin.instance_id, origin.session_key)
                        for origin in (author, original_subject)), 'session_not_independent')
                self._delivered(pub, who, role)
                if policy.different_failure_domain:
                    require(all(who.failure_domain != origin.failure_domain
                            for origin in (evidence.author, original_identity)), 'failure_domain_not_independent')
                if role == 'review' and policy.different_review_family:
                    require(all(who.family != origin.family for origin in (evidence.author, original_identity)),
                            'review_family_not_independent')
        import json
        operation = json.loads(self.kept.resolve(pub.scope[:2], 'operation', pub.operation_id))
        self.enrollments.installations.check_grant(conn, self.pin, operation['grant_id'], pub.principal_id)
        with conn.cursor() as cur:cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
        require(all(limit>now for p in participants for limit in
            (p.enrollment.credential_expires_at,p.enrollment.parent_expires_at,p.binding_expires_at,p.qualification_expires_at)
            if limit is not None),'participant_authority_expired')
        return policy.version

    def _controls(self,conn,pub):
        """Borrow current journal/installation locks; never suppress readback."""
        from core.minimoi_actions.scoped_control import ScopedControls,ExecutionScope
        from services.partnership_tasks.question_service import pending_resume
        from services.partnership_tasks.journal import Refused
        require(type(pub.task_id) is str and re.fullmatch(r'[A-Za-z0-9_-]+',pub.task_id),'control_ancestry')
        try:
            pending=pending_resume(self.journal,self.journal.read('tasks/'+pub.task_id+'.json'))
        except Refused:
            raise ActionContractError('question_ancestry_invalid') from None
        require(not pending,'question_resume_pending')
        current=pub.task_id;chain=[]
        while current:
            require(type(current) is str and re.fullmatch(r'[A-Za-z0-9_-]+',current)
                    and current not in chain and len(chain)<65,'control_ancestry')
            task=self.journal.read('tasks/'+current+'.json')
            require(task is not None and task['environment']==pub.environment
                    and task['data_scope']==self.data_scope,'control_ancestry')
            chain.append(current);current=task.get('parent_ref')
        # Publication actor is the accountable lead; author is the current holder.
        # Role assignments are checked using the same exact interval as enrollment.
        seats={assignment(self.journal,pub,role,self.data_scope,executing=True)[0]
               for role in ('publisher','author')}
        for seat in sorted(seats):
            ScopedControls().check(conn,self.pin,ExecutionScope(pub.principal_id,
                pub.task_id,seat,tuple(chain[1:])))
