"""Borrowed-transaction admission controls, not authentication or process Stop.

Trusted owner adapter must authenticate and authorize the exact scope, bind the
displayed task/control revision, and hold canonical ancestry/assignment exclusion
before entering this transaction. Installation scope requires installation-owner
authority and affects every principal. Never expose command directly to agents.

Lock order: canonical journal -> installation -> these control rows -> remaining
execution locks. ALL affected admission/dispatch paths must call check under the
same borrowed transaction, using trusted current task ancestry and seat mapping.
No integration is implied merely by installing this module. Outcome/readback
paths do not call check: Stop must not prevent learning an old effect's outcome.

No method commits. Returned command receipt becomes durable only after caller
commit; it proves no notification, process termination or effect reconciliation.
Persistent controls survive restore and require explicit version-bound resume.
Only controls present in the restored backup survive; quarantine and independent
containment remain mandatory for lost or ambiguous commands after backup time.
"""
from dataclasses import asdict, dataclass
import hashlib
import json
from uuid import UUID

from .context import ActionContractError
from .installation import InstallationAuthority


def need(ok):
    if not ok:
        raise ActionContractError('scoped_control_invalid')


def identifier(value):
    return type(value) is str and 0 < len(value) <= 200 and value.strip() == value and value != '*' and not any(ord(c) < 32 for c in value)


def transaction(conn):
    if conn.autocommit:
        raise ValueError('scoped controls require a borrowed transaction')
    with conn.cursor() as cur:
        cur.execute('SHOW transaction_isolation')
        if cur.fetchone() != ('read committed',):
            raise ActionContractError('scoped_control_isolation_required')


@dataclass(frozen=True)
class Target:
    kind: str
    id: str

    def __post_init__(self):
        need(self.kind in ('task', 'subtree', 'seat', 'installation') and identifier(self.id))


@dataclass(frozen=True)
class Command:
    request_id: str
    target: Target
    action: str
    expected_version: int
    actor_ref: str
    target_version: str

    def __post_init__(self):
        try:
            need(type(self.request_id) is str and str(UUID(self.request_id)) == self.request_id)
        except (ValueError, AttributeError, TypeError):
            raise ActionContractError('scoped_control_invalid') from None
        need(type(self.target) is Target and self.action in ('stop', 'resume'))
        need(type(self.expected_version) is int and 0 <= self.expected_version < 2**63 - 1)
        need(identifier(self.actor_ref) and identifier(self.target_version))


@dataclass(frozen=True)
class ExecutionScope:
    principal: str
    task_id: str
    seat: str
    ancestors: tuple = ()

    def __post_init__(self):
        need(all(identifier(v) for v in (self.principal, self.task_id, self.seat)))
        need(type(self.ancestors) is tuple and len(self.ancestors) <= 64)
        need(all(identifier(v) for v in self.ancestors))
        need(len(set(self.ancestors)) == len(self.ancestors) and self.task_id not in self.ancestors)


class ScopedControls:
    def command(self, conn, pin, principal, command):
        transaction(conn)
        need(identifier(principal) and type(command) is Command)
        target = command.target
        need(target.kind != 'installation' or target.id == pin.installation)
        InstallationAuthority().check(conn, pin)
        encoded = json.dumps(dict(command=asdict(command), epoch=pin.epoch), sort_keys=True, separators=(',', ':'))
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        scope_principal = '*' if target.kind == 'installation' else principal
        key = (pin.installation, pin.environment, scope_principal, target.kind, target.id)
        with conn.cursor() as cur:
            cur.execute('''SELECT request_digest,receipt FROM guild.mc_scoped_control_requests
                WHERE installation=%s AND environment=%s AND principal_id=%s AND request_id=%s''',
                (pin.installation, pin.environment, principal, command.request_id))
            prior = cur.fetchone()
            if prior:
                if prior[0] != digest:
                    raise ActionContractError('scoped_control_request_reused')
                return prior[1]
            cur.execute('''SELECT version FROM guild.mc_scoped_controls
                WHERE installation=%s AND environment=%s AND principal_id=%s AND scope_kind=%s AND scope_id=%s
                FOR UPDATE''', key)
            row = cur.fetchone()
            if (row[0] if row else 0) != command.expected_version:
                raise ActionContractError('scoped_control_version_changed')
            version = command.expected_version + 1
            desired = 'stopped' if command.action == 'stop' else 'enabled'
            cur.execute('''INSERT INTO guild.mc_scoped_controls
                (installation,environment,principal_id,scope_kind,scope_id,version,desired,request_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(installation,environment,principal_id,scope_kind,scope_id)
                DO UPDATE SET version=excluded.version,desired=excluded.desired,
                  request_id=excluded.request_id,updated_at=clock_timestamp()
                RETURNING updated_at''', key + (version, desired, command.request_id))
            receipt = dict(request_id=command.request_id, scope=asdict(target), version=version,
                           desired=desired, recorded_at=cur.fetchone()[0].isoformat(), restore_epoch=pin.epoch)
            cur.execute('''INSERT INTO guild.mc_scoped_control_requests
                (installation,environment,principal_id,request_id,restore_epoch,request_digest,receipt)
                VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)''',
                (pin.installation, pin.environment, principal, command.request_id, pin.epoch, digest, json.dumps(receipt)))
            return receipt

    def check(self, conn, pin, scope):
        transaction(conn)
        need(type(scope) is ExecutionScope)
        InstallationAuthority().check(conn, pin, execute=True)
        with conn.cursor() as cur:
            # Installation row excludes concurrent insertion as well as updates:
            # absent target rows are not a phantom-admission loophole.
            cur.execute('''SELECT 1 FROM guild.mc_scoped_controls
                WHERE installation=%s AND environment=%s AND desired='stopped' AND (
                  (principal_id='*' AND scope_kind='installation' AND scope_id=%s) OR
                  (principal_id=%s AND (
                    (scope_kind='task' AND scope_id=%s) OR
                    (scope_kind='seat' AND scope_id=%s) OR
                    (scope_kind='subtree' AND scope_id=ANY(%s))))) LIMIT 1''',
                (pin.installation, pin.environment, pin.installation, scope.principal,
                 scope.task_id, scope.seat, [scope.task_id, *scope.ancestors]))
            if cur.fetchone():
                raise ActionContractError('scoped_control_stopped')
        return True
