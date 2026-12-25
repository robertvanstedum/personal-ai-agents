"""Persistent, private host authority for the one Dev review route."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import sqlite3
import time


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


CASE_LIMIT = 24
SESSIONS_PER_ACCOUNT = 4


class Capacity(Exception):
    pass


class Store:
    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_absolute() or not self.path.parent.is_dir():
            raise ValueError("Review storage needs a provisioned private directory")
        self.guard = self.path.with_name(self.path.name + ".guard")
        for target in (self.path, self.guard):
            if target.is_symlink():
                raise ValueError("Session files cannot be symlinks")
            target.touch(mode=0o600, exist_ok=True)
        if self.guard.samefile(self.path):
            raise ValueError("Session files must be distinct")
        for target in (self.path, self.guard):
            with self.connect(target) as db:
                db.execute("""
                CREATE TABLE IF NOT EXISTS session (
                    hash TEXT PRIMARY KEY, route TEXT NOT NULL, account TEXT NOT NULL,
                    generation TEXT NOT NULL, expires INTEGER NOT NULL
                );
                """)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS native_case (
                    id TEXT PRIMARY KEY, route TEXT NOT NULL, origin TEXT NOT NULL,
                    owner TEXT NOT NULL, cohort TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0, delivered INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS verification (
                    command TEXT PRIMARY KEY, case_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    digest TEXT NOT NULL
                );
            """)

    @contextmanager
    def connect(self, target=None):
        db = sqlite3.connect(target or self.path, timeout=0.25 if target else 5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def start_session(self, nonce, route, account, generation, expires):
        for target in (self.guard, self.path):
            with self.connect(target) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM session WHERE expires <= ?", (int(time.time()),))
                db.execute("INSERT INTO session VALUES(?,?,?,?,?)",
                           (digest(nonce), route, account, generation, expires))
                db.execute("""DELETE FROM session WHERE hash IN (
                                SELECT hash FROM session WHERE account = ?
                                ORDER BY rowid DESC LIMIT -1 OFFSET ?)""",
                           (account, SESSIONS_PER_ACCOUNT))

    def session_valid(self, nonce, route, account, generation, now):
        for target in (self.guard, self.path):
            with self.connect(target) as db:
                row = db.execute("""SELECT 1 FROM session WHERE hash = ? AND route = ? AND account = ?
                                    AND generation = ? AND expires > ?""",
                                 (digest(nonce), route, account, generation, now)).fetchone()
                if row is None:
                    return False
        return True

    def logout(self, nonce):
        # Both grants are required. One committed absence invalidates the session.
        failures = 0
        for target in (self.guard, self.path):
            try:
                with self.connect(target) as db:
                    db.execute("DELETE FROM session WHERE hash = ?", (digest(nonce),))
            except (OSError, sqlite3.Error):
                failures += 1
        if failures == 2:
            raise sqlite3.OperationalError("Review logout unavailable")

    def invalidate_sessions_offline(self):
        """Run with portal workers stopped. Failure means stay offline and retry."""
        for target in (self.path, self.guard):
            with self.connect(target) as db:
                db.execute("DELETE FROM session")
        for target in (self.path, self.guard):
            with self.connect(target) as db:
                if db.execute("SELECT 1 FROM session LIMIT 1").fetchone():
                    raise RuntimeError("Session purge incomplete")

    def open_case(self, case, route, origin, owner, cohort):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT * FROM native_case WHERE id = ?", (case,)).fetchone()
            if prior is not None:
                return prior
            count = db.execute("SELECT count(*) FROM native_case WHERE route = ?", (route,)).fetchone()[0]
            if count >= CASE_LIMIT:
                raise Capacity()
            db.execute("INSERT INTO native_case(id,route,origin,owner,cohort) VALUES(?,?,?,?,?)",
                       (case, route, origin, owner, cohort))
            return db.execute("SELECT * FROM native_case WHERE id = ?", (case,)).fetchone()

    def case(self, case):
        with self.connect() as db:
            return db.execute("SELECT * FROM native_case WHERE id = ?", (case,)).fetchone()

    def cases(self, route, origin, owner, cohort):
        with self.connect() as db:
            return db.execute("""SELECT id FROM native_case WHERE route = ? AND origin = ? AND owner = ?
                                 AND cohort = ? AND revoked = 0 ORDER BY rowid DESC""",
                              (route, origin, owner, cohort)).fetchall()

    def revoke_case(self, case):
        with self.connect() as db:
            db.execute("UPDATE native_case SET revoked = 1 WHERE id = ?", (case,))

    def mark_delivered(self, case):
        with self.connect() as db:
            result = db.execute("UPDATE native_case SET delivered = 1 WHERE id = ? AND revoked = 0", (case,))
            return result.rowcount == 1

    def verification(self, command):
        with self.connect() as db:
            row = db.execute("SELECT case_id, revision, digest FROM verification WHERE command = ?",
                             (command,)).fetchone()
        return tuple(row) if row else None

    def record_verification(self, command, case, revision, sha):
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO verification VALUES(?,?,?,?)", (command, case, revision, sha))
        return self.verification(command) == (case, revision, sha)
