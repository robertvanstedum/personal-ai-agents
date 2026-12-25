"""Offline App Folder reader. No SDK, endpoints, credentials or live enrollment.

The transport normalizes provider metadata and an independent history witness.
A cursor or the last visible revision alone never constitutes retention proof.
Only synthetic bytes belong in this unencrypted fixture database.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import sqlite3
from time import time
from typing import Iterable, Protocol
from unicodedata import normalize

from .broker import Broker, Context, uid


class CursorExpired(Exception):
    pass


class Gap(Exception):
    """The previous checkpoint must be retained."""


@dataclass(frozen=True)
class Folder:
    account: str
    app: str
    folder_id: str
    root: str
    workspace: str


@dataclass(frozen=True)
class Access:
    folder: Folder
    physical_app_path: str
    app_only: bool
    parents_private: bool
    links_absent: bool
    effective_access: bool


@dataclass(frozen=True)
class Revision:
    file_id: str
    rev: str
    parent: str | None
    path: str
    size: int
    sha256: str
    deleted: bool = False
    # Proven provider ancestry only. A matching filename is insufficient.
    conflict_of: tuple[str, str] | None = None


@dataclass(frozen=True)
class Page:
    entries: tuple[tuple[str, str], ...]
    cursor: str
    has_more: bool


@dataclass(frozen=True)
class Coverage:
    start: str | None
    end: str
    # Complete chronological sequence for each changed file, including tombstones.
    chains: dict[str, tuple[str, ...]]
    complete: bool


class Transport(Protocol):
    # Must change on every scope, sharing or file-access change, including revocation.
    def access_epoch(self, folder: Folder) -> str: ...
    def access(self, folder: Folder, file_id: str | None) -> Access: ...
    def list_folder(self, folder: Folder, cursor: str | None) -> Iterable[Page]: ...
    def coverage(self, folder: Folder, start: str | None, end: str) -> Coverage: ...
    def list_revisions(self, folder: Folder, file_id: str, end: str) -> Iterable[Revision]: ...
    def download(self, folder: Folder, file_id: str, rev: str) -> tuple[str, str, bytes]: ...


def safe_path(path):
    parts = path.split("/")
    return (all(p and not p.startswith(".") and "\\" not in p for p in parts)
            and not any(ord(c) < 32 for c in path))


def checked(condition):
    if not condition:
        raise Gap


def verify_payload(v, response):
    file_id, rev, data = response
    checked(file_id == v.file_id and rev == v.rev and type(data) is bytes
            and len(data) == v.size and sha256(data).hexdigest() == v.sha256)
    return data


class AppFolder:
    """One enrolled root per fixture connection. Single polling writer."""

    def __init__(self, folder: Folder, transport: Transport, broker: Broker,
                 worker: Context, db: sqlite3.Connection, *, approved: dict[str, Folder], clock=time, receipts=None):
        # This registry belongs to the owner, not to transport discovery.
        private_root = folder.root.startswith("MiniMoi/minimoi-private/professional/")
        planning_root = (folder.root == "MiniMoi/planning-studio" or
                         folder.root.startswith("MiniMoi/planning-studio/"))
        if (approved.get(folder.workspace) != folder or not (private_root or planning_root)
                or broker.spaces.get(folder.workspace) is not private_root):
            raise PermissionError
        if receipts is not None and (receipts.owner != broker.owner or receipts.folder != folder
                                     or not receipts.separate_from(db)):
            raise PermissionError
        self.receipts = receipts
        self.approved = approved
        self.private_root = private_root
        if (not all(asdict(folder).values()) or not safe_path(folder.app) or "/" in folder.app
                or not folder.root.startswith("MiniMoi/") or not safe_path(folder.root)
                or folder.workspace not in broker.spaces or worker.purpose != "sync"
                or db.isolation_level is None or db.in_transaction):
            raise ValueError("Invalid fixture binding")
        self.folder, self.transport, self.broker = folder, transport, broker
        self.worker, self.db, self.clock = worker, db, clock
        self.failures = 0
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS checkpoint (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), binding TEXT NOT NULL,
                cursor TEXT, refreshed REAL, alert TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS versions (
                seq INTEGER PRIMARY KEY, fid TEXT NOT NULL, rev TEXT NOT NULL,
                logical TEXT NOT NULL, ref TEXT UNIQUE NOT NULL, metadata TEXT NOT NULL,
                payload BLOB, UNIQUE(fid,rev))""")
            binding = json.dumps([broker.owner, asdict(folder)], sort_keys=True)
            if receipts is not None:
                binding = "receipt-v1:" + binding
            db.execute("INSERT OR IGNORE INTO checkpoint VALUES(1,?,NULL,NULL,'unchecked')", (binding,))
            if db.execute("SELECT binding FROM checkpoint").fetchone()[0] != binding:
                raise PermissionError

    @property
    def cursor(self):
        return self.db.execute("SELECT cursor FROM checkpoint").fetchone()[0]

    @property
    def alert(self):
        refreshed, issue = self.db.execute("SELECT refreshed,alert FROM checkpoint").fetchone()
        if self.receipts is not None and not issue:
            try:
                self.receipts.check_end(self.cursor)
            except (Gap, sqlite3.Error):
                return "receipt-gap"
        return issue or ("stale" if refreshed is None or self.clock()-refreshed >= 300 else None)

    def _epoch(self):
        value = self.transport.access_epoch(self.folder)
        if not isinstance(value, str) or not value:
            raise PermissionError
        return value

    def _finish(self, ctx, epoch):
        self._authorize(ctx)
        if self._epoch() != epoch or not self.broker.allowed(ctx, self.folder.workspace):
            raise PermissionError

    def _authorize(self, ctx, fid=None):
        space = self.folder.workspace
        if (self.approved.get(space) != self.folder
                or self.broker.spaces.get(space) is not self.private_root
                or not self.broker.allowed(ctx, space)):
            raise PermissionError
        a = self.transport.access(self.folder, fid)
        if (not isinstance(a, Access) or a.folder != self.folder
                or a.physical_app_path != "Apps/"+self.folder.app
                or not all(flag is True for flag in (a.app_only, a.parents_private,
                                                     a.links_absent, a.effective_access))
                or self.approved.get(space) != self.folder
                or self.broker.spaces.get(space) is not self.private_root
                or not self.broker.allowed(ctx, space)):
            raise PermissionError

    def _heads(self):
        rows = self.db.execute("""SELECT fid,rev,logical,metadata FROM versions WHERE seq IN
            (SELECT max(seq) FROM versions GROUP BY fid)""")
        return {fid: (rev, logical, json.loads(meta)) for fid, rev, logical, meta in rows}

    def _scan(self, start):
        changes = {}
        last = None
        seen = set()
        for page in self.transport.list_folder(self.folder, start):
            checked(last is None or last.has_more is True)
            checked(page.cursor and page.cursor not in seen)
            seen.add(page.cursor)
            for fid, rev in page.entries:
                checked(fid and rev)
                changes.setdefault(fid, set()).add(rev)
            last = page
        checked(last is not None and last.has_more is False)
        proof = (self.receipts.coverage(start, last.cursor) if self.receipts is not None
                 else self.transport.coverage(self.folder, start, last.cursor))
        checked(isinstance(proof, Coverage) and proof.complete is True
                and proof.start == start and proof.end == last.cursor
                and changes.keys() == proof.chains.keys())
        if changes:
            checked(start != last.cursor)
        return changes, proof

    def _stage(self, changes, proof):
        heads = self._heads()
        full = proof.start is None
        if full:
            checked(heads.keys() <= changes.keys())
        pending = []
        touched = set()
        for fid, chain in proof.chains.items():
            self._authorize(self.worker, fid)
            checked(chain and len(set(chain)) == len(chain) and changes[fid] <= set(chain)
                    and chain[-1] in changes[fid])
            records = {}
            for v in self.transport.list_revisions(self.folder, fid, proof.end):
                if self.receipts is not None:
                    self.receipts.check(v)
                checked(v.file_id == fid and v.rev and records.setdefault(v.rev, v) == v)
            old = heads.get(fid)
            known = dict(self.db.execute(
                "SELECT rev,metadata FROM versions WHERE fid=? ORDER BY seq", (fid,)))
            if full and old:
                checked(chain[:len(known)] == tuple(known))
            # Reject provider revisions the witness missed, even if later
            # revisions claim a valid-looking parent. Known revisions are immutable.
            checked(records.keys() <= known.keys() | set(chain))
            for rev in known.keys() & records.keys():
                checked(json.dumps(asdict(records[rev]), sort_keys=True) == known[rev])
            logical = old[1] if old else uid()
            parent = old[0] if old and not full else None
            for rev in chain:
                v = records.get(rev)
                checked(v is not None and v.parent == parent and type(v.deleted) is bool
                        and safe_path(v.path) and v.path.startswith(self.folder.root+"/"))
                meta = json.dumps(asdict(v), sort_keys=True)
                row = self.db.execute("SELECT metadata,payload FROM versions WHERE fid=? AND rev=?",
                                      (fid,rev)).fetchone()
                if row:
                    checked(full and row[0] == meta)
                    if not v.deleted:
                        verify_payload(v, (fid, rev, row[1]))
                else:
                    if v.deleted:
                        checked(parent and v.size == 0 and not v.sha256)
                        data = None
                    else:
                        self._authorize(self.worker, fid)
                        data = verify_payload(v, self.transport.download(self.folder, fid, rev))
                    self.db.execute("""INSERT INTO versions(fid,rev,logical,ref,metadata,payload)
                                      VALUES(?,?,?,?,?,?)""",
                                    (fid,rev,logical,logical+"."+uid(),meta,data))
                if v.conflict_of:
                    pending.append((fid, v.conflict_of))
                parent = rev
            touched.add(fid)
        for fid, (ancestor, rev) in pending:
            checked(ancestor != fid and self.db.execute(
                "SELECT 1 FROM versions WHERE fid=? AND rev=? AND payload IS NOT NULL",
                (ancestor,rev)).fetchone())
        paths = set()
        for _, _, meta in self._heads().values():
            if not meta["deleted"]:
                key = normalize("NFC", meta["path"]).casefold()
                checked(key not in paths)
                paths.add(key)
        for fid in touched:
            self._authorize(self.worker, fid)

    def poll(self):
        """Return next poll delay. Failures never replace verified rows or cursor."""
        try:
            epoch = self._epoch()
            self._authorize(self.worker)
            start = self.cursor
            try:
                changes, proof = self._scan(start)
            except CursorExpired:
                checked(start is not None)
                changes, proof = self._scan(None)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                checked(self.cursor == start)
                self._stage(changes, proof)
                self._finish(self.worker, epoch)
                if self.receipts is not None:
                    self.receipts.check_end(proof.end)
                self.db.execute("UPDATE checkpoint SET cursor=?,refreshed=?,alert=NULL",
                                (proof.end,self.clock()))
            self.failures = 0
            return 60
        except PermissionError:
            reason = "access-unverified"
        except (Gap, CursorExpired, KeyError, ValueError, TypeError, AttributeError):
            reason = "revision-gap"
        except (OSError, sqlite3.Error):
            reason = "refresh-failed"
        with self.db:
            self.db.execute("UPDATE checkpoint SET alert=?", (reason,))
        self.failures = min(self.failures+1, 7)
        return min(60, 2**(self.failures-1))

    def references(self, ctx):
        """Only opaque references leave the provider boundary."""
        if self.db.in_transaction:
            raise Gap
        epoch = self._epoch()
        self._authorize(ctx)
        if self.alert:
            raise Gap
        result = []
        for fid, (rev, _, meta) in self._heads().items():
            if not meta["deleted"]:
                self._authorize(ctx, fid)
                result.append(self.db.execute("SELECT ref FROM versions WHERE fid=? AND rev=?",
                                              (fid,rev)).fetchone()[0])
        self._finish(ctx, epoch)
        if self.alert:
            raise Gap
        return result

    def read(self, ctx, ref):
        if self.db.in_transaction:
            raise Gap
        epoch = self._epoch()
        self._authorize(ctx)
        if self.alert:
            raise Gap
        row = self.db.execute("SELECT fid,rev,metadata FROM versions WHERE ref=?", (ref,)).fetchone()
        if not row:
            raise PermissionError
        fid, rev, meta = row
        if self._heads()[fid][2]["deleted"]:
            raise PermissionError
        v = Revision(**json.loads(meta))
        if v.deleted:
            raise PermissionError
        self._authorize(ctx, fid)
        data = verify_payload(v, self.transport.download(self.folder, fid, rev))
        self._authorize(ctx, fid)
        self._finish(ctx, epoch)
        if self.alert:
            raise Gap
        return data
