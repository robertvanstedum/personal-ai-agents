"""Offline host adapter. Use only sealed host headers, a private dev call
journal shared by workers, and a trusted synchronous local delivery callback.
"""
from contextlib import contextmanager
from dataclasses import replace
import sqlite3
from uuid import UUID

from core.shared_files.broker import Context
from core.shared_files.turn_lookup import PrivateTurn, bind_lookup

try:
    from core.mc_tools import binding as mc
except ImportError:  # CoS scheduler image has no MC catalogue
    mc = None
try:
    from domains.cos.history import backend_session
except ImportError:  # portal image has no CoS history
    backend_session = None


class Calls:
    """Refuse every replay, even after a crash or a change of arguments."""
    def __init__(self, connection):
        self.db = connection
        self.db.execute('''CREATE TABLE IF NOT EXISTS lookup_calls(
            actor TEXT NOT NULL, turn TEXT NOT NULL, call TEXT NOT NULL,
            PRIMARY KEY(actor, turn, call))''')

    def claim(self, actor, turn, call):
        if self.db.in_transaction:
            raise RuntimeError('dedicated journal required')
        try:
            with self.db:
                self.db.execute('INSERT INTO lookup_calls VALUES (?,?,?)', (actor, turn, call))
        except sqlite3.IntegrityError:
            raise PermissionError from None


def _lookup(adapter, actor, binding, chat, resolve, private_owner, admit, hold,
            headers, limit, arguments, calls, deliver, snapshots, clock, max_age):
    if (binding.environment != 'dev' or binding.principal != adapter.broker.owner
            or type(chat) is not str or not chat.strip() or type(limit) is not int or limit < 1
            or private_owner(binding) is not True):
        raise PermissionError
    turn = PrivateTurn(Context(actor, binding.principal, private=True, chat=chat))

    def current():
        fresh = resolve()
        if fresh != binding or private_owner(fresh) is not True:
            raise PermissionError
        return turn

    lookup = bind_lookup(adapter, turn, current, snapshots=snapshots, clock=clock, max_age=max_age)
    calls.claim(actor, binding.turn_id, headers['tool_call_id'])
    admit()
    result = lookup(**arguments)
    if private_owner(binding) is not True:
        raise PermissionError
    with hold():
        if arguments.get('planning') is not None:
            confirmed = lookup(**arguments)
            if confirmed != result:
                raise LookupError
            result = confirmed
        return deliver(binding, result)


def cos_lookup(adapter, store, sealed, private_owner, limit, arguments, *,
               calls, deliver, snapshots=None, clock=None, max_age=None):
    if backend_session is None:
        raise PermissionError
    headers = dict(sealed)
    def resolve():
        return store.resolve(**headers, wait_s=0)

    bound = resolve()
    source = bound.source_ref or {}
    chat = source.get('conversation_id')
    source_turn = source.get('turn_id')
    if type(source_turn) is not str or not source_turn:
        raise PermissionError
    try:
        receipt = str(UUID(source_turn[2:]))
    except ValueError:
        receipt = source_turn
    if (bound.origin != 'owner' or bound.scope != 'owner' or receipt != bound.turn_id
            or not chat or bound.audience != backend_session(chat)):
        raise PermissionError

    identity = {key: headers[key] for key in ('tool_call_id','instance_id','session_user')}

    def admit():
        store.admit(bound, tool='minimoi_shared_lookup', limit=limit, **identity)

    return _lookup(adapter, 'CoS', bound, chat, resolve, private_owner, admit,
                   lambda: store.hold_live(bound, **identity), headers, limit, arguments, calls, deliver,
                   snapshots, clock, max_age)


def mc_lookup(adapter, transaction, sealed, private_owner, limit, arguments, *,
              calls, deliver, snapshots=None, clock=None, max_age=None):
    if mc is None:
        raise PermissionError
    headers = dict(sealed)
    if headers['agent_id'] not in ('mc-chat', 'mc-agent'):
        raise PermissionError

    with transaction() as conn:
        bound = mc.resolve(conn, **headers, wait_s=0)

    held = []

    def live(conn):
        fresh = mc.resolve(conn, **headers, wait_s=0)
        # resolve verifies current lease expiry. A renewal alone preserves authority.
        if replace(fresh, lease_until=bound.lease_until) != bound:
            raise PermissionError

    @contextmanager
    def hold():
        if held:
            # The final check reads again while the turn's row lock is held. That second read asks whether the turn
            # is still live. A new connection would wait on this call's own lock until it times out, so the question
            # is answered on the transaction that holds the lock: same binding, lease, Stop and policy checks.
            live(held[-1])
            yield held[-1]
            return
        with transaction() as conn:
            live(conn)
            held.append(conn)
            try:
                yield conn
            finally:
                held.pop()

    def resolve():
        with hold():
            return bound

    def admit():
        with hold() as conn:
            mc.admit(conn, bound, tool='minimoi_shared_lookup', limit=limit,
                     policy_version=bound.policy_version, tool_call_id=headers['tool_call_id'])

    return _lookup(adapter, 'MC', bound, bound.conversation_id, resolve, private_owner, admit,
                   hold, headers, limit, arguments, calls, deliver, snapshots, clock, max_age)
