"""Offline capability probes. No Dropbox, iCloud, S3 or deployment calls."""
import base64
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import PurePosixPath
from cryptography.fernet import Fernet
from .broker import Version, uid


def digest(data):
    return sha256(data).hexdigest()


@dataclass(frozen=True)
class Event:
    number: int
    file: str
    data: bytes | None
    checksum: str
    size: int
    moved: bool = False


class Journal:
    def __init__(self):
        self.events = {}
        self.denied = set()
        self.pending = {}
        self.alert = None

    def poll(self, pages, highwater, expired=False):
        """Fixture provider exposes contiguous, immutable, numbered events."""
        candidate = {} if expired else self.events.copy()
        try:
            for page in pages:
                for event in page:
                    if event.moved:
                        self.denied.add(event.file)
                    if event.number in candidate:
                        if candidate[event.number] != event:
                            raise ValueError
                        continue
                    if event.number != len(candidate)+1:
                        raise ValueError
                    if event.data is not None and (digest(event.data) != event.checksum or
                                                   len(event.data) != event.size):
                        raise ValueError
                    if event.data is None and (event.checksum or event.size):
                        raise ValueError
                    candidate[event.number] = event
            if len(candidate) != highwater or not self.events.items() <= candidate.items():
                raise ValueError
        except (OSError, ValueError):
            self.alert = "Unverified history. Retry reconciliation before migration."
            return False
        self.events, self.alert = candidate, None
        return True


@dataclass
class Bridge:
    base: str
    common: str
    apple_id: str
    name: str
    operation: str = ""
    direction: str = ""

    def reconcile(self, broker, ctx, apple, identity, name, *, verified, free, reserve,
                  awake=True, remote_verified=True):
        with broker.lock:
            base = broker.read(ctx, self.base)
            current = broker.read(ctx, broker.heads[base.file, False])
            if not awake:
                return "Asleep", apple
            if verified is not True or not remote_verified or broker.stale:
                return "Access or readback unknown", apple
            if base.file in broker.pending:
                return "Owner reconciliation pending", apple
            if apple is None:
                return "Placeholder", apple
            if free < reserve + len(apple)+len(current.data)*2:
                return "Disk reserve", apple
            if identity != self.apple_id or name != self.name or current.path != name:
                broker.pending.add(base.file)
                return "Reconcile identity", apple
            if digest(apple) != self.common and current.data != apple:
                self.direction = "upload"
                self.operation = uid()
                broker.pending.discard(base.file)
                try:
                    updated = broker.save(ctx, self.operation, apple, base=self.base)
                except (PermissionError, ValueError):
                    broker.pending.add(base.file)
                    raise
                if updated.kind == "Conflict":
                    broker.pending.add(base.file)
                    return "Conflict", apple
                current = updated
            elif current.data != apple:
                self.direction = "download"
                self.operation = uid()
                apple = current.data
            self.common, self.base = digest(apple), current.ref
            broker.pending.discard(base.file)
            return "Verified", apple


def snapshot(broker, key, destination):
    """Recovery operator writes an encrypted, exclusive snapshot and verifies it."""
    with broker.lock:
        files = [dict(asdict(v), data=base64.b64encode(v.data).decode(), checksum=digest(v.data))
                 for v in broker.versions.values()]
        manifest = dict(owner=broker.owner, files=files, blocked=sorted(broker.blocked), pending=sorted(broker.pending),
                        grants=[(who, space, purpose, sorted(ops), until)
                                for (who,space,purpose),(ops,until) in broker.grants.items()],
                        heads=list(broker.heads.values()), spaces=broker.spaces,
                        online=broker.online, writable=broker.writable, checked=broker.checked,
                        instructions="Recover owner-only. Reauthorize separately.")
        payload = json.dumps(manifest).encode()
    with destination.open("xb") as f:
        f.write(Fernet(key).encrypt(payload))
    if Fernet(key).decrypt(destination.read_bytes()) != payload:
        raise ValueError("Recovery gap")
    return restore(key, destination)


def restore(key, source):
    manifest = json.loads(Fernet(key).decrypt(source.read_bytes()))
    return _restore_versions(manifest)


def _restore_versions(manifest):
    files = {}
    for item in manifest["files"]:
        item["data"] = base64.b64decode(item["data"], validate=True)
        item["sources"] = tuple(item["sources"])
        if digest(item["data"]) != item.pop("checksum"):
            raise ValueError("Invalid bytes")
        v = Version(**item)
        files[v.ref] = v
    if not set(manifest["heads"]) <= files.keys():
        raise ValueError("Missing version")
    return files


def reconcile_inventory(expected, recovered):
    gaps = []
    for ref, (path, checksum) in expected.items():
        p = PurePosixPath(path)
        if (p.is_absolute() or any(part.startswith(".") for part in p.parts) or
                ref not in recovered or recovered[ref].path != path or digest(recovered[ref].data) != checksum):
            gaps.append(ref)
    return gaps


def import_offline(key, source):
    """Import into an empty fixture service. Archived grants are never activated."""
    from .broker import Broker
    manifest = json.loads(Fernet(key).decrypt(source.read_bytes()))
    target = Broker(seed=False, owner=manifest["owner"])
    target.versions = _restore_versions(manifest)
    target.spaces = manifest["spaces"]
    target.pending = set(manifest["pending"])
    target.blocked = set(manifest["blocked"])
    target.online = bool(manifest.get("online", True))
    target.writable = bool(manifest.get("writable", True))
    if "checked" in manifest:
        target.checked = float(manifest["checked"])
    for ref in manifest["heads"]:
        v = target.versions[ref]
        target.heads[v.file, bool(v.commit)] = ref
    return target
