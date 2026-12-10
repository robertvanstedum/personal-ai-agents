"""Internal authenticated pre-seal candidate writer, not publication authority.

Only completed canonical Journal evidence is discoverable. No task/grant/effect
writes; public IDs are checked against actual credentials, never authentication.
"""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
from uuid import UUID

import psycopg2
from core.canonical_json import digest
from core.agent_publisher.contracts import Publication, Identity, verify_bytes
from core.agent_publisher.enrolled import EnrolledAuthority, Policy, assignment
from core.agent_publisher.retained import encoded, verify_producer, verify_quality_binding
from core.minimoi_actions.context import ActionContractError
from core.workshop_journal.errors import SourceRefused
from core.minimoi_actions.scoped_control import transaction, ScopedControls, ExecutionScope
from services.partnership_tasks import contracts
from services.partnership_tasks.journal import Plan, Refused
from services.partnership_tasks.service import TaskService, _Planner

KIND = 'task.record_publication_candidate'
SCHEMA = 'minimoi.publication_candidate/1'
MAX_BYTES = 32768


def need(ok, code='publication_candidate_invalid'):
    if not ok:
        raise Refused(code)


def public_id(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def publication(value):
    need(type(value) is dict and type(value.get('required_checks')) is list)
    try:
        return Publication(**{**value, 'required_checks': tuple(value['required_checks'])})
    except (ValueError, TypeError):
        raise Refused('publication_candidate_invalid') from None


def command_bytes(pub, *, data_scope, author_id, test_id, reviewer_ids, original_author_id):
    """Canonical serialization only. Public IDs remain untrusted until record()."""
    need(type(pub) is Publication and type(reviewer_ids) is tuple and len(reviewer_ids) == 1)
    need(all(public_id(v) for v in (author_id, test_id, original_author_id, *reviewer_ids)))
    need(len({author_id, test_id, *reviewer_ids}) == 3)
    try:
        revision, fence = (int(x) for x in pub.control_version.split(':'))
        need(revision >= 1 and fence >= 0 and pub.control_version == f'{revision}:{fence}')
    except (ValueError, TypeError):
        raise Refused('publication_candidate_invalid') from None
    payload = dict(publication=asdict(pub), author_id=author_id, test_id=test_id,
                   reviewer_ids=list(reviewer_ids), original_author_id=original_author_id)
    # One immutable candidate per existing publication operation, never per retry.
    cid = 'cmd-pub-' + hashlib.sha256(encoded(list(pub.scope))).hexdigest()
    cmd = dict(schema='minimoi.partnership.command/1', command_id=cid, kind=KIND,
               target=dict(type='task', id=pub.task_id), expected_revision=revision,
               payload=payload, payload_digest=digest(payload), environment=pub.environment,
               data_scope=data_scope, basis_ref=None, causal_parent=None, session_id=None,
               runtime=dict(kind='deterministic', model=None, provider=None,
                            build='publication_candidates/1', config_version=None), event_at=None)
    raw = encoded(cmd)
    need(len(raw) <= MAX_BYTES)
    return raw


def validate_plan(plan):
    """Journal-only zero-write exception; unrelated/malformed empty plans refuse."""
    if (type(plan) is not Plan or plan.kind != KIND or plan.writes or
            type(plan.revision) is not int or plan.revision < 1):
        raise ValueError('plan paths must be unique store-relative document paths')
    candidate = plan.evidence.get('publication_candidate')
    if (len(encoded(plan.evidence)) > MAX_BYTES or
            contracts.errors('command', 'publication_candidate', candidate)):
        raise ValueError('invalid publication candidate evidence')
    pub = publication(candidate['publication'])
    need(pub.request.arguments_sha256 == candidate['request_sha256'])
    need(plan.revision == int(pub.control_version.split(':')[0]))
    need(plan.evidence.get('environment') == pub.environment
         and plan.evidence.get('links', {}).get('task_id') == pub.task_id)


class PublicationCandidates:
    def __init__(self, service, authority, *, broker_token, broker_binding_id):
        need(type(service) is TaskService and type(authority) is EnrolledAuthority)
        need(authority.journal is service.journal and authority.pin.environment == service.environment)
        need(type(broker_token) is str and bool(broker_token) and type(broker_binding_id) is str)
        self.service, self.authority = service, authority
        self._broker_token, self.broker_binding_id = broker_token, broker_binding_id

    def _binding(self, pub, scope):
        b = self.service.bindings.resolve(self._broker_token, self.service._clock())
        need(b is not None and b.binding_id == self.broker_binding_id
             and b.origin in ('agent', 'platform') and b.operations == frozenset({KIND})
             and (b.principal, b.environment) == pub.scope[:2]
             and scope == self.authority.data_scope and scope in b.scopes and scope in b.read_scopes,
             'publication_candidate_broker_refused')
        need(sum(v.binding_id == b.binding_id for v in self.service.bindings._by_hash.values()) == 1,
             'publication_candidate_broker_refused')
        return b

    def _broker(self, conn, pub, binding, *, replay):
        a = self.authority
        policy = a._policy(conn, pub, 'execute')
        need(type(policy) is Policy)
        # Exact replay does not reinstate prior task execution; authenticate the
        # CURRENT publisher and assignment without requiring old control_version.
        seat, ref = assignment(a.journal, pub, 'publisher', a.data_scope, executing=not replay)
        cid, subject = a.enrollments.authenticate_credential(conn, a.pin, a.credentials('execute'),
            principal=pub.principal_id, task_id=pub.task_id, role='publisher',
            assignment_ref=ref, policy_version=policy.version)
        who = a._identity(conn, subject, cid, seat, 'execute')
        need(who.actor == binding.seat, 'publication_candidate_broker_refused')
        return policy, who

    def _live_credentials(self, conn, pub, credential_ids):
        """One final time bound over already-authenticated, already-locked rows.

        No new locks or authority callbacks here. Sample the DB clock AFTER
        reading every selected row, so earlier credentials cannot expire during
        later policy/qualification callbacks and still enter a new intent.
        """
        ids = tuple(credential_ids)
        need(1 <= len(ids) <= 4 and len(set(ids)) == len(ids)
             and all(public_id(cid) for cid in ids), 'publication_candidate_credential_changed')
        with conn.cursor() as cur:
            cur.execute('''SELECT credential_id::text,expires_at,revoked_at,observation_only
                FROM guild.mc_runtime_enrollments
                WHERE credential_id=ANY(%s::uuid[]) AND installation=%s AND environment=%s
                  AND restore_epoch=%s AND principal=%s AND task_id=%s''',
                (list(ids), self.authority.pin.installation, self.authority.pin.environment,
                 self.authority.pin.epoch, pub.principal_id, pub.task_id))
            rows = cur.fetchall()
            cur.execute('SELECT clock_timestamp()')
            now = cur.fetchone()[0]
        need({row[0] for row in rows} == set(ids)
             and all(expiry > now and revoked is None and not observation
                     for _, expiry, revoked, observation in rows),
             'publication_candidate_credential_expired')

    def record(self, raw, *, author_token, test_token, review_tokens):
        need(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES)
        try:
            cmd = json.loads(raw)
            need(encoded(cmd) == raw and not contracts.errors('command', 'command', cmd))
            p = cmd['payload']; pub = publication(p['publication'])
            expected = command_bytes(pub, data_scope=cmd['data_scope'], author_id=p['author_id'],
                test_id=p['test_id'], reviewer_ids=tuple(p['reviewer_ids']), original_author_id=p['original_author_id'])
            need(raw == expected and type(review_tokens) is tuple and len(review_tokens) == 1)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise Refused('publication_candidate_invalid') from None
        binding = self._binding(pub, cmd['data_scope'])
        cdigest = digest({'command': cmd, 'seat': binding.seat, 'binding': binding.binding_id})
        candidate = None
        @contextmanager
        def admission(seen):
            nonlocal candidate
            need(self._binding(pub, cmd['data_scope']) == binding, 'publication_candidate_broker_refused')
            conn = self.authority.connect()
            try:
                need(not conn.autocommit and conn.get_transaction_status() == 0, 'publication_candidate_transaction_required')
                with conn:
                    transaction(conn)
                    policy, broker = self._broker(conn, pub, binding, replay=seen is not None)
                    need(self._binding(pub, cmd['data_scope']) == binding, 'publication_candidate_broker_refused')
                    if seen is not None:
                        latest, current = self._broker(conn, pub, binding, replay=True)
                        need(latest == policy and current == broker, 'publication_candidate_broker_changed')
                        need(self._binding(pub, cmd['data_scope']) == binding, 'publication_candidate_broker_refused')
                        self._live_credentials(conn, pub, (broker.session,))
                        # Journal compares exact canonical command digest before returning receipt.
                        yield None
                        return
                    a = self.authority
                    task = a.journal.read('tasks/' + pub.task_id + '.json')
                    need(task is not None and task['revision'] == cmd['expected_revision'])
                    # New candidate registration is admission, not readback.
                    current = pub.task_id; chain = []
                    while current:
                        need(current not in chain and len(chain) < 65)
                        row = a.journal.read('tasks/' + current + '.json')
                        need(row is not None and row['environment'] == pub.environment
                             and row['data_scope'] == a.data_scope, 'publication_candidate_task_scope')
                        need(row['state'] in ('submitted', 'working', 'completed') and
                             (row.get('waiting') or {}).get('reason') != 'lead_unavailable',
                             'publication_candidate_task_held')
                        chain.append(current); current = row.get('parent_ref')
                    for role in ('publisher', 'author'):
                        seat = assignment(a.journal, pub, role, a.data_scope, executing=True)[0]
                        ScopedControls().check(conn, a.pin, ExecutionScope(pub.principal_id, pub.task_id, seat, tuple(chain[1:])))
                    tokens = {'author': author_token, 'test': test_token, 'review': review_tokens[0]}
                    identities = {role: a._token(conn, pub, token, role, policy, 'execute') for role, token in tokens.items()}
                    need(identities['author'].session == p['author_id'] and identities['test'].session == p['test_id']
                         and [identities['review'].session] == p['reviewer_ids'], 'publication_candidate_credential_changed')
                    verify_quality_binding(a.kept, pub)
                    verify_bytes(pub, a.kept.get(pub.artifact_sha256))
                    original = verify_producer(a.kept, pub, identities['author'])
                    need(original.session == p['original_author_id'], 'publication_candidate_producer_changed')
                    origin = a.enrollments.read_provenance(conn, a.pin, original.session,
                        principal=pub.principal_id, task_id=pub.task_id, role='author')
                    need(Identity(origin.actor_id, original.session, origin.family, origin.failure_domain) == original,
                         'publication_candidate_producer_changed')
                    candidate = dict(schema=SCHEMA, **p, request_sha256=pub.request.arguments_sha256,
                        policy_version=policy.version,
                        assignments={r: assignment(a.journal, pub, r, a.data_scope, executing=True)[1]
                                     for r in ('publisher', 'author', 'test', 'review')},
                        broker_credential_id=broker.session, command_sha256=hashlib.sha256(raw).hexdigest())
                    def final(plan):
                        validate_plan(plan)
                        need(self._binding(pub, cmd['data_scope']) == binding, 'publication_candidate_broker_refused')
                        latest, who = self._broker(conn, pub, binding, replay=False)
                        need(latest == policy and who == broker, 'publication_candidate_broker_changed')
                        for role, token in tokens.items():
                            need(a._token(conn, pub, token, role, latest, 'execute') == identities[role],
                                 'publication_candidate_credential_changed')
                        last_policy, last_broker = self._broker(conn, pub, binding, replay=False)
                        need(last_policy == policy and last_broker == broker, 'publication_candidate_broker_changed')
                        need(self._binding(pub, cmd['data_scope']) == binding, 'publication_candidate_broker_refused')
                        self._live_credentials(conn, pub, (broker.session, *(who.session for who in identities.values())))
                    yield final
            finally:
                conn.close()
        def plan():
            planner = _Planner(self.service, cmd, binding)
            planner.links['task_id'] = pub.task_id
            result = planner.finish([], cmd['expected_revision'])
            result.evidence['publication_candidate'] = candidate
            return result
        try:
            return self.service.journal.run(cmd['command_id'], cdigest, plan, admission_context=admission)
        except ActionContractError as exc:
            return self.service.journal._result(cmd['command_id'], 'refused', code=str(exc))
        except SourceRefused:
            return self.service.journal._result(cmd['command_id'], 'refused', code='publication_candidate_provenance_unavailable')
        except psycopg2.Error:
            return self.service.journal._result(cmd['command_id'], 'failed', code='store_unavailable')
