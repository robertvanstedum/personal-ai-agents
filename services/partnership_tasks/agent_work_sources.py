"""Trusted, observation-only v2 interfaces. No database or worker ingress here."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Scope:
    installation: str
    environment: str
    epoch: str
    principal: str
    read_scopes: tuple[str, ...]


@dataclass(frozen=True)
class AncestorAnchor:
    task_id: str
    data_scope: str
    revision: int
    fence_generation: int


@dataclass(frozen=True)
class AssignmentAnchor:
    scheme: str
    role: str
    assignment_role: str
    seat: str
    owner_task_id: str
    assignment_ref: str


@dataclass(frozen=True)
class TaskAnchor:
    task_id: str
    revision: int
    fence_generation: int
    interpretation_id: str | None
    data_scope: str
    intent_digest: str
    artifact_sets: tuple[tuple[str, tuple[str, ...]], ...]
    ancestors: tuple[AncestorAnchor, ...] = ()
    ancestry_complete: bool = False
    assignments: tuple[AssignmentAnchor, ...] = ()


@dataclass(frozen=True)
class AdmissionAnchor:
    task_id: str
    operation_id: str
    card_id: str
    bundle_digest: str
    fence_generation: int
    data_scope: str


@dataclass(frozen=True)
class Observation:
    scope: Scope
    query_digest: str
    version: str
    observed_at: str
    expires_at: str
    records: tuple[dict, ...]
    coverage: str = 'unspecified'
    coverage_details: tuple[dict, ...] = ()


class Observer(Protocol):
    def read(self, kind: str, scope: Scope, query_digest: str,
             tasks: tuple[TaskAnchor, ...], admissions: tuple[AdmissionAnchor, ...]) -> Observation:
        """Bounded trusted read; no mutations, credentials, worker assertions or probes."""
        ...
