"""Native coordination v1. Use a separate authenticated connection per principal."""
from contextlib import contextmanager
from importlib.resources import files
import json

import psycopg2
from psycopg2 import sql


@contextmanager
def transaction(dsn):
    connection = psycopg2.connect(dsn, connect_timeout=5)
    try:
        with connection, connection.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout='3s'; SET LOCAL statement_timeout='10s'")
            yield cur
    finally:
        connection.close()


def install(dsn):
    """Run once with the deployment owner on an empty dedicated database."""
    with transaction(dsn) as cur:
        cur.execute(files(__package__).joinpath("schema.sql").read_text(encoding="utf8"))


def grant_route(dsn, route, installation, domain, approver, lead, coordinator, reviewer, verifier, expires):
    """Operator-only provisioning. Login roles must already exist."""
    actors = (approver, lead, coordinator, reviewer, verifier)
    with transaction(dsn) as cur:
        for actor in actors:
            cur.execute("""SELECT 1 FROM pg_catalog.pg_roles WHERE rolname::text=%s
                AND rolcanlogin AND NOT rolsuper AND NOT rolcreaterole
                AND NOT rolcreatedb AND NOT rolbypassrls AND NOT rolreplication
                AND rolname<>current_user
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m
                                WHERE m.member=pg_roles.oid)""", (actor,))
            if not cur.fetchone():
                raise ValueError("Expected a dedicated unprivileged login")
            cur.execute(sql.SQL("GRANT USAGE ON SCHEMA coordination TO {}").format(sql.Identifier(actor)))
            cur.execute(sql.SQL("""GRANT EXECUTE ON FUNCTION
                coordination.apply_v1(uuid,uuid,bigint,text,jsonb),
                coordination.read_v1(uuid), coordination.inbox_v1(uuid) TO {}""")
                .format(sql.Identifier(actor)))
        cur.execute("""INSERT INTO coordination.route
            (id,installation,domain,approver,lead,coordinator,reviewer,verifier,expires)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (str(route), installation, domain, *actors, expires))


def revoke_route(dsn, route):
    with transaction(dsn) as cur:
        cur.execute("""UPDATE coordination.route SET revoked=clock_timestamp()
            WHERE id=%s AND revoked IS NULL""", (str(route),))
        return cur.rowcount == 1


class Client:
    """No caller-supplied actor. Reuse the command ID on uncertain replies."""

    def __init__(self, dsn):
        self._dsn = dsn

    def apply(self, work, command, revision, action, **body):
        with transaction(self._dsn) as cur:
            cur.execute("SELECT coordination.apply_v1(%s,%s,%s,%s,%s)",
                        (str(work), str(command), revision, action, json.dumps(body)))
            return cur.fetchone()[0]

    def read(self, work):
        with transaction(self._dsn) as cur:
            cur.execute("SELECT coordination.read_v1(%s)", (str(work),))
            return cur.fetchone()[0]

    def inbox(self, after=None):
        with transaction(self._dsn) as cur:
            cur.execute("SELECT * FROM coordination.inbox_v1(%s)", (str(after) if after else None,))
            return [dict(zip([f.name for f in cur.description], row)) for row in cur]
