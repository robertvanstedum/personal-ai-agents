"""Isolated development adapter. Input identity comes only from the trusted host.
Never expose the store, grant callback, batch controls or a path to a writer.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID
import re
from domains.cos.history import backend_session
from turn_outputs import Destination


@dataclass(frozen=True)
class HostBatch:
    write: object
    publish: object
    discard: object


def begin(outputs, store, sealed, *, permitted, history):
    # An explicit allowlist avoids passing extra arguments to resolve().
    fields = ('run_id','tool_call_id','instance_id','agent_id','session_user')
    identity = {k: sealed[k] for k in fields}
    binding = store.resolve(**identity, wait_s=0)
    source = binding.source_ref or {}
    chat, turn = source.get('conversation_id'), source.get('turn_id')
    if (binding.environment != 'dev' or binding.origin != 'owner' or binding.scope != 'owner'
            or binding.agent_entry != 'cos-agent-a' or binding.read_only
            or not binding.owner_request_id or type(chat) is not str or not chat.strip()
            or type(turn) is not str or not turn.strip() or binding.audience != backend_session(chat)):
        raise PermissionError
    if turn != binding.turn_id:
        if not turn.startswith('t-'):
            raise PermissionError
        try:
            normalized = str(UUID(turn[2:]))
        except ValueError:
            raise PermissionError from None
        if normalized != binding.turn_id:
            raise PermissionError

    dest = Destination(binding.principal,chat,binding.turn_id)
    auth = {k: identity[k] for k in ('tool_call_id','instance_id','session_user')}

    @contextmanager
    def live():
        # Same serialization point as the scheduler's revoke and epoch changes.
        # History.stop takes the history lock before the binding fence.
        with history_guard(history, dest, turn, writing=True):
            with store.hold_live(binding, **auth):
                if permitted(dest) is not True:
                    raise PermissionError
                yield

    with live():
        writer = outputs.begin(dest)

    def write(name, data):
        with live():
            writer(name, data)

    def publish():
        with live():
            return outputs.finish(dest,publish=True)

    def discard():
        # Cleanup must remain possible when a binding expires or is stopped.
        return outputs.finish(dest,publish=False)

    return HostBatch(write,publish,discard)


@contextmanager
def history_guard(history, dest, tid, *, writing):
    if history is None:
        raise PermissionError
    if history.environment != "dev" or not re.fullmatch(r"t-[0-9a-f]{12,32}",tid):
        raise PermissionError
    with history._locked():
        room = history.conversation(dest.chat)
        if not room or room.get("private") or room.get("read_only") or room.get("environment") != "dev":
            raise PermissionError
        turn = history._turn_locked(dest.chat,tid)
        if (turn["conversation_id"] != dest.chat or turn["turn_id"] != tid
                or turn.get("channel") not in ("web","voice")
                or turn["status"] != ("pending" if writing else "answered")):
            raise PermissionError
        yield


def download(outputs, store, reference, *, owner, chat, permitted, history):
    """Owner and chat are authenticated by the host. Return immutable bytes
    before network delivery, without holding a transaction over network I/O.
    """
    if store.environment != 'dev':
        raise PermissionError
    def check(dest):
        if (dest.owner,dest.chat) != (owner,chat):
            return False
        tid = dest.turn
        if not tid.startswith("t-"):
            try:
                tid = 't-' + UUID(tid).hex
            except ValueError:
                return False
        with history_guard(history, dest, tid, writing=False), store._tx() as db:
            row = db.execute("""SELECT principal,environment,revoked_reason FROM bindings
                                WHERE turn_id=?""",(dest.turn,)).fetchone()
            if not row or row['principal'] != owner or row['environment'] != 'dev':
                return False
            if row['revoked_reason'] not in (None,'turn_ended'):
                return False
            if db.execute('SELECT 1 FROM stops WHERE turn_id=?',(dest.turn,)).fetchone():
                return False
            return permitted(dest) is True
    return outputs.download(reference,permitted=check,deliver=lambda name,data:(name,data))
