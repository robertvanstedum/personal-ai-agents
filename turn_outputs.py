"""Synthetic typed/voice byte sink. The trusted host, never a writer, selects
the turn and recipient. No shared directory scans or public download paths.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from secrets import token_hex
import sqlite3
import unicodedata


@dataclass(frozen=True)
class Destination:
    owner: str
    chat: str
    turn: str


class Outputs:
    """Dedicated local fixture database. Do not load private data."""
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS turns (
                  id TEXT PRIMARY KEY, owner TEXT NOT NULL, chat TEXT NOT NULL,
                  turn TEXT NOT NULL, state TEXT NOT NULL, UNIQUE(owner,chat,turn));
                CREATE TABLE IF NOT EXISTS files (
                  id TEXT PRIMARY KEY, batch TEXT NOT NULL REFERENCES turns(id),
                  name TEXT NOT NULL, data BLOB NOT NULL, UNIQUE(batch,name));
            """)

    @contextmanager
    def _tx(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            yield db

    def begin(self, destination):
        if type(destination) is not Destination or any(type(v) is not str or not v.strip()
                for v in (destination.owner,destination.chat,destination.turn)):
            raise PermissionError
        batch = token_hex(16)
        with self._tx() as db:
            db.execute("INSERT INTO turns VALUES (?,?,?,?,'open')",
                       (batch,destination.owner,destination.chat,destination.turn))

        def write(name,data):
            if (type(name) is not str or not name.strip() or name.startswith('.')
                    or len(name.encode())>240 or '/' in name or chr(92) in name
                    or any(unicodedata.category(c).startswith('C') for c in name)
                    or type(data) is not bytes or len(data)>5*1024*1024):
                raise ValueError
            with self._tx() as db:
                if not db.execute("SELECT 1 FROM turns WHERE id=? AND state='open'",(batch,)).fetchone():
                    raise PermissionError
                if db.execute("SELECT count(*) FROM files WHERE batch=?",(batch,)).fetchone()[0]>=5:
                    raise ValueError
                db.execute("INSERT INTO files VALUES (?,?,?,?)",(token_hex(16),batch,name,data))
        return write

    def finish(self, destination, *, publish):
        if type(publish) is not bool:
            raise ValueError
        with self._tx() as db:
            args = (destination.owner,destination.chat,destination.turn)
            row = db.execute("""SELECT id FROM turns WHERE owner=? AND chat=? AND turn=?
                               AND state='open'""",args).fetchone()
            if not row:
                raise PermissionError
            db.execute('UPDATE turns SET state=? WHERE id=?', ('published' if publish else 'stopped',row[0]))
            if not publish:
                db.execute('DELETE FROM files WHERE batch=?',row)
                return []
            return [{'name':name,'bytes':size,'url':'files/turn/'+ref}
                    for ref,name,size in db.execute(
                        'SELECT id,name,length(data) FROM files WHERE batch=? ORDER BY name',row)]

    def download(self, ref, *, permitted, deliver):
        # Published rows are immutable. Release the read connection before callbacks.
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("""SELECT owner,chat,turn,name,data FROM turns t JOIN files f
                ON t.id=f.batch WHERE f.id=? AND state='published'""",(ref,)).fetchone()
        if not row or permitted(Destination(*row[:3])) is not True:
            raise PermissionError
        return deliver(row[3], row[4])
