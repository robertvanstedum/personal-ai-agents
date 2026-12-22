"""Synthetic submissions only. A cursor never supplies its own coverage proof."""
from dataclasses import asdict
import json
import os

from .dropbox_adapter import Coverage, checked, safe_path, verify_payload


class Receipts:
    """Dedicated local test database. Bind one owner, workspace and provider root."""
    def __init__(self, db, owner, folder):
        if not owner or db.in_transaction or db.isolation_level is None:
            raise ValueError("Invalid receipt store")
        self.db = db
        self.owner = owner
        self.folder = folder
        binding = json.dumps([owner, asdict(folder)],sort_keys=True)
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS registry(id INTEGER PRIMARY KEY CHECK(id=1), binding TEXT)")
            db.execute("INSERT OR IGNORE INTO registry VALUES(1,?)",(binding,))
            if db.execute("SELECT binding FROM registry").fetchone() != (binding,):
                raise PermissionError
            db.execute("""CREATE TABLE IF NOT EXISTS receipts(
                seq INTEGER PRIMARY KEY, fid TEXT, rev TEXT, metadata TEXT, UNIQUE(fid,rev))""")
            db.execute("""CREATE TABLE IF NOT EXISTS boundaries(
                cursor TEXT PRIMARY KEY, through_seq INTEGER NOT NULL)""")

    def separate_from(self, db):
        def path(conn):
            return next(row[2] for row in conn.execute("PRAGMA database_list") if row[1]=="main")
        a,b = path(self.db),path(db)
        return bool(a and b and not os.path.samefile(a,b))

    def check_end(self, cursor):
        checked(cursor and not self.db.in_transaction)
        n = self._index(cursor)
        checked(self.db.execute("SELECT count(*),coalesce(max(seq),0) FROM receipts").fetchone()
                == (n,n))

    def record(self, v, data):
        """Trusted submission callback, before acknowledging a provider operation."""
        checked(v.file_id and v.rev and safe_path(v.path)
                and v.path.startswith(self.folder.root + '/') and type(v.deleted) is bool)
        if v.deleted:
            checked(data is None and v.parent and not v.sha256 and v.size == 0)
        else:
            verify_payload(v,(v.file_id,v.rev,data))
        meta = json.dumps(asdict(v),sort_keys=True)
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT metadata FROM receipts WHERE fid=? AND rev=?",
                               (v.file_id,v.rev)).fetchone()
            if prior:
                checked(prior == (meta,))
                return
            last = db.execute("SELECT rev FROM receipts WHERE fid=? ORDER BY seq DESC LIMIT 1",
                              (v.file_id,)).fetchone()
            checked(v.parent == (last[0] if last else None))
            db.execute("INSERT INTO receipts(fid,rev,metadata) VALUES(?,?,?)",(v.file_id,v.rev,meta))

    def seal(self, cursor, count):
        """Only the controlled test writer knows when all submissions are accounted for."""
        checked(cursor and type(count) is int and count >= 0)
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            checked(db.execute("SELECT count(*),coalesce(max(seq),0) FROM receipts").fetchone()
                    == (count,count))
            db.execute("INSERT OR IGNORE INTO boundaries VALUES(?,?)",(cursor,count))
            checked(self._index(cursor) == count)

    def _index(self,cursor):
        if cursor is None:
            return 0
        row = self.db.execute("SELECT through_seq FROM boundaries WHERE cursor=?",(cursor,)).fetchone()
        checked(row is not None)
        return row[0]

    def coverage(self, start, end):
        self.check_end(end)
        lo,hi = self._index(start),self._index(end)
        checked(hi >= lo)
        chains = {}
        rows = self.db.execute("SELECT fid,rev FROM receipts WHERE seq>? AND seq<=? ORDER BY seq",
                               (lo,hi)).fetchall()
        checked(len(rows)==hi-lo)
        for fid,rev in rows:
            chains.setdefault(fid,[]).append(rev)
        return Coverage(start,end,{k:tuple(v) for k,v in chains.items()},True)

    def check(self,v):
        row = self.db.execute("SELECT metadata FROM receipts WHERE fid=? AND rev=?",
                              (v.file_id,v.rev)).fetchone()
        checked(row == (json.dumps(asdict(v),sort_keys=True),))
