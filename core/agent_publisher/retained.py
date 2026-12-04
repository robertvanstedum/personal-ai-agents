"""Private immutable publisher inputs, NOT a task/effect/identity authority.

Only the trusted admission/test/review broker may write this root. Workers cannot
mount it or call seal(). Identity resolution is mandatory, independently owned,
and fail-closed; no production enrollment implementation is invented here.
"""
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
import hashlib
import fcntl
import json
import os
from pathlib import Path
import re
import time

from core.minimoi_actions.context import ActionContext
from core.minimoi_actions.grants import GrantExecution
from core.minimoi_actions.receipts import EffectIntent
from core.workshop_journal.artifacts import capture_file
from .contracts import (Publication, QualityEvidence, Identity, Check, Review,
                        require, digest, uuid, identifier, validate_quality, verify_bytes)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


class Retained:
    """Content-addressed immutable bytes with scoped create-once references.

    Bounded safe file capture reuses Workshop's symlink/hardlink/race protection.
    A partially written/crashed object fails closed; it is never silently repaired.
    Root/ancestors must be operator-owned, not concurrently worker-renamable.
    """
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(not self.root.is_symlink(), 'retained_root')
        for name in ('objects', 'references'):
            (self.root / name).mkdir(mode=0o700, exist_ok=True)
            require(not (self.root / name).is_symlink(), 'retained_root')

    def _write(self, relative, raw):
        require(type(raw) is bytes and 0 < len(raw) <= 16 * 1024 * 1024, 'retained_size')
        path = self.root / relative
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
        except FileExistsError:
            require(capture_file(str(self.root), relative) == raw, 'immutable_conflict')
            return
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except BaseException:
            # Partial inputs are held, not replaced or interpreted as complete.
            raise

    def put(self, raw):
        sha = hashlib.sha256(raw).hexdigest()
        self._write('objects/' + sha, raw)
        return sha

    def get(self, sha):
        require(digest(sha), 'retained_digest')
        raw = capture_file(str(self.root), 'objects/' + sha)
        require(hashlib.sha256(raw).hexdigest() == sha, 'retained_corrupt')
        return raw

    def bind(self, scope, kind, reference, raw):
        key = hashlib.sha256(encoded([scope, kind, reference])).hexdigest()
        sha = self.put(raw)
        self._write('references/' + key, sha.encode())
        return sha

    def resolve(self, scope, kind, reference):
        key = hashlib.sha256(encoded([scope, kind, reference])).hexdigest()
        sha = capture_file(str(self.root), 'references/' + key).decode('ascii')
        return self.get(sha)


class EvidenceBroker:
    """Authenticated artifact delivery and immutable evidence capture.

    resolve(token, role, pub) MUST derive actor/session/family/failure-domain from
    trusted enrollment, verify current scope/qualification and refuse forged or
    revoked sessions. Existing task seat names/session fields alone are inadequate.
    No default resolver; no worker-provided Identity accepted at these methods.
    test_runner is a trusted fixed-command runner; clients cannot supply exit codes.
    """
    def __init__(self, retained, resolve, test_runner):
        self.kept, self.resolve, self.test_runner = retained, resolve, test_runner

    def _identity(self, token, role, pub):
        who = self.resolve(token, role, pub)
        require(type(who) is Identity, 'session_unqualified')
        self.kept.bind(pub.scope[:2], 'quality-publication', pub.quality_ref,
                       encoded(pub.request.arguments_sha256))
        return who

    def submit(self, token, pub, artifact):
        """Authenticate exact producer at artifact ingestion, before review.
        The enrollment resolver must also verify this actor is an authorized
        producer of this task. First submission provenance is immutable; a
        second qualified author cannot relabel the same task/artifact later.
        """
        who = self._identity(token, 'author', pub)
        verify_bytes(pub, artifact)
        self.kept.put(artifact)
        self.kept.bind(pub.scope[:2], 'producer', [pub.task_id, pub.artifact_sha256], encoded(asdict(who)))

    def deliver(self, token, role, pub):
        who = self._identity(token, role, pub)
        raw = self.kept.get(pub.artifact_sha256)
        verify_bytes(pub, raw)
        self.kept.bind(pub.scope[:2], 'delivery', [pub.request.arguments_sha256, asdict(who), role, pub.artifact_sha256],
                       encoded({'publication': pub.request.arguments_sha256, 'artifact': pub.artifact_sha256, 'identity': asdict(who)}))
        return raw

    def adopt(self, token, pub, *, report):
        """Fresh same-actor attestation; never replace original producer provenance.

        A trusted caller selects a new exact publication/quality reference and
        delivers its bytes to this current author credential before adoption.
        Test/review evidence must be recaptured for that exact request.
        """
        who = self._identity(token, 'author', pub)
        self._delivered(who, 'author', pub)
        verify_bytes(pub, self.kept.get(pub.artifact_sha256))
        original = Identity(**json.loads(self.kept.resolve(pub.scope[:2], 'producer',
                              [pub.task_id, pub.artifact_sha256])))
        require(who.actor == original.actor and who.session != original.session,
                'adoption_author_mismatch')
        record = {'publication': pub.request.arguments_sha256, 'artifact': pub.artifact_sha256,
                  'original_producer': asdict(original), 'adopter': asdict(who),
                  'report': self.kept.put(report)}
        self.kept.bind(pub.scope[:2], 'adoption', pub.quality_ref, encoded(record))
        return record

    def _delivered(self, who, role, pub):
        expected = encoded({'publication': pub.request.arguments_sha256, 'artifact': pub.artifact_sha256, 'identity': asdict(who)})
        require(self.kept.resolve(pub.scope[:2], 'delivery',
                [pub.request.arguments_sha256, asdict(who), role, pub.artifact_sha256]) == expected, 'artifact_not_delivered')

    def tests(self, token, pub):
        who = self._identity(token, 'test', pub)
        self._delivered(who, 'test', pub)
        checks = self.test_runner.run(pub, self.kept.get(pub.artifact_sha256), who, self.kept)
        self.kept.bind(pub.scope[:2], 'tests', pub.quality_ref,
                       encoded([asdict(check) for check in checks]))
        return checks

    def review(self, token, pub, *, verdict, blocking_findings, report):
        who = self._identity(token, 'review', pub)
        self._delivered(who, 'review', pub)
        require(verdict in ('approved', 'rejected') and type(blocking_findings) is tuple
                and all(type(x) is str and x for x in blocking_findings), 'review_invalid')
        review = Review(pub.artifact_sha256, who, verdict, blocking_findings, self.kept.put(report))
        self.kept.bind(pub.scope[:2], 'review', [pub.quality_ref, who.session], encoded(asdict(review)))
        return review

    def seal(self, pub, *, author_token, review_tokens):
        """Trusted admission selects the complete required reviewer set, not a worker.
        Later task verdict changes invalidate the control revision at dispatch.
        """
        author = self._identity(author_token, 'author', pub)
        verify_producer(self.kept, pub, author)
        rows = json.loads(self.kept.resolve(pub.scope[:2], 'tests', pub.quality_ref))
        checks = tuple(Check(**{**r, 'command': tuple(r['command']), 'runner': Identity(**r['runner'])}) for r in rows)
        reviews = []
        for token in review_tokens:
            who = self._identity(token, 'review', pub)
            row = json.loads(self.kept.resolve(pub.scope[:2], 'review', [pub.quality_ref, who.session]))
            require(row['reviewer'] == asdict(who), 'review_identity_changed')
            reviews.append(Review(**{**row, 'reviewer': who, 'blocking_findings': tuple(row['blocking_findings'])}))
        evidence = QualityEvidence(pub.quality_ref, *pub.scope[:2], pub.task_id, pub.artifact_sha256,
                                   author, checks, tuple(reviews))
        validate_quality(pub, evidence)
        self.kept.bind(pub.scope[:2], 'quality', pub.quality_ref, encoded(asdict(evidence)))
        return evidence


def verify_producer(kept, pub, author):
    original_raw = kept.resolve(pub.scope[:2], 'producer', [pub.task_id, pub.artifact_sha256])
    original = Identity(**json.loads(original_raw))
    if original == author:
        return original
    require(author.actor == original.actor and author.session != original.session,
            'producer_mismatch')
    raw = kept.resolve(pub.scope[:2], 'adoption', pub.quality_ref)
    record = json.loads(raw)
    expected = {'publication': pub.request.arguments_sha256, 'artifact': pub.artifact_sha256,
                'original_producer': asdict(original), 'adopter': asdict(author),
                'report': record.get('report')}
    require(raw == encoded(expected) and digest(expected['report']), 'adoption_binding')
    kept.get(expected['report'])
    require(kept.resolve(pub.scope[:2], 'delivery',
            [pub.request.arguments_sha256, asdict(author), 'author', pub.artifact_sha256])
            == encoded({'publication': pub.request.arguments_sha256, 'artifact': pub.artifact_sha256,
                        'identity': asdict(author)}), 'artifact_not_delivered')
    return original


def verify_quality_binding(kept, pub):
    require(kept.resolve(pub.scope[:2], 'quality-publication', pub.quality_ref)
            == encoded(pub.request.arguments_sha256), 'quality_publication_changed')


def decode_quality(raw):
    row = json.loads(raw)
    return QualityEvidence(**{**row, 'author': Identity(**row['author']),
        'checks': tuple(Check(**{**r, 'command': tuple(r['command']), 'runner': Identity(**r['runner'])}) for r in row['checks']),
        'reviews': tuple(Review(**{**r, 'reviewer': Identity(**r['reviewer']),
                                  'blocking_findings': tuple(r['blocking_findings'])}) for r in row['reviews'])})


class JournalRepository:
    """Concrete read-only adapter for the existing partnership task journal.

    Hold its actual writer lock through the PostgreSQL dispatch commit. No shadow
    task state. Single shared-host journal boundary only; no cross-host HA claim.
    authenticate(conn,pub,mode) is REQUIRED trusted installation/epoch + publisher/
    verifier qualification and live policy hook. It must return current policy.
    Enrollment/restore authority belongs to its owner and is not inferred here.
    """
    def __init__(self, retained, journal, grants, *, data_scope, authenticate):
        self.kept, self.journal, self.grants = retained, journal, grants
        self.data_scope, self.authenticate = data_scope, authenticate

    @contextmanager
    def transaction_guard(self):
        # Narrow bridge to existing journal internals; view(callback) cannot hold
        # a context across the caller's commit. Lock order: journal -> grant -> receipt.
        # Same OS/thread lock as Journal._locked, with bounded acquisition.
        require(self.journal._thread_lock.acquire(timeout=3), 'task_lock_busy')
        fd = None
        try:
            fd = os.open(self.journal.root / 'journal/.lock', os.O_RDWR | os.O_NOFOLLOW)
            deadline = time.monotonic() + 3
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    require(time.monotonic() < deadline, 'task_lock_busy')
                    time.sleep(.01)
            self.journal._refresh()
            yield
        finally:
            if fd is not None:
                os.close(fd)
            self.journal._thread_lock.release()

    def retain_operation(self, pub, context, intent):
        """Trusted admission only, after durable artifacts/evidence and owner approval.
        Does not issue a grant or enable a route. Immutable replay must be exact.
        """
        require(intent.request == pub.request and intent.operation_id == pub.operation_id,
                'authority_binding')
        require(context.work_id == pub.task_id and
                (context.principal_id, context.environment) == pub.scope[:2], 'authority_binding')
        self.kept.get(pub.artifact_sha256)
        verify_quality_binding(self.kept, pub)
        validate_quality(pub, decode_quality(self.kept.resolve(pub.scope[:2], 'quality', pub.quality_ref)))
        doc = {'publication': asdict(pub), 'context': {**asdict(context), 'expires_at': context.expires_at.isoformat()},
               'grant_id': intent.grant_id, 'proposal_id': intent.proposal_id,
               'target_version': intent.expected_target_version}
        self.kept.bind(pub.scope[:2], 'operation', pub.operation_id, encoded(doc))

    def _record(self, pub):
        return json.loads(self.kept.resolve(pub.scope[:2], 'operation', pub.operation_id))

    def load(self, conn, principal, environment, operation_id):
        require(uuid(operation_id), 'reference_invalid')
        doc = json.loads(self.kept.resolve((principal, environment), 'operation', operation_id))
        p = doc['publication']
        return Publication(**{**p, 'required_checks': tuple(p['required_checks'])})

    def execution(self, conn, pub):
        policy = self.authenticate(conn, pub, 'execute')
        require(identifier(policy), 'session_unqualified')
        require(re.fullmatch(r'[A-Za-z0-9_-]+', pub.task_id) is not None, 'task_id')
        task = self.journal.read('tasks/' + pub.task_id + '.json')
        require(task is not None and task['environment'] == pub.environment
                and task['data_scope'] == self.data_scope, 'task_scope')
        require(pub.control_version == f"{task['revision']}:{task['fence_generation']}"
                and task['state'] in ('working', 'completed'), 'task_fenced')
        require(task['artifact_sets'] and any(a.get('digest') == 'sha256:' + pub.artifact_sha256
                for a in task['artifact_sets'][-1]['artifacts']), 'task_artifact_changed')
        # All current blocking/no-verdict task reviews deny even if an older
        # retained evidence bundle was approved. Revision pin also invalidates it.
        latest = {r['reviewer']: r for r in task['reviews']}
        required_reviews = list(latest.values()) + [r for r in task['reviews'] if r.get('applicable_to_current')]
        require(all(r.get('verdict') == 'approve' and not r.get('no_verdict')
                    for r in required_reviews), 'task_review_blocked')
        quality = self.quality(conn, pub)
        # This bounded schema supports one authenticated producer. Refuse
        # coauthored sets until every coauthor is bound in the evidence contract.
        require(set(task['artifact_sets'][-1]['authored_by']) == {quality.author.actor},
                'task_producer_mismatch')
        doc = self._record(pub)
        c = doc['context']
        context = ActionContext(**{**c, 'expires_at': datetime.fromisoformat(c['expires_at']),
                                   'grant_ids': tuple(c['grant_ids'])})
        intent = EffectIntent(pub.operation_id, pub.request, grant_id=doc['grant_id'],
                              proposal_id=doc['proposal_id'], expected_target_version=doc['target_version'])
        return GrantExecution(self.grants, context, intent, policy)

    def quality(self, conn, pub):
        verify_quality_binding(self.kept, pub)
        evidence = decode_quality(self.kept.resolve(pub.scope[:2], 'quality', pub.quality_ref))
        for check in evidence.checks:
            self.kept.get(check.log_sha256)
            self.kept.get(check.environment_sha256)
        for review in evidence.reviews:
            self.kept.get(review.report_sha256)
        validate_quality(pub, evidence)
        verify_producer(self.kept, pub, evidence.author)
        return evidence

    def artifact(self, pub):
        return self.kept.get(pub.artifact_sha256)

    def validate_dispatch(self, conn, pub):
        require(identifier(self.authenticate(conn, pub, 'execute')), 'session_unqualified')

    def authorize_readback(self, conn, pub):
        require(identifier(self.authenticate(conn, pub, 'reconcile')), 'session_unqualified')
