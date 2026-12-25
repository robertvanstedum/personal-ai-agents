"""Synthetic operator-side backup rehearsal. No runtime, cloud or credential loading."""
import base64
from dataclasses import dataclass, asdict
from hashlib import sha256
import json
from pathlib import Path
import shutil

from cryptography.fernet import Fernet
from .dropbox_adapter import checked, safe_path


@dataclass(frozen=True)
class Receipt:
    key: str
    version: str
    checksum: str


def _validate(document, owner, folder):
    checked(document['schema']==1 and document['owner']==owner and
            document['folder']==asdict(folder) and document['cursor'])
    seen, logical, heads = set(), {}, {}
    for item in document['rows']:
        v = item['metadata']
        fid, rev = v['file_id'], v['rev']
        checked(fid and rev and (fid,rev) not in seen and v['parent']==heads.get(fid))
        checked(safe_path(v['path']) and v['path'].startswith(folder.root+'/'))
        checked(item['logical']==logical.setdefault(fid,item['logical']) and
                item['ref'].startswith(item['logical']+'.'))
        if v['deleted'] is True:
            checked(v['parent'] and item['bytes'] is None and not v['sha256'] and v['size']==0)
        else:
            checked(v['deleted'] is False)
            data=base64.b64decode(item['bytes'],validate=True)
            checked(len(data)==v['size'] and sha256(data).hexdigest()==v['sha256'])
        heads[fid]=rev
        seen.add((fid,rev))
    checked(len(logical)==len(set(logical.values())))
    checked(len({r['ref'] for r in document['rows']})==len(seen))
    return document


def recover(reader, receipt, key, owner, folder):
    """Read one pinned version for offline inspection. Never import live grants."""
    sealed=reader(receipt.key,receipt.version)
    checked(sha256(sealed).hexdigest()==receipt.checksum)
    return _validate(json.loads(Fernet(key).decrypt(sealed)),owner,folder)


def _binding(adapter, owner, folder):
    check = json.dumps([owner, asdict(folder)], sort_keys=True)
    r = adapter.receipts
    checked(adapter.broker.owner == r.owner == owner and adapter.folder == r.folder == folder)
    checked(adapter.approved.get(folder.workspace) == folder and r.separate_from(adapter.db))
    checked(r.db.execute("SELECT binding FROM registry").fetchall() == [(check,)])
    checked(adapter.db.execute("SELECT binding FROM checkpoint").fetchall() == [('receipt-v1:'+check,)])


def archive(adapter, create, reader, key):
    """Caller supplies independent create-only and recovery capabilities."""
    checked(adapter.receipts is not None and not adapter.db.in_transaction)
    db=adapter.db
    with db:
        db.execute('BEGIN IMMEDIATE')
        checked(not adapter.alert)
        owner,folder=adapter.broker.owner,adapter.folder
        _binding(adapter,owner,folder)
        cursor=adapter.cursor
        proof=adapter.receipts.coverage(None,cursor)
        rows=[]
        actual={}
        for fid,rev,logical,ref,meta,data in db.execute(
                'SELECT fid,rev,logical,ref,metadata,payload FROM versions ORDER BY seq'):
            v=json.loads(meta)
            checked((fid,rev)==(v['file_id'],v['rev']))
            witness=adapter.receipts.db.execute(
                'SELECT metadata FROM receipts WHERE fid=? AND rev=?',(fid,rev)).fetchone()
            checked(witness==(meta,))
            actual.setdefault(fid,[]).append(rev)
            rows.append(dict(logical=logical,ref=ref,metadata=v,
                             bytes=None if data is None else base64.b64encode(data).decode()))
        checked({k:tuple(v) for k,v in actual.items()}==proof.chains)
        document=dict(schema=1,owner=owner,folder=asdict(folder),cursor=cursor,rows=rows)
        _validate(document,owner,folder)
        sealed=Fernet(key).encrypt(json.dumps(document,sort_keys=True).encode())
        checksum=sha256(sealed).hexdigest()
        name='synthetic-v1/'+checksum
        _binding(adapter,owner,folder)
        version=create(name,sealed)
        checked(isinstance(version,str) and version and version!='null')
        receipt=Receipt(name,version,checksum)
        checked(recover(reader,receipt,key,owner,folder)==document)
        checked(not adapter.alert)
        _binding(adapter,owner,folder)
        return receipt


def materialize(document, destination):
    """Write one validated generation into an empty directory. Incomplete trees are deleted."""
    from .dropbox_adapter import Folder
    destination = Path(destination)
    checked(not destination.exists() or not any(destination.iterdir()))
    folder = Folder(**document["folder"])
    _validate(document, document["owner"], folder)
    destination.mkdir(parents=True, exist_ok=True)
    report = []
    try:
        for item in document["rows"]:
            meta = item["metadata"]
            name = item["ref"].replace("/", "_")
            path = destination / name
            if item["bytes"] is None:
                checked(meta["deleted"] is True)
                path.write_bytes(b"")
                digest = ""
            else:
                data = base64.b64decode(item["bytes"], validate=True)
                checked(len(data) == meta["size"] and sha256(data).hexdigest() == meta["sha256"])
                path.write_bytes(data)
                digest = meta["sha256"]
            report.append(dict(ref=item["ref"], digest=digest, deleted=meta["deleted"],
                               parent=meta["parent"], logical=item["logical"]))
        (destination / "MANIFEST.json").write_text(json.dumps(
            {k: document[k] for k in ("schema", "owner", "cursor") if k in document},
            sort_keys=True))
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return report


def compare(expected, recovered):
    """Per-version comparison. No keys, grants or provider claims."""
    exp = {row["ref"]: row for row in expected}
    got = {row["ref"]: row for row in recovered}
    rows = []
    for ref in sorted(set(exp) | set(got)):
        a, b = exp.get(ref), got.get(ref)
        rows.append({
            "ref": ref,
            "match": a == b,
            "expected_digest": None if a is None else a.get("digest"),
            "recovered_digest": None if b is None else b.get("digest"),
            "deleted": None if b is None else b.get("deleted"),
        })
    return {"complete": exp.keys() == got.keys() and all(row["match"] for row in rows),
            "versions": rows}


class Generations:
    """One active generation. Failed installs leave the previous tree in place."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.history = self.root / "history"
        self.history.mkdir(exist_ok=True)
        self.pointer = self.root / "ACTIVE"

    def current(self):
        if not self.pointer.exists():
            return None
        path = Path(self.pointer.read_text().strip())
        return path if path.is_dir() and (path / "MANIFEST.json").is_file() else None

    def install(self, document):
        staging = self.root / "staging"
        if staging.exists():
            shutil.rmtree(staging)
        try:
            report = materialize(document, staging)
            checked((staging / "MANIFEST.json").is_file())
        except Exception:
            if staging.exists():
                shutil.rmtree(staging)
            raise
        seq = len(list(self.history.iterdir())) + 1
        dest = self.history / f"g{seq}"
        staging.rename(dest)
        previous = self.current()
        self.pointer.write_text(str(dest))
        return dest, previous, report
