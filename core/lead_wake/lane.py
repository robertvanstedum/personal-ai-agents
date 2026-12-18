"""CoS inference exclusion shared by normal Confer turns and service reviews.

Opt-in only until the return adapters are deployed. The lock protects inference
ordering, not action authority or canonical history writes. Review consumers use
nonblocking hold and must also give pending owner turns priority.
"""
from contextlib import ExitStack, contextmanager
from core.lead_wake.admission import configured_split, resources
from contextvars import ContextVar
from threading import get_ident
from functools import wraps
import fcntl
import hashlib
import os
from pathlib import Path


class Lane:
    def __init__(self, root, *, environment, lead, split=False):
        self.split = split is True
        if lead != 'cos' or not environment:
            raise ValueError('configured CoS lane required')
        self.root=Path(root)
        if not self.root.is_absolute():
            raise ValueError('absolute persistent lane directory required')
        self.root.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.path=self.root/(hashlib.sha256((environment+':'+lead).encode()).hexdigest()+'.lock')

    @contextmanager
    def hold(self, *, blocking, conversation_id=None, review=False):
        # Legacy callers hold the original lock exclusively. Split callers share
        # that gate, then take conversation before capacity so a blocked A cannot
        # occupy the interactive slot needed by B.
        with ExitStack() as stack:
            try:
                def take(path, mode):
                    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                    stack.callback(os.close, fd)
                    fcntl.flock(fd, mode | (0 if blocking else fcntl.LOCK_NB))

                if self.split and conversation_id is not None:
                    keys = resources(conversation_id, review=review)
                    take(self.path, fcntl.LOCK_SH)
                    for key in keys:
                        digest = hashlib.sha256((self.path.name + ":" + key).encode()).hexdigest()
                        take(self.root / (digest + ".lock"), fcntl.LOCK_EX)
                else:
                    take(self.path, fcntl.LOCK_EX)
            except BlockingIOError:
                stack.close()
                yield False
                return
            yield True


def configured_cos_lane(environ=None):
    env=os.environ if environ is None else environ
    split = configured_split(env, 'cos')
    if env.get('COS_LEAD_WAKE')!='1':
        return None
    root=env.get('COS_EXECUTION_LANE_DIR')
    environment=env.get('COS_STORE_ENVIRONMENT')
    if not root or not environment:
        raise RuntimeError('CoS continuation lane is not configured')
    return Lane(root, environment=environment, lead='cos', split=split)


_owner_slot = ContextVar("cos_owner_slot", default=None)


@contextmanager
def owner_execution(process_lock, kept, backend_id):
    """A waiting same-chat turn must not take the process lock away from other chats.

    Bind to the canonical history id. The default chat has a different backend id.
    Scope includes history persistence and the existing process-local ordering lock.
    """
    lane = configured_cos_lane()
    if lane is None or not lane.split:
        with process_lock:
            yield
        return
    cid = kept["conversation_id"] if kept else None
    with lane.hold(blocking=True, conversation_id=cid) as held:
        if not held:
            raise RuntimeError("owner execution unavailable")
        with process_lock:
            # A copied context cannot reuse this capability after release or
            # from another thread. Only the synchronous inference call inherits it.
            identity = (lane.path, backend_id, get_ident())
            live = True
            token = _owner_slot.set(lambda: identity if live else None)
            try:
                yield
            finally:
                live = False
                _owner_slot.reset(token)


def serialize_cos(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        lane = configured_cos_lane()
        slot = _owner_slot.get()
        if slot is not None:
            if (lane is None or not lane.split or kwargs.get("channel") != "html_text"
                    or slot() != (lane.path, kwargs.get("conversation_id"), get_ident())):
                raise RuntimeError("owner execution identity changed")
            return function(*args, **kwargs)
        if lane is None:
            return function(*args, **kwargs)
        # Voice, commands and callers without a verified history slot stay exclusive.
        with lane.hold(blocking=True) as held:
            if not held:
                raise RuntimeError("exclusive execution unavailable")
            return function(*args, **kwargs)
    return wrapped
