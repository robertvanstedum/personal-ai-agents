"""Isolated synthetic bridge. No real paths, provider credentials or background service."""
from base64 import urlsafe_b64decode
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from io import BytesIO
import json
import os
import sqlite3
from cryptography.fernet import Fernet
from . import broker as broker_mod
from .broker import Broker, Context
from .providers import Bridge, digest, import_offline, snapshot


class Stopped(Exception):
    pass


class Buffer:
    """Use the existing encrypted snapshot format without plaintext temp files."""
    def __init__(self, data=b''):
        self.data = data

    @contextmanager
    def open(self, mode):
        if mode != 'xb' or self.data:
            raise FileExistsError
        with BytesIO() as stream:
            yield stream
            self.data = stream.getvalue()

    def read_bytes(self):
        return self.data


@dataclass(frozen=True)
class Device:
    identity: str
    name: str
    data: bytes | None
    verified: bool = True
    uploaded: bool = True
    awake: bool = True
    free: int = 100000
    deleted: bool = False


class Continuity:
    """One encrypted generation per accepted change. Reauthorize on every transaction."""
    def __init__(self, path, key, owner, authorize):
        self.path, self.key, self.owner, self.authorize = path, key, owner, authorize

    def initialize(self, archive=None, recovery_key=None):
        if archive is None:
            broker = Broker(owner=self.owner)
            bridges = {v.space: Bridge(v.ref, digest(v.data), 'fixture-'+v.space, v.path)
                       for v in (broker.draft, broker.private)}
        else:
            broker, bridges = self._decode(archive.read_bytes(), recovery_key)
        payload = self._encode(broker, bridges, self.key)
        os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with self._db() as db:
            db.execute('CREATE TABLE checkpoints(seq INTEGER PRIMARY KEY, sealed BLOB NOT NULL)')
            db.execute('INSERT INTO checkpoints(sealed) VALUES(?)', (payload,))

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path.resolve().as_uri()+'?mode=rw', uri=True)) as db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()

    def _encode(self, broker, bridges, key):
        buf = Buffer()
        snapshot(broker, key, buf)
        state = dict(schema=1, broker=buf.data.decode('ascii'),
                     bridges={s: asdict(b) for s,b in bridges.items()})
        return Fernet(key).encrypt(json.dumps(state).encode())

    def _decode(self, data, key):
        state = json.loads(Fernet(key).decrypt(data))
        if state['schema'] != 1 or set(state['bridges']) != {'Planning','Professional'}:
            raise ValueError('Unknown checkpoint')
        broker = import_offline(key, Buffer(state['broker'].encode('ascii')))
        if broker.owner != self.owner or broker.grants:
            raise PermissionError
        bridges = {}
        for s, fields in state['bridges'].items():
            bridge = Bridge(**fields)
            v = broker.versions[bridge.base]
            if (v.space, v.path, digest(v.data)) != (s, bridge.name, bridge.common):
                raise ValueError('Invalid bridge binding')
            bridges[s] = bridge
        return broker, bridges

    def _latest(self, db):
        row = db.execute('SELECT sealed FROM checkpoints ORDER BY seq DESC LIMIT 1').fetchone()
        if not row:
            raise ValueError('Missing checkpoint')
        return self._decode(row[0], self.key)

    def backup(self, destination, recovery_key):
        if urlsafe_b64decode(recovery_key) == urlsafe_b64decode(self.key):
            raise ValueError('Separate key required')
        with self._db() as db:
            broker, bridges = self._latest(db)
            data = self._encode(broker, bridges, recovery_key)
            with destination.open('xb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if destination.read_bytes() != data:
                raise IOError('Archive readback failed')
            self._decode(data, recovery_key)

    def _permit(self, ctx, space, operation):
        if ((space == 'Professional' and ctx.private is not True)
                or ctx.owner != self.owner or space not in ('Planning','Professional')
                or self.authorize(ctx, space, operation) is not True):
            raise PermissionError

    def _transact(self, ctx, space, action, *, guard=None):
        with self._db() as db:
            broker, bridges = self._latest(db)
            self._permit(ctx, space, 'read')
            broker.grant(ctx.actor, space, {'read'}, purpose=ctx.purpose)
            bridge = bridges[space]
            base = broker.read(ctx, bridge.base)
            head = broker.read(ctx, broker.heads[base.file, False])
            versions = len(broker.versions)
            before = (head.ref, asdict(bridge), set(broker.pending), versions,
                      broker.online, broker.checked, broker.writable)
            def revise():
                self._permit(ctx, space, 'revise')
                broker.grant(ctx.actor, space, {'read','revise'}, purpose=ctx.purpose)
            result = action(broker, bridge, head, revise)
            after = (broker.heads[base.file, False], asdict(bridge), broker.pending, len(broker.versions),
                     broker.online, broker.checked, broker.writable)
            if before != after:
                sealed = self._encode(broker, bridges, self.key)
                db.execute('INSERT INTO checkpoints(sealed) VALUES(?)', (sealed,))
            self._permit(ctx, space, 'read')
            if versions != len(broker.versions):
                self._permit(ctx, space, 'revise')
            if guard:
                guard()
            return result

    def current(self, ctx, space):
        def read(b, bridge, head, revise):
            if b.stale:
                raise ValueError('Current copy unverified')
            again = b.read(ctx, head.ref)
            if again.ref != head.ref or again.data != head.data:
                raise ValueError('Current copy unverified')
            return again
        return self._transact(ctx, space, read)

    def freshness(self, ctx, space):
        def view(b, bridge, head, revise):
            stale = b.stale
            info = dict(actor=ctx.actor, space=space, revision=head.ref,
                        source=bridge.apple_id, age_seconds=broker_mod.time()-b.checked,
                        fresh=not stale, online=b.online)
            if stale:
                return info
            again = b.read(ctx, head.ref)
            if again.ref != head.ref or again.data != head.data:
                raise ValueError('Current copy unverified')
            info['digest'] = digest(again.data)
            return info
        return self._transact(ctx, space, view)

    def note_access(self, ctx, space, *, online=True, at=None):
        def mark(b, bridge, head, revise):
            b.online = online is True
            if at is not None:
                b.checked = at
            elif online is True:
                b.checked = broker_mod.time()
            return None
        return self._transact(ctx, space, mark)

    def edit(self, ctx, space, ref, data):
        def save(b, bridge, head, revise):
            if head.ref != ref:
                raise ValueError('Stale edit')
            revise()
            return b.save(ctx, 'edit-'+ref, data, base=ref)
        return self._transact(ctx, space, save)

    def tick(self, ctx, space, device, compare_and_swap, *, stop=None):
        def guard():
            self._permit(ctx, space, 'replicate')
            if stop is not None and stop.is_set():
                raise Stopped
        guard()
        def sync(b, bridge, head, revise):
            if device.verified is not True or not device.awake or device.uploaded is not True:
                return 'Waiting for verified device'
            if head.file in b.pending:
                return 'Owner reconciliation pending'
            if device.deleted or (device.identity, device.name) != (bridge.apple_id, bridge.name):
                b.pending.add(head.file)
                return 'Owner reconciliation pending'
            if device.data is None:
                return 'Placeholder'
            if device.data != head.data and digest(device.data) != bridge.common:
                revise()
            status, desired = bridge.reconcile(b, ctx, device.data, device.identity, device.name,
                                              verified=True, free=device.free, reserve=1024)
            if status == 'Verified' and desired != device.data:
                self._permit(ctx, space, 'read')
                guard()
                if compare_and_swap(device, desired) is not True:
                    raise IOError('Device changed or readback unconfirmed')
                guard()
            return status
        return self._transact(ctx, space, sync, guard=guard)

    def watch(self, ctx, space, read_device, compare_and_swap, stop, report):
        delay = 1
        while not stop.is_set():
            try:
                self._permit(ctx, space, "read")
                self._permit(ctx, space, "replicate")
                status = self.tick(ctx, space, read_device(), compare_and_swap, stop=stop)
            except Stopped:
                return
            except PermissionError:
                report("Access denied")
                return
            except (OSError, sqlite3.OperationalError):
                report('Retry pending')
                if stop.wait(delay):
                    return
                delay = min(60, delay*2)
            else:
                report(status)
                delay = 1
                if stop.wait(60):
                    return
