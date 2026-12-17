"""Work threads (Spec 60, annex 60A): the client for work_threads.*, and the operator's install and grant."""
from importlib.resources import files
import json

import psycopg2
from psycopg2 import sql

from . import transaction

CALLS = (
    "open_v1(text,text,uuid,text,text,text,text,text,text)",
    "post_v1(text,uuid,text,uuid,text,text,text,bigint,text[])",
    "member_v1(text,uuid,text,uuid,text,text)",
    "read_v1(text,uuid,text,bigint,integer)",
    "find_v1(text,text,text,text)",
    "pending_v1(text,text)",
)


class Refused(Exception):
    """A refusal the database made on purpose: ``code`` is one of forbidden, not_found, closed, key_conflict, answered,
    invalid, not_enabled."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def install(dsn):
    """Run once with the deployment owner. Leaves an existing installation as it is."""
    with transaction(dsn) as cur:
        cur.execute("SELECT to_regnamespace('work_threads') IS NOT NULL")
        if cur.fetchone()[0]:
            return False
        cur.execute(files(__package__).joinpath("threads.sql").read_text(encoding="utf8"))
        return True


def grant(dsn, installation, login, participants):
    """Operator-only. ``participants`` is {participant: 'person'|'agent'|'program'}. The login must already exist."""
    with transaction(dsn) as cur:
        cur.execute("""SELECT 1 FROM pg_catalog.pg_roles WHERE rolname::text=%s AND rolcanlogin AND NOT rolsuper
            AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls""", (login,))
        if not cur.fetchone():
            raise ValueError("Expected an unprivileged login")
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA work_threads TO {}").format(sql.Identifier(login)))
        for call in CALLS:
            cur.execute(sql.SQL("GRANT EXECUTE ON FUNCTION work_threads." + call + " TO {}").format(sql.Identifier(login)))
        for participant, kind in participants.items():
            cur.execute("""INSERT INTO work_threads.acts_for (installation,login,participant,kind) VALUES (%s,%s,%s,%s)
                ON CONFLICT (installation,login,participant) DO NOTHING""", (installation, login, participant, kind))


class Threads:
    """One authenticated connection per call. Reuse the command ID on an uncertain reply."""

    def __init__(self, dsn, installation):
        self._dsn, self.installation = dsn, installation

    def _call(self, query, args):
        try:
            with transaction(self._dsn) as cur:
                cur.execute(query, args)
                return cur.fetchone()[0]
        except psycopg2.Error as exc:
            message = (exc.diag.message_primary or "")
            if message.startswith("work_threads:"):
                raise Refused(message.split(":", 1)[1]) from None
            raise

    def open(self, actor, command, source_kind, source_key, title, body, lead, domain="platform"):
        return self._call("SELECT work_threads.open_v1(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, actor, str(command), source_kind, source_key, title, domain, lead, body))

    def post(self, work, actor, command, kind, body, target=None, reply_no=None):
        return self._call("SELECT work_threads.post_v1(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), kind, body, target, reply_no, None))

    def member(self, work, actor, command, op, participant):
        return self._call("SELECT work_threads.member_v1(%s,%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, str(command), op, participant))

    def read(self, work, actor, after=0, limit=100):
        return self._call("SELECT work_threads.read_v1(%s,%s,%s,%s,%s)",
                          (self.installation, str(work), actor, after, limit))

    def find(self, actor, source_kind, source_key):
        return self._call("SELECT work_threads.find_v1(%s,%s,%s,%s)",
                          (self.installation, actor, source_kind, source_key))

    def pending(self, actor):
        found = self._call("SELECT work_threads.pending_v1(%s,%s)", (self.installation, actor))
        return json.loads(found) if isinstance(found, str) else found
