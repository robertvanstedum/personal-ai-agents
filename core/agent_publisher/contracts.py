"""Trusted service contracts, NEVER deserialize these from worker assertions.

The injected repository authenticates evidence and owner approval, retains the
immutable publication manifest, and supplies the current task/restore fence.
This package owns no task, evidence, grant or outcome table.
"""
from dataclasses import asdict, dataclass
import hashlib
import json
import re
from uuid import UUID

from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.requests import ToolRequest


def require(condition, code):
    if not condition:
        raise ActionContractError('publisher_' + code)


def digest(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def identifier(value):
    return type(value) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,255}', value) is not None


def uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


@dataclass(frozen=True)
class Publication:
    """Retained before grant compilation; all fields are part of exact approval.

    target is an opaque allowlisted resource ID, not a URL or worker path.
    artifact_sha256 covers ALL bytes delivered to the target (including metadata).
    base_revision/result_revision pin the source edition, never a mutable branch.
    required_checks is fixed by trusted assignment policy, never the worker.
    """
    operation_id: str
    principal_id: str
    environment: str
    installation_id: str
    restore_epoch: str
    task_id: str
    control_version: str
    artifact_sha256: str
    base_revision: str
    result_revision: str
    target: str
    target_version: str
    quality_ref: str
    required_checks: tuple[str, ...]
    draft: bool = True

    def __post_init__(self):
        require(uuid(self.operation_id) and uuid(self.quality_ref), 'reference_invalid')
        require(self.environment in ('dev', 'prod'), 'scope_invalid')
        require(all(identifier(getattr(self, f)) for f in (
            'principal_id', 'installation_id', 'restore_epoch', 'task_id',
            'control_version', 'base_revision', 'result_revision', 'target', 'target_version')),
            'binding_invalid')
        require(digest(self.artifact_sha256) and type(self.draft) is bool, 'artifact_invalid')
        require(type(self.required_checks) is tuple and 0 < len(self.required_checks) <= 64
                and all(identifier(x) for x in self.required_checks)
                and len(set(self.required_checks)) == len(self.required_checks), 'profile_invalid')

    @property
    def request(self):
        return ToolRequest('artifact.publish', 1,
                           json.dumps(asdict(self), sort_keys=True).encode())

    @property
    def scope(self):
        return self.principal_id, self.environment, self.operation_id


@dataclass(frozen=True)
class Identity:
    """Resolved from authenticated enrollment by evidence service, not payload."""
    actor: str
    session: str
    family: str
    failure_domain: str


@dataclass(frozen=True)
class Check:
    name: str
    artifact_sha256: str
    environment_sha256: str
    log_sha256: str
    command: tuple[str, ...]
    exit_code: int | None
    status: str
    runner: Identity


@dataclass(frozen=True)
class Review:
    artifact_sha256: str
    reviewer: Identity
    verdict: str
    blocking_findings: tuple[str, ...]
    report_sha256: str


@dataclass(frozen=True)
class QualityEvidence:
    reference: str
    principal_id: str
    environment: str
    task_id: str
    artifact_sha256: str
    author: Identity
    checks: tuple[Check, ...]
    reviews: tuple[Review, ...]


def validate_quality(pub, evidence):
    """Strict publication policy: no failed/missing/waived/NA required checks.

    The trusted evidence repository must provide the complete review set and
    verify log/report contents and artifact-access attestations on lookup.
    No central executor may manufacture independent identities for both roles.
    """
    require(type(evidence) is QualityEvidence, 'evidence_missing')
    require((evidence.reference, evidence.principal_id, evidence.environment,
             evidence.task_id, evidence.artifact_sha256) ==
            (pub.quality_ref, pub.principal_id, pub.environment, pub.task_id,
             pub.artifact_sha256), 'evidence_binding')

    def identity(who):
        require(type(who) is Identity and all(identifier(x) for x in asdict(who).values()),
                'identity_invalid')

    identity(evidence.author)
    require(type(evidence.checks) is tuple and type(evidence.reviews) is tuple,
            'evidence_invalid')
    require(0 < len(evidence.checks) <= 64 and 0 < len(evidence.reviews) <= 32,
            'evidence_missing')
    names = []
    for check in evidence.checks:
        require(type(check) is Check, 'check_invalid')
        identity(check.runner)
        require(check.runner.actor != evidence.author.actor and
                check.runner.session != evidence.author.session, 'check_not_independent')
        require(check.artifact_sha256 == pub.artifact_sha256, 'check_artifact')
        require(check.status == 'passed' and type(check.exit_code) is int and
                check.exit_code == 0, 'check_not_passed')
        require(digest(check.log_sha256) and digest(check.environment_sha256)
                and type(check.command) is tuple and bool(check.command)
                and all(type(x) is str and x for x in check.command), 'check_proof_missing')
        names.append(check.name)
    require(len(names) == len(set(names)) and set(names) == set(pub.required_checks),
            'check_profile_mismatch')
    for review in evidence.reviews:
        require(type(review) is Review, 'review_invalid')
        identity(review.reviewer)
        require(review.reviewer.actor != evidence.author.actor and
                review.reviewer.session != evidence.author.session, 'review_not_independent')
        require(review.artifact_sha256 == pub.artifact_sha256 and digest(review.report_sha256),
                'review_artifact')
        require(review.verdict == 'approved' and type(review.blocking_findings) is tuple
                and not review.blocking_findings, 'review_blocked')


@dataclass(frozen=True)
class Readback:
    """A trusted target adapter's persisted observation, never send()'s reply.

    matched means exact manifest + bytes + target version verified, with one
    physical target object. Absent, multiple, conflicting or incomplete results
    are unknown; even a negative lookup cannot authorize a second send.
    """
    state: str
    request_sha256: str | None = None
    evidence_ref: str | None = None


def verify_bytes(pub, artifact):
    require(type(artifact) is bytes and hashlib.sha256(artifact).hexdigest() ==
            pub.artifact_sha256, 'artifact_mismatch')
