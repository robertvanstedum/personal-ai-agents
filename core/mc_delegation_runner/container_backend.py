"""Controller-side execution contract; no Docker client, credentials or default operator.

Only trusted controller wiring may supply Operator. Runtime activation is separately
closed. Operator observations are never accepted from task/model result payloads.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
import threading
from functools import wraps
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Optional, Protocol, Tuple

PROFILE = 'claude-subscription-research-v1'
BUILD_PROFILE = 'claude-subscription-build-v1'
# Independent review of one exact edition: research mechanics over the result
# tree's retained read-only checkout, by a separately enrolled seat.
REVIEW_PROFILE = 'claude-subscription-review-v1'
# Required by every publication-review card and offered only by the reviewer
# seat's host. The dispatcher gives a host with a seat: capability only items
# that require it, so ordinary research never lands there, nor a review elsewhere.
REVIEW_CAPABILITY = 'seat:independent-review'
MAX_OUTPUT = 2 * 1024 * 1024


class ContractRefused(ValueError):
    pass


class OperatorUnavailable(RuntimeError):
    pass


def need(ok, code):
    if not ok:
        raise ContractRefused(code)


def timestamp(value):
    need(type(value) is str, 'timestamp_invalid')
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise ContractRefused('timestamp_invalid') from None
    need(result.tzinfo is not None and result.utcoffset().total_seconds() == 0, 'timestamp_not_utc')
    return result


def identifier(value):
    try:
        return type(value) is str and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def digest(doc):
    return 'sha256:' + hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class LaunchIntent:
    launch_id: str
    request_id: str
    generation: int
    principal: str
    environment: str
    profile_id: str
    profile_digest: str
    repository_id: str
    commit: str
    brief: str
    deadline: str
    cap_ms: int
    output_limit_bytes: int

    def __post_init__(self):
        need(identifier(self.launch_id) and identifier(self.request_id), 'launch_identity_invalid')
        need(type(self.generation) is int and self.generation > 0, 'generation_invalid')
        need(type(self.principal) is str and 0 < len(self.principal) <= 128, 'principal_invalid')
        need(self.environment == 'dev' and self.profile_id in (PROFILE,BUILD_PROFILE,REVIEW_PROFILE), 'profile_refused')
        need(type(self.profile_digest) is str and re.fullmatch(r'sha256:[0-9a-f]{64}', self.profile_digest), 'profile_digest_invalid')
        need(type(self.repository_id) is str and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', self.repository_id), 'repository_invalid')
        need(type(self.commit) is str and re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', self.commit), 'commit_invalid')
        need(type(self.brief) is str and len(self.brief.encode()) <= 32768, 'brief_bound')
        timestamp(self.deadline)
        need(type(self.cap_ms) is int and 0 < self.cap_ms <= 1800000, 'cap_invalid')
        need(type(self.output_limit_bytes) is int and 0 < self.output_limit_bytes <= MAX_OUTPUT, 'output_bound_invalid')

    @property
    def digest(self):
        return digest(asdict(self))


@dataclass(frozen=True)
class Permit:
    request_id: str
    generation: int
    lease_until: str
    checked_at: str

    def validate(self, intent, now):
        need(self.request_id == intent.request_id and type(self.generation) is int and self.generation == intent.generation, 'permit_identity_mismatch')
        checked, until = timestamp(self.checked_at), timestamp(self.lease_until)
        need(checked <= now < until and (now-checked).total_seconds() <= 5, 'permit_not_fresh')
        need(now < timestamp(intent.deadline), 'deadline_expired')


NEVER_STARTED = -1                  # the exit code of a container that was made and never ran


def never_started(containers):
    """Of a terminated observation: nothing ran in it. Takes ContainerState or its retained form."""
    return all((c['exit_code'] if type(c) is dict else c.exit_code) == NEVER_STARTED for c in containers)


@dataclass(frozen=True)
class ContainerState:
    role: str
    container_id: str
    stopped: bool
    exit_code: Optional[int]


@dataclass(frozen=True)
class Observation:
    launch_id: str
    intent_digest: str
    operator_id: str
    operator_boot_id: str
    sequence: int
    state: str
    containers: Tuple[ContainerState, ...]
    started_ns: Optional[int]
    ended_ns: Optional[int]
    stdout: bytes
    stderr: bytes
    logs_complete: bool
    truncated: bool


class Operator(Protocol):
    def launch(self, intent: LaunchIntent, permit: Permit) -> Observation: ...
    def reconcile(self, intent: LaunchIntent, permit: Optional[Permit] = None) -> Observation: ...
    def terminate(self, intent: LaunchIntent, reason: str) -> Observation: ...


def metadata(obs):
    doc=asdict(obs)
    doc["containers"]=list(doc["containers"])
    for key in ('stdout','stderr'):
        raw=doc.pop(key)
        doc[key+'_sha256']=hashlib.sha256(raw).hexdigest()
        doc[key+'_bytes']=len(raw)
    return doc


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


class Session:
    """Existing per-task journal owns intent and observations across controller restarts.

    Calling start twice never launches twice, even after a lost RPC response. A
    restart is observe/terminate only; a new task generation needs new authority.
    """
    def __init__(self, operator, operator_id, journal, *, now=lambda:datetime.now(timezone.utc)):
        need(operator is not None and type(operator_id) is str and bool(operator_id), 'trusted_operator_required')
        self.operator, self.operator_id, self.journal, self.now = operator, operator_id, journal, now
        # HostLock supplies process exclusion; serialize controller threads too.
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(str(journal.path.resolve()), threading.RLock())

    def intent(self):
        notes=[n['fields']['container_intent'] for n in self.journal.notes('usage') if 'container_intent' in n['fields']]
        need(len(notes)<=1, 'ambiguous_launch_intent')
        return LaunchIntent(**notes[0]) if notes else None

    def previous(self):
        notes=[n['fields']['container_observation'] for n in self.journal.notes('usage') if 'container_observation' in n['fields']]
        return notes[-1] if notes else None

    @serialized
    def start(self, intent, permit):
        old=self.intent()
        if old is not None:
            need(old==intent, 'launch_intent_conflict')
            return self.reconcile()  # no second launch, even when first response was lost
        permit.validate(intent,self.now())
        self.journal.note('usage',self.now().isoformat(),amount=None,unit='minutes',phase='container_intent',container_intent=asdict(intent))
        return self.accept(self.operator.launch(intent,permit))

    @serialized
    def reconcile(self, permit=None):
        intent=self.intent();need(intent is not None,'launch_intent_missing')
        if permit is not None:permit.validate(intent,self.now())
        return self.accept(self.operator.reconcile(intent,permit))

    @serialized
    def terminate(self, reason):
        need(reason in ('stop','deadline','lease','authority','output','shutdown','restart','protocol'), 'termination_reason_invalid')
        intent=self.intent();need(intent is not None,'launch_intent_missing')
        self.journal.note('usage',self.now().isoformat(),amount=None,unit='minutes',phase='container_stop_requested',container_stop_reason=reason,launch_id=intent.launch_id)
        return self.accept(self.operator.terminate(intent,reason))

    @serialized
    def accept(self, obs):
        intent=self.intent()
        need(type(obs) is Observation and intent is not None,'observation_type_invalid')
        need(obs.launch_id==intent.launch_id and obs.intent_digest==intent.digest and obs.operator_id==self.operator_id,'observation_identity_mismatch')
        need(identifier(obs.operator_boot_id) and type(obs.sequence) is int and obs.sequence>=0,'observation_sequence_invalid')
        need(obs.state in ('running','terminated','unknown') and type(obs.containers) is tuple,'observation_state_invalid')
        need(type(obs.stdout) is bytes and type(obs.stderr) is bytes and len(obs.stdout)+len(obs.stderr)<=intent.output_limit_bytes,'operator_output_bound')
        need(type(obs.logs_complete) is bool and type(obs.truncated) is bool,'observation_logs_invalid')
        need(len(obs.containers) in (0,2),'container_count_invalid')
        if obs.state!='unknown':
            # A launch that failed before both containers existed can end without them: then nothing ran.
            need(len(obs.containers)==2 or obs.state=='terminated' and obs.started_ns is None and not obs.stdout
                 and not obs.stderr and not obs.logs_complete,'container_identity_missing')
        roles=set();ids=set()
        for c in obs.containers:
            need(type(c) is ContainerState and c.role in ('cli','tools') and c.role not in roles,'container_role_invalid')
            need(type(c.container_id) is str and re.fullmatch(r'[0-9a-f]{64}',c.container_id) and c.container_id not in ids,'container_id_invalid')
            need(type(c.stopped) is bool and (c.exit_code is None or type(c.exit_code) is int),'container_exit_invalid')
            need(not c.stopped or c.exit_code is not None,'container_exit_missing')
            roles.add(c.role);ids.add(c.container_id)
        if obs.state=='terminated':need(all(c.stopped for c in obs.containers),'termination_unconfirmed')
        for t in (obs.started_ns,obs.ended_ns):need(t is None or type(t) is int and 0<=t<2**63,'operator_time_invalid')
        need(obs.ended_ns is None or obs.started_ns is not None and obs.ended_ns>=obs.started_ns,'operator_time_reversed')
        need(obs.state=='terminated' or obs.ended_ns is None,'operator_end_before_termination')
        doc=metadata(obs);previous=self.previous()
        if previous:
            need(obs.sequence>=previous['sequence'],'observation_regressed')
            if obs.sequence==previous['sequence']:need(doc==previous,'observation_sequence_conflict')
            if previous['containers']:
                need([(c['role'],c['container_id']) for c in previous['containers']]==[(c.role,c.container_id) for c in obs.containers],'container_identity_changed')
            need(previous['state']!='terminated' or {k:v for k,v in previous.items() if k!='sequence'}=={k:v for k,v in doc.items() if k!='sequence'},'termination_regressed')
            need(previous['started_ns'] is None or previous['operator_boot_id']!=obs.operator_boot_id or previous['started_ns']==obs.started_ns,'operator_start_changed')
        if previous!=doc:
            self.journal.note('usage',self.now().isoformat(),amount=None,unit='minutes',phase='container_observed',container_observation=doc)
        return obs

    @serialized
    def outcome(self, obs, *, authority_valid):
        """Caller obtains fresh authority; no tool-provided children_stopped/usage."""
        from .subscription import terminal
        need(metadata(obs)==self.previous(),'observation_not_recorded')
        stopped=obs.state=='terminated' and all(c.stopped for c in obs.containers)
        starts=[n['fields']['container_observation'] for n in self.journal.notes('usage') if 'container_observation' in n['fields']]
        boot_ok=all(n['operator_boot_id']==obs.operator_boot_id for n in starts)
        elapsed=None if not stopped or not boot_ok or obs.started_ns is None or obs.ended_ns is None else (obs.ended_ns-obs.started_ns+999999)//1000000
        # Minutes rounded up to the dispatcher's four decimals (store._amount); 0.0001 minute is 6 ms.
        amount=0.0 if stopped and never_started(obs.containers) else None if elapsed is None else ((elapsed+5)//6)/10000
        status,answer='interrupted',None
        stop_requested=any('container_stop_reason' in n['fields'] for n in self.journal.notes('usage'))
        if stopped and not stop_requested and authority_valid is True and elapsed is not None and elapsed<=self.intent().cap_ms and obs.logs_complete and not obs.truncated:
            try:
                cli=next(c for c in obs.containers if c.role=='cli')
                parsed=terminal(obs.stdout,cli.exit_code)
                status='completed' if parsed['status']=='completed' and all(c.exit_code==0 for c in obs.containers) else 'failed'
                answer=parsed['answer'] if status=='completed' else None
            except (ValueError,UnicodeError):status='failed'
        self.journal.note('usage',self.now().isoformat(),amount=amount,unit='minutes',phase='container_terminated' if stopped else 'container_unknown',children_stopped=stopped,launch_id=obs.launch_id)
        return {'status':status,'answer':answer,'usage':{'amount':amount,'unit':'minutes','children_stopped':stopped}}


@dataclass(frozen=True)
class Backend:
    """Trusted startup configuration; never constructed from a job envelope."""
    operator: Operator
    operator_id: str
    profile_digest: str
    profile_id: str = PROFILE

    def session(self, journal, now):
        need(self.profile_id in (PROFILE,REVIEW_PROFILE), 'profile_refused')
        need(type(self.profile_digest) is str and re.fullmatch(r'sha256:[0-9a-f]{64}', self.profile_digest), 'profile_digest_invalid')
        return Session(self.operator, self.operator_id, journal, now=now)
