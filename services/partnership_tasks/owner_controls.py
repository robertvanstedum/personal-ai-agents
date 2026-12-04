"""Explicitly wired owner ingress. Records desired state, never containment.

Canonical Journal -> installation -> control rows; no task state mutation.
Seat coverage and installation-owner bindings are operator configuration, not
request claims. No adapter is created by HTTP startup.
"""
from hashlib import sha256
import json
import re

from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.installation import EpochPin, InstallationAuthority
from core.minimoi_actions.scoped_control import Command, Target, ScopedControls, transaction
from services.partnership_tasks.service import TaskService


def need(ok, code='owner_control_invalid'):
    if not ok:
        raise ActionContractError(code)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class OwnerControls:
    def __init__(self, service, connect, *, pin, principal, seat_scopes=None,
                 installation_owner_bindings=()):
        need(type(service) is TaskService and type(pin) is EpochPin and callable(connect))
        need(service.environment == pin.environment and isinstance(principal, str) and bool(principal))
        self.service, self.connect, self.pin, self.principal = service, connect, pin, principal
        self.seat_scopes = {seat: frozenset(scopes) for seat, scopes in (seat_scopes or {}).items()}
        need(all(isinstance(seat, str) and scopes and all(isinstance(s, str) and s for s in scopes)
                 for seat, scopes in self.seat_scopes.items()))
        self.installation_owners = frozenset(installation_owner_bindings)

    def _binding(self, token):
        binding = self.service.bindings.resolve(token, self.service._clock())
        need(binding is not None and binding.is_owner and binding.principal == self.principal
             and binding.environment == self.pin.environment, 'owner_control_forbidden')
        # Ambiguous retained identity is not sufficient owner attribution.
        need(sum(b.binding_id == binding.binding_id for b in self.service.bindings._by_hash.values()) == 1,
             'owner_control_forbidden')
        return binding

    def _target(self, body):
        need(type(body) is dict and type(body.get('target')) is dict
             and set(body['target']) == {'kind', 'id'} and type(body.get('data_scope')) is str)
        return Target(**body['target'])

    def _version(self, binding, target, scope):
        journal = self.service.journal
        def row(tid):
            need(type(tid) is str and re.fullmatch(r'[A-Za-z0-9_-]+', tid), 'owner_control_forbidden')
            value = journal.read('tasks/' + tid + '.json')
            need(value is not None and value['task_id'] == tid and value['environment'] == self.pin.environment,
                 'owner_control_forbidden')
            return value
        def visible(value, scopes):
            need(value['environment'] == self.pin.environment
                 and value['data_scope'] in scopes and value['data_scope'] in binding.scopes
                 and value['data_scope'] in binding.read_scopes, 'owner_control_forbidden')
        def chain(value, scopes):
            seen = set(); result = []
            while value:
                need(value['task_id'] not in seen and len(seen) < 65, 'owner_control_forbidden')
                visible(value, scopes); seen.add(value['task_id']); result.append(value)
                value = row(value['parent_ref']) if value.get('parent_ref') else None
            return result
        if target.kind == 'installation':
            need(target.id == self.pin.installation and scope == 'installation'
                 and binding.binding_id in self.installation_owners, 'owner_control_forbidden')
            values = [self.pin.installation, self.pin.epoch, sorted(self.installation_owners)]
        elif target.kind in ('task', 'subtree'):
            values = chain(row(target.id), {scope})
            if target.kind == 'subtree':
                all_rows = [journal.read('tasks/' + p.name) for p in sorted((journal.root / 'tasks').glob('*.json'))]
                descendants = {target.id}
                while True:
                    found = {r['task_id'] for r in all_rows if r.get('parent_ref') in descendants}
                    if found <= descendants: break
                    descendants |= found
                for value in all_rows:
                    if value['task_id'] in descendants and value['task_id'] != target.id:
                        values.extend(chain(value, {scope}))
        else:
            coverage = self.seat_scopes.get(target.id)
            need(coverage is not None and scope in coverage and coverage <= binding.scopes
                 and coverage <= binding.read_scopes, 'owner_control_forbidden')
            values = []
            for p in sorted((journal.root / 'tasks').glob('*.json')):
                value = journal.read('tasks/' + p.name)
                if any(a['seat'] == target.id and a.get('to_revision') is None for a in value['assignments']):
                    values.extend(chain(value, coverage))
            need(bool(values), 'owner_control_forbidden')
            values.append(sorted(coverage))
        return digest([target.kind, target.id, scope, values, self.pin.epoch])

    def _run(self, token, body, raw, preview):
        target = self._target(body)
        required = {'target', 'data_scope'}
        if not preview: required |= {'request_id', 'action', 'expected_version', 'target_version'}
        need(set(body) == required)
        # Exact body is retained cryptographically by the existing command ledger.
        if not preview:
            need(type(raw) is bytes and json.loads(raw) == body)
        def locked():
            binding = self._binding(token)
            conn = self.connect()
            try:
                need(not conn.autocommit and conn.get_transaction_status() == 0, 'owner_control_transaction_required')
                with conn:
                    transaction(conn)
                    InstallationAuthority().check(conn, self.pin)  # quarantine is not activation
                    need(self._binding(token) == binding, 'owner_control_forbidden')
                    if preview:
                        version = self._version(binding, target, body['data_scope'])
                        principal = '*' if target.kind == 'installation' else self.principal
                        with conn.cursor() as cur:
                            cur.execute('''SELECT version,desired FROM guild.mc_scoped_controls
                              WHERE installation=%s AND environment=%s AND principal_id=%s AND scope_kind=%s AND scope_id=%s''',
                              (self.pin.installation, self.pin.environment, principal, target.kind, target.id))
                            current = cur.fetchone()
                        answer = dict(target=body['target'], data_scope=body['data_scope'], target_version=version,
                                      expected_version=current[0] if current else 0, desired=current[1] if current else 'enabled')
                    else:
                        actor = 'owner-session:' + digest([binding.binding_id, binding.principal, binding.seat]) + ':' + sha256(raw).hexdigest()
                        command = Command(body['request_id'], target, body['action'], body['expected_version'], actor, body['target_version'])
                        with conn.cursor() as cur:
                            cur.execute('''SELECT 1 FROM guild.mc_scoped_control_requests WHERE installation=%s
                              AND environment=%s AND principal_id=%s AND request_id=%s''',
                              (self.pin.installation, self.pin.environment, self.principal, command.request_id))
                            replay = cur.fetchone() is not None
                        if not replay:
                            version = self._version(binding, target, body['data_scope'])
                            need(version == command.target_version, 'owner_control_target_changed')
                        receipt = ScopedControls().command(conn, self.pin, self.principal, command)
                        answer = dict(answer='recorded', receipt=receipt)
                    need(self._binding(token) == binding, 'owner_control_forbidden')
                return answer  # commit succeeded before recorded escapes
            finally:
                conn.close()
        return self.service.journal.view(locked)

    def preview(self, token, body):
        return self._run(token, body, None, True)

    def command(self, token, body, raw):
        return self._run(token, body, raw, False)
