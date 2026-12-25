"""Bounded synthetic event journal. The SQLite transaction is the commit point."""
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import os
import re
import secrets
import sqlite3
import time

from .broker import Context
from .finder import Finder
from .dropbox_adapter import Gap

ROOT = Path("/app/runtime/finder")
LIMIT = 32
# Never persist arbitrary owner data. Only an enumeration index goes to disk.
EDITS = ("Proposal section 2: 10 minute checks", "Proposal section 2: 15 minute checks",
         "Synthetic invitation follow-up", "Synthetic review complete")
SCHEMA = "finder-v1"


def scope_id(grant):
    identity = (SCHEMA, grant.owner, str(grant.account), grant.mc, grant.cos)
    return sha256("\0".join(identity).encode()).hexdigest()


def _path():
    if (ROOT.resolve() != ROOT or not ROOT.is_dir() or ROOT.stat().st_mode & 0o077
            or ROOT.stat().st_uid != os.geteuid()):
        raise PermissionError
    return ROOT/"journal.sqlite"


def initialize(grant):
    path = _path()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE binding (scope TEXT PRIMARY KEY, seed TEXT, created REAL,
                     calls INTEGER DEFAULT 0, last_ok REAL, gaps INTEGER DEFAULT 0,
                     entries INTEGER DEFAULT 0, seal TEXT DEFAULT '')""")
        db.execute("""CREATE TABLE ops (seq INTEGER PRIMARY KEY, actor TEXT NOT NULL,
                   op TEXT NOT NULL, base TEXT NOT NULL, edit INTEGER NOT NULL,
                   receipt TEXT UNIQUE NOT NULL, committed REAL NOT NULL, UNIQUE(actor,op))""")
        db.execute("INSERT INTO binding(scope,seed,created) VALUES(?,?,?)",
                   (scope_id(grant),secrets.token_hex(24),time.time()))


def _open(grant):
    path = _path()
    if (not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1
            or path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077):
        raise Gap
    db = sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=3)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT scope,seed,created FROM binding").fetchall()
        if len(row)!=1 or row[0][0]!=scope_id(grant):
            raise Gap
        return db
    except Exception:
        db.close()
        raise


class JournalFinder(Finder):
    """Replay the synthetic provider in a request-local instance, even across workers."""

    def new_id(self):
        self.serial += 1
        return sha256(f"{self.seed}/{self.serial}".encode()).hexdigest()[:24]

    def add(self,*args,**kwargs):
        v = super().add(*args,**kwargs)
        stamp = datetime.fromtimestamp(self.at,timezone.utc).isoformat(timespec="seconds")
        self.versions[v.ref] = replace(v,modified=stamp)
        return self.versions[v.ref]

    def __init__(self,db,grant):
        self.db = db
        self.seed,self.at = db.execute("SELECT seed,created FROM binding").fetchone()
        self.serial = 0
        self.grant_scope = grant
        super().__init__(owner=grant.owner)
        self.count = 0

    @staticmethod
    def checksum(previous, values):
        return sha256(repr((previous,values)).encode()).hexdigest()

    def replay(self):
        expected,seal = self.db.execute("SELECT entries,seal FROM binding").fetchone()
        actual = ""
        for seq,actor,op,base,edit,receipt,stamp in self.db.execute("SELECT * FROM ops ORDER BY seq"):
            if (seq != self.count+1 or seq>LIMIT or actor not in ("MC","CoS")
                    or not 0<=edit<len(EDITS) or not re.fullmatch("[a-f0-9]{64}",op)):
                raise Gap
            actual = self.checksum(actual,(seq,actor,op,base,edit,receipt,stamp))
            self.at = stamp
            ctx = Context(actor,owner=self.owner,chat=self.grant_scope.mc if actor=="MC" else self.grant_scope.cos)
            result = super().save(ctx,op,EDITS[edit].encode(),base,confirm=lambda:ctx)
            if result.ref != receipt:
                raise Gap
            self.count = seq
        if (self.count,actual)!=(expected,seal):
            raise Gap
        self.seal = actual

    def save(self,ctx,op,data,base="",*,confirm=None):
        edit = EDITS.index(data.decode())
        op = sha256(op.encode()).hexdigest()
        repeated = (ctx,op) in self.submissions
        if not repeated and self.count >= LIMIT:
            raise Gap
        self.at = time.time()
        v = super().save(ctx,op,data,base,confirm=confirm)
        if not repeated:
            self.db.execute("INSERT INTO ops(actor,op,base,edit,receipt,committed) VALUES(?,?,?,?,?,?)",
                            (ctx.actor,op,base,edit,v.ref,self.at))
            self.count += 1
            self.seal = self.checksum(self.seal,(self.count,ctx.actor,op,base,edit,v.ref,self.at))
            self.db.execute("UPDATE binding SET entries=?,seal=?",(self.count,self.seal))
        return v


@contextmanager
def transaction(grant):
    with closing(_open(grant)) as db, db:
        finder = JournalFinder(db,grant)
        try:
            finder.replay()
            yield finder
            db.execute("UPDATE binding SET calls=calls+1,last_ok=?,gaps=gaps+?",
                       (time.time(),int(bool(finder.issues))))
        finally:
            finder.close()


def status(grant):
    with closing(_open(grant)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise Gap
        finder = JournalFinder(db,grant)
        try:
            finder.replay()
            calls,last,gaps = db.execute("SELECT calls,last_ok,gaps FROM binding").fetchone()
            return dict(operations=finder.count,limit=LIMIT,verified_calls=calls,last_verified=last,
                        incomplete_refreshes=gaps,expires=grant.expires)
        finally:
            finder.close()


if __name__ == "__main__":
    import json
    import sys
    from .scope import enrollment
    grant = enrollment(portal=True)
    if not grant or sys.argv[1:] not in (["init"],["status"]):
        raise SystemExit("Disabled or invalid staging enrollment")
    if sys.argv[1:] == ["init"]:
        initialize(grant)
    print(json.dumps(status(grant)))
