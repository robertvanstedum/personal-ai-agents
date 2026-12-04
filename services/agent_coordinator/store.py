"""PostgreSQL-clock authority for trusted, transaction-only duty callbacks.

The connection factory must return a fresh psycopg2 connection (autocommit off)
with a bounded connect timeout. Tokens are fencing identities, not credentials.
"""
from contextlib import contextmanager, nullcontext
import hashlib
from dataclasses import dataclass
from uuid import UUID


class LeaseLost(RuntimeError):
    pass


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError("scope/identity must be a nonempty string of at most 200 characters")
    return value


@dataclass(frozen=True)
class DutyToken:
    installation: str
    environment: str
    duty: str
    instance: str
    session: str
    generation: int
    restore_epoch: str | None = None


class LeaseStore:
    def __init__(self, connect, *, installation, environment, instance, session,
                 lease_ms=10000, sql_timeout_ms=1000, mutation_gate_dir=None, restore_epoch=None):
        self.connect = connect
        self.mutation_gate_dir = mutation_gate_dir
        self.scope = (_name(installation), _name(environment))
        from core.minimoi_actions.installation import EpochPin
        self.epoch_pin = EpochPin(*self.scope, restore_epoch) if restore_epoch is not None else None
        self.instance = _name(instance)
        self.session = str(UUID(str(session)))
        if type(lease_ms) is not int or not 100 <= lease_ms <= 300000:
            raise ValueError("lease_ms must be 100..300000")
        if type(sql_timeout_ms) is not int or not 10 <= sql_timeout_ms <= lease_ms:
            raise ValueError("sql_timeout_ms must be 10..lease_ms")
        self.lease_ms, self.sql_timeout_ms = lease_ms, sql_timeout_ms

    @contextmanager
    def transaction(self):
        conn = self.connect()
        try:
            if conn.autocommit:
                raise ValueError("autocommit connections are not supported")
            with conn:
                with conn.cursor() as cur:
                    for key in ("lock_timeout", "statement_timeout", "idle_in_transaction_session_timeout"):
                        cur.execute("SELECT set_config(%s, %s, true)", (key, str(self.sql_timeout_ms)))
                    yield cur
        finally:
            conn.close()

    def _key(self, duty):
        return (*self.scope, _name(duty))

    def _epoch_guard(self, cur):
        from core.minimoi_actions.installation import AUTHORITY
        if self.epoch_pin is not None:
            AUTHORITY.check(cur.connection, self.epoch_pin)
            return
        cur.execute("SELECT to_regclass('guild.mc_installations')")
        if cur.fetchone()[0] is not None:
            cur.execute("SELECT 1 FROM guild.mc_installations WHERE installation=%s AND environment=%s", self.scope)
            if cur.fetchone():
                raise LeaseLost("registered installation requires pinned restore epoch")

    def _check_token_scope(self, token):
        if token.restore_epoch != (self.epoch_pin.epoch if self.epoch_pin else None):
            raise LeaseLost("foreign restore epoch")
        if (token.installation, token.environment, token.instance, token.session) != (
                *self.scope, self.instance, self.session):
            raise LeaseLost("foreign token")

    @staticmethod
    def _lock(cur, key):
        cur.execute("""SELECT instance, session::text, generation, mutation_gate FROM agent_coordinator.duty_leases
            WHERE installation=%s AND environment=%s AND duty=%s FOR UPDATE""", key)
        return cur.fetchone()

    @staticmethod
    def _alive(cur, key):
        # Separate statement AFTER acquiring the row lock: no stale pre-lock clock.
        cur.execute("""SELECT expires_at > clock_timestamp() FROM agent_coordinator.duty_leases
            WHERE installation=%s AND environment=%s AND duty=%s""", key)
        row = cur.fetchone()
        return bool(row and row[0])

    def local_gate(self, duty):
        if self.mutation_gate_dir is None:
            return nullcontext()
        from .local_gate import file_lock, gate_path
        return file_lock(gate_path(self.mutation_gate_dir, self._key(duty)), self.sql_timeout_ms / 1000)

    def gate_identity(self, duty):
        if self.mutation_gate_dir is None:
            return None
        from .local_gate import gate_path
        return hashlib.sha256(gate_path(self.mutation_gate_dir, self._key(duty)).encode()).hexdigest()

    def acquire(self, duty):
        # Acquire in the same order as file-backed mutations: local gate, then DB.
        with self.local_gate(duty):
            return self._acquire(duty)

    def _acquire(self, duty):
        key = self._key(duty)
        with self.transaction() as cur:
            self._epoch_guard(cur)
            cur.execute("""INSERT INTO agent_coordinator.duty_leases
                (installation,environment,duty,instance,session,generation,expires_at,mutation_gate)
                VALUES (%s,%s,%s,%s,%s,1,clock_timestamp() + %s * interval '1 millisecond',%s)
                ON CONFLICT DO NOTHING RETURNING generation""",
                        (*key, self.instance, self.session, self.lease_ms, self.gate_identity(duty)))
            inserted = cur.fetchone()
            if inserted:
                generation = inserted[0]
            else:
                row = self._lock(cur, key)
                if row[3] != self.gate_identity(duty):
                    raise LeaseLost("mutation gate configuration mismatch")
                if self._alive(cur, key):
                    return None  # Even same session must renew its exact generation.
                generation = row[2] + 1
                cur.execute("""UPDATE agent_coordinator.duty_leases
                    SET instance=%s,session=%s,generation=%s,
                        expires_at=clock_timestamp() + %s * interval '1 millisecond'
                    WHERE installation=%s AND environment=%s AND duty=%s""",
                            (self.instance, self.session, generation, self.lease_ms, *key))
            return DutyToken(*key, self.instance, self.session, generation, self.epoch_pin.epoch if self.epoch_pin else None)

    def _guard(self, cur, token):
        self._check_token_scope(token)
        self._epoch_guard(cur)
        key = self._key(token.duty)
        row = self._lock(cur, key)
        if row != (token.instance, token.session, token.generation, self.gate_identity(token.duty)) or not self._alive(cur, key):
            raise LeaseLost("expired or superseded duty")
        return key

    def renew(self, token):
        with self.transaction() as cur:
            key = self._guard(cur, token)
            cur.execute("""UPDATE agent_coordinator.duty_leases
                SET expires_at=clock_timestamp() + %s * interval '1 millisecond'
                WHERE installation=%s AND environment=%s AND duty=%s""", (self.lease_ms, *key))

    def release(self, token):
        with self.transaction() as cur:
            key = self._guard(cur, token)
            cur.execute("""UPDATE agent_coordinator.duty_leases SET expires_at=clock_timestamp()
                WHERE installation=%s AND environment=%s AND duty=%s""", key)

    def recover_once(self, token, handler, *, max_items):
        """One bounded batch; callback receives (cursor, token, max_items).

        Callback MUST only mutate through this cursor, never commit/rollback,
        dispatch effects, open another write connection or spawn work. Persist
        effect intents here; a separately fenced effect authority dispatches.
        This is a trusted code contract, not a sandbox for untrusted handlers.
        The row lock serializes takeover with the entire callback transaction.
        """
        if type(max_items) is not int or not 1 <= max_items <= 1000:
            raise ValueError("max_items must be 1..1000")
        with self.transaction() as cur:
            self._guard(cur, token)
            count = handler(cur, token, max_items)
            if type(count) is not int or not 0 <= count <= max_items:
                raise ValueError("handler returned invalid processed count")
            self._guard(cur, token)  # Expiry during the batch rolls ALL writes back.
            return count
