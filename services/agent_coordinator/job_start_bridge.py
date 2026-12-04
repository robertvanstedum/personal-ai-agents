"""Fenced scheduling-reference outbox -> existing approval/receipt authority.

Single-host POSIX JobStore topology only. No task/outcome or approval replicas.
The runtime owns a whole-process watchdog; all database/file waits are bounded.
"""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
import json

from .store import LeaseLost

DUTY = 'approved-job-starts'


def scope_lock(cur, principal, environment):
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (json.dumps(['job-start-scope',environment,principal]),))


@dataclass(frozen=True)
class SchedulingFence:
    store: object
    token: object
    principal: str
    proposal_id: str
    operation_id: str
    _exec_required: bool | None = field(default=None, init=False, compare=False)

    def check(self, conn):
        with conn.cursor() as cur:
            self.store._guard(cur, self.token)
            cur.execute('''SELECT s.operation_id::text FROM agent_coordinator.job_start_schedule s
                JOIN guild.mc_tool_proposals p ON p.proposal_id=s.proposal_id
                 AND p.operation_id=s.operation_id AND p.principal_id=s.principal AND p.environment=s.environment
                JOIN agent_coordinator.job_start_scopes b ON b.environment=s.environment AND b.principal=s.principal
                 AND b.installation=s.installation AND b.duty=s.duty
                WHERE s.installation=%s AND s.environment=%s AND s.principal=%s
                 AND s.proposal_id=%s AND s.duty=%s AND s.generation=%s
                 AND b.mutation_gate=%s FOR UPDATE OF s''',
                        (*self.store.scope, self.principal, self.proposal_id, self.token.duty,
                         self.token.generation, self.store.gate_identity(self.token.duty)))
            if cur.fetchone() != (self.operation_id,):
                raise LeaseLost('scheduling reference changed')
            if self.store.epoch_pin is not None:
                from core.minimoi_actions.installation import AUTHORITY
                cur.execute('''SELECT state,grant_id FROM guild.mc_action_receipts
                    WHERE principal_id=%s AND environment=%s AND operation_id=%s''',
                            (self.principal,self.token.environment,self.operation_id))
                receipt = cur.fetchone()
                if receipt is None:
                    raise LeaseLost('missing authoritative receipt')
                if self._exec_required is None:
                    object.__setattr__(self, '_exec_required', receipt[0] == 'prepared')
                # Sticky across dispatch commit: never downgrade this invocation
                # to readback merely because its own first transaction dispatched.
                if self._exec_required:
                    AUTHORITY.check_grant(conn,self.store.epoch_pin,receipt[1],self.principal)

    @contextmanager
    def transaction(self, handler):
        if (handler.principal != self.principal or handler.environment != self.token.environment
                or self.store.mutation_gate_dir is None):
            raise LeaseLost('job-start scope mismatch')
        with handler._outer_guard(), self.store.local_gate(self.token.duty), handler._tx() as conn:
            with conn.cursor() as cur:
                for key in ('statement_timeout', 'lock_timeout', 'idle_in_transaction_session_timeout'):
                    cur.execute('SELECT set_config(%s,%s,true)', (key, str(self.store.sql_timeout_ms)))
            self.check(conn)
            yield conn
            self.check(conn)  # rollback DB writes on expiry; a completed file write remains readback-only


@dataclass(frozen=True)
class JobStartBridge:
    resolver: object
    retry_seconds: float = 5.0

    def __post_init__(self):
        if not .1 <= self.retry_seconds <= 300:
            raise ValueError('retry_seconds must be .1..300')

    def schedule(self, store, token, limit):
        cfg = self.resolver.config
        if (not cfg.enabled or store.scope != (cfg.installation, cfg.environment)
                or token.duty != DUTY or store.mutation_gate_dir != cfg.gate_dir):
            raise LeaseLost('unconfigured scheduling scope')
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError('job-start batch limit must be 1..50')
        selected = []
        def references(cur, held, count):
            scope_lock(cur, cfg.principal, cfg.environment)
            cur.execute('''INSERT INTO agent_coordinator.job_start_scopes
                (environment,principal,installation,duty,mutation_gate) VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING''',
                        (cfg.environment, cfg.principal, cfg.installation, DUTY, store.gate_identity(DUTY)))
            cur.execute('''SELECT installation,duty,mutation_gate FROM agent_coordinator.job_start_scopes
                WHERE environment=%s AND principal=%s''', (cfg.environment, cfg.principal))
            if cur.fetchone() != (cfg.installation, DUTY, store.gate_identity(DUTY)):
                raise LeaseLost('partition already registered to another installation')
            cur.execute('''SELECT p.proposal_id::text,p.operation_id::text
                FROM guild.mc_tool_proposals p JOIN guild.mc_action_receipts r
                 ON r.principal_id=p.principal_id AND r.environment=p.environment AND r.operation_id=p.operation_id
                LEFT JOIN agent_coordinator.job_start_schedule s ON s.installation=%s
                 AND s.environment=p.environment AND s.principal=p.principal_id AND s.proposal_id=p.proposal_id
                WHERE p.principal_id=%s AND p.environment=%s AND p.state='confirmed'
                 AND p.kind IN ('delegate_research','delegate_build') AND r.state IN ('prepared','dispatched','unknown')
                 AND (s.proposal_id IS NULL OR s.next_attempt_at <= clock_timestamp())
                ORDER BY s.next_attempt_at NULLS FIRST,p.approved_at,p.proposal_id LIMIT %s''',
                        (cfg.installation, cfg.principal, cfg.environment, count))
            for proposal, operation in cur.fetchall():
                cur.execute('''INSERT INTO agent_coordinator.job_start_schedule
                    (installation,environment,principal,proposal_id,operation_id,duty,generation,next_attempt_at,attempts)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+%s*interval '1 second',1)
                    ON CONFLICT (installation,environment,principal,proposal_id) DO UPDATE
                    SET generation=EXCLUDED.generation,attempts=job_start_schedule.attempts+1,
                        next_attempt_at=EXCLUDED.next_attempt_at
                    WHERE job_start_schedule.operation_id=EXCLUDED.operation_id AND job_start_schedule.duty=EXCLUDED.duty
                    RETURNING proposal_id''',
                            (cfg.installation,cfg.environment,cfg.principal,proposal,operation,DUTY,
                             held.generation,self.retry_seconds))
                if cur.fetchone():
                    selected.append((proposal, operation))
            return len(selected)
        guard = getattr(self.resolver, 'transaction_guard', nullcontext)
        with guard():
            store.recover_once(token, references, max_items=limit)
        return selected

    def __call__(self, store, token, limit):
        refs = self.schedule(store, token, limit)
        for proposal, operation in refs:
            fence = SchedulingFence(store, token, self.resolver.config.principal, proposal, operation)
            from core.minimoi_actions.context import ActionContractError
            try:
                from core.mc_tools.qualified_admission import AdmissionRefused
                if hasattr(self.resolver,'handler_for'):
                    handler=self.resolver.handler_for(store.connect,proposal,operation)
                else:
                    handler=self.resolver.handler(store.connect)
                handler.recover_job_start_once(proposal, fence=fence)
            except ActionContractError as exc:
                if not isinstance(exc,AdmissionRefused) and str(exc) not in ('grant_epoch_stale_or_unbound', 'installation_quarantined'):
                    raise
                # No authority/outcome change. Keep later readback work eligible.
                continue
        return len(refs)


def rotate_job_start_epoch(store, successor):
    """Trusted control, after draining all other installation writers.

    Gates this installation's single-host job files; NOT publisher/other duties.
    Never waits indefinitely or steals a suspended writer's gate.
    """
    from core.minimoi_actions.installation import AUTHORITY
    if store.epoch_pin is None or store.mutation_gate_dir is None:
        raise LeaseLost('epoch rotation requires pinned authority and host gate')
    with store.local_gate(DUTY), store.transaction() as cur:
        AUTHORITY.check(cur.connection,store.epoch_pin)
        cur.execute("SELECT mutation_gate FROM agent_coordinator.duty_leases WHERE installation=%s AND environment=%s AND duty=%s FOR UPDATE",
                    (*store.scope,DUTY))
        lease = cur.fetchone()
        cur.execute("SELECT mutation_gate FROM agent_coordinator.job_start_scopes WHERE installation=%s AND environment=%s AND duty=%s FOR UPDATE",
                    (*store.scope,DUTY))
        gates = cur.fetchall()
        if lease is None or any(row != (store.gate_identity(DUTY),) for row in [lease,*gates]):
            raise LeaseLost('rotation mutation gate mismatch or unregistered duty')
        AUTHORITY.rotate(cur.connection,store.epoch_pin,successor)
