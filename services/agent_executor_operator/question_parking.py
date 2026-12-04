"""Read-only original-allocation containment evidence for the question bridge.

This reader never stops, starts, creates, repairs or reattaches anything. Call it
outside Journal/PG transactions after the existing operator contained the pair.
A terminal tombstone alone is insufficient: inspect both original IDs again.
"""
from dataclasses import dataclass, asdict
from decimal import Decimal
import hashlib
import json


def digest(value):
    return 'sha256:' + hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


@dataclass(frozen=True)
class ParkingObservation:
    launch_id: str
    intent_digest: str
    operator_id: str
    boot_id: str
    principal: str
    environment: str
    request_id: str
    generation: int
    observation_digest: str
    sequence: int
    container_ids: tuple[str, str]
    minutes: str | None

    @property
    def reference(self):
        return digest(asdict(self))


class ParkingObserver:
    def __init__(self, operator):
        from .core import Operator
        if type(operator) is not Operator:
            raise ValueError('original_operator_required')
        self.operator = operator
        # Proof objects are local capabilities, never accepted via deserialization.
        self._observed = {}

    def read(self, intent):
        op = self.operator
        op._intent(intent)
        before = op._record(intent)
        terminal = before.get('terminal')
        if (terminal is None or terminal.get('state') != 'terminated'
                or before.get('ambiguous') or before['boot'] != op.clock.boot_id
                or not op._settled(before)):
            raise ValueError('question_containment_pending')
        ids = []
        for role in ('cli', 'tools'):
            info = op._inspect(intent, role)
            cid = before['roles'][role]['id']
            if (not info or info['id'] != cid or info.get('stopped') is not True
                    or info.get('descendants_empty') is not True or type(info.get('exit_code')) is not int):
                raise ValueError('question_containment_pending')
            ids.append(cid)
        terminal_ids={c.get('role'):c.get('container_id') for c in terminal.get('containers',())}
        if (terminal.get('launch_id')!=intent.launch_id or terminal.get('operator_id')!=op.operator_id
                or terminal_ids!=dict(zip(('cli','tools'),ids))
                or terminal.get('sequence')!=before['sequence']):
            raise ValueError('question_containment_changed')
        after = op._record(intent)
        if (after != before or after['boot'] != op.clock.boot_id
                or terminal.get('intent_digest') != intent.digest):
            raise ValueError('question_containment_changed')
        # A missing clock witness is unknown, never zero. No wall-clock subtraction.
        start, end = terminal.get('started_ns'), terminal.get('ended_ns')
        minutes = None
        if (terminal.get('operator_boot_id') == before['boot'] and type(start) is int
                and type(end) is int and start==before['started_ns'] and 0 <= start <= end <= op.clock.monotonic_ns()):
            minutes = str(Decimal(end - start) / Decimal(60_000_000_000))
        proof = ParkingObservation(intent.launch_id, intent.digest, op.operator_id, before['boot'],
            intent.principal, intent.environment, intent.request_id, intent.generation, digest(terminal), terminal['sequence'], tuple(ids), minutes)
        # Bound memory. Old proofs remain verifiable by rereading original evidence.
        if len(self._observed) >= 256:
            self._observed.clear()
        self._observed[id(proof)] = proof
        return proof

    def validate(self, proof):
        if type(proof) is not ParkingObservation or self._observed.get(id(proof)) is not proof:
            raise ValueError('question_observation_untrusted')
        if proof.boot_id != self.operator.clock.boot_id:
            raise ValueError('question_observation_boot_changed')
        row = self.operator.store.get(proof.launch_id)
        if (row is None or row.get('ambiguous') or row.get('digest') != proof.intent_digest
                or row.get('terminal') is None or digest(row['terminal']) != proof.observation_digest
                or not self.operator._settled(row)):
            raise ValueError('question_observation_changed')
        return proof
