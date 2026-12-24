"""Fsynced operator container ownership, not task/outcome authority."""
import json
import os
from pathlib import Path
import sqlite3
from contextlib import contextmanager


class Store:
    def __init__(self,root):
        self.root=Path(root)
        if not self.root.is_absolute() or self.root.resolve()!=self.root:raise ValueError('private_operator_root_required')
        self.root.mkdir(mode=0o700,parents=False,exist_ok=True)
        info=self.root.stat()
        if info.st_uid!=os.geteuid() or info.st_mode & 0o077:raise ValueError('private_operator_root_required')
        self.path=self.root/'ownership.sqlite'
        if self.path.is_symlink():raise ValueError('operator_store_symlink')
        with self.tx() as c:
            c.execute('CREATE TABLE IF NOT EXISTS allocations (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, body TEXT NOT NULL)')
        os.chmod(self.path,0o600)
        fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)

    @contextmanager
    def tx(self):
        # Controller and watchdog share this file and neither does engine I/O while holding it, so a wait means a slow
        # disk, not a fault. Giving up early lost finished work. Callers check expiry again after the wait.
        c=sqlite3.connect(self.path,timeout=5)
        try:
            c.execute('PRAGMA synchronous=FULL');c.execute('BEGIN IMMEDIATE')
            yield c;c.commit()
        except BaseException:c.rollback();raise
        finally:c.close()

    def get(self,key):
        with self.tx() as c:
            row=c.execute('SELECT body FROM allocations WHERE id=?',(key,)).fetchone()
            return json.loads(row[0]) if row else None

    def insert(self,key,body):
        with self.tx() as c:
            if c.execute('SELECT 1 FROM allocations WHERE id=?',(key,)).fetchone():return False
            # Keep watchdog scan bounded. Terminal tombstones remain retained.
            records=c.execute('SELECT body FROM allocations').fetchmany(257)
            if len(records)>=256:raise ValueError('operator_store_capacity')
            if any(json.loads(r[0]).get('terminal') is None for r in records):
                raise ValueError('operator_busy')
            c.execute('INSERT INTO allocations VALUES (?,?)',(key,json.dumps(body,sort_keys=True)))
            return True

    def update(self,key,change):
        with self.tx() as c:
            row=c.execute('SELECT body FROM allocations WHERE id=?',(key,)).fetchone()
            if row is None:raise ValueError('ownership_missing')
            body=json.loads(row[0]);change(body)
            c.execute('UPDATE allocations SET body=? WHERE id=?',(json.dumps(body,sort_keys=True),key))
            return body

    def active(self):
        with self.tx() as c:
            rows=c.execute('SELECT body FROM allocations LIMIT 257').fetchall()
            if len(rows)>256:raise ValueError('operator_store_capacity')
            return [json.loads(r[0]) for r in rows if json.loads(r[0]).get('terminal') is None]

    def heartbeat(self,value=None):
        with self.tx() as c:
            if value is not None:
                c.execute("INSERT INTO metadata VALUES ('watchdog',?) ON CONFLICT(key) DO UPDATE SET body=excluded.body",(json.dumps(value),))
            row=c.execute("SELECT body FROM metadata WHERE key='watchdog'").fetchone()
            return json.loads(row[0]) if row else None
