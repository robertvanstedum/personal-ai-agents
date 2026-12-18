"""Opt-in staging review storage. No default installation, accounts or spending grants."""
from importlib.resources import files
from psycopg2 import sql

from . import transaction

CALLS = (
    'planning_grants(text,text)',
    'review_page(text,uuid,text,bigint)',
    'reserve_review(text,uuid,text,uuid,bigint,bigint,uuid,bigint)',
    'begin_review(text,uuid,text,uuid)',
    'release_unstarted(text,uuid,text,uuid)',
    'allow_publication(text,uuid,text,uuid,text)',
)


def _check(cur):
    cur.execute("""SELECT current_user=session_user AND
        NOT EXISTS(SELECT FROM work_threads.acts_for WHERE installation<>'staging')
        AND NOT EXISTS(SELECT FROM work_threads.work WHERE installation<>'staging')
        AND EXISTS(SELECT FROM work_threads.acts_for WHERE installation='staging')
        AND to_regprocedure('work_threads.correction_pending(text,uuid,bigint)') IS NOT NULL""")
    if not cur.fetchone()[0]:
        raise PermissionError('expected a dedicated staging thread database')


def install(dsn):
    with transaction(dsn) as cur:
        _check(cur)
        cur.execute(files(__package__).joinpath('planning_reviews.sql').read_text(encoding='utf8'))


def rollback_empty(dsn):
    """Refuse to discard grants or accounting evidence. Never cascade."""
    with transaction(dsn) as cur:
        _check(cur)
        cur.execute('LOCK TABLE work_threads.acts_for,work_threads.planning_reader,work_threads.planning_grant,work_threads.review_cost IN ACCESS EXCLUSIVE MODE')
        cur.execute('SELECT EXISTS(SELECT FROM work_threads.planning_grant UNION ALL SELECT FROM work_threads.review_cost)')
        if cur.fetchone()[0]:
            raise RuntimeError('preserve review evidence')
        cur.execute('SELECT login,actor FROM work_threads.planning_reader')
        for login, actor in cur.fetchall():
            cur.execute("SELECT count(*) FROM work_threads.acts_for WHERE login=%s", (login,))
            if cur.fetchone()[0] != 1:
                raise RuntimeError('reader authority changed')
            cur.execute("""DELETE FROM work_threads.acts_for WHERE installation='staging'
                           AND login=%s AND participant=%s AND kind='agent'""", (login,actor))
            if cur.rowcount != 1:
                raise RuntimeError('reader binding changed')
            cur.execute(sql.SQL('REVOKE USAGE ON SCHEMA work_threads FROM {}').format(sql.Identifier(login)))
        for sig in reversed(CALLS + ('record_cost(text,uuid,uuid,bigint)', 'review_receipt(text,uuid,uuid,bigint,bytea)')):
            cur.execute('DROP FUNCTION work_threads.' + sig)
        cur.execute('DROP TABLE work_threads.review_cost, work_threads.planning_grant, work_threads.planning_reader')


def grant_reader(dsn, actor, login):
    """Use a pre-provisioned dedicated login. Never assign the portal's shared login."""
    if actor not in ('mc', 'cos'):
        raise ValueError('unknown lead')
    with transaction(dsn) as cur:
        _check(cur)
        cur.execute('LOCK TABLE work_threads.acts_for IN SHARE ROW EXCLUSIVE MODE')
        cur.execute("""SELECT 1 FROM pg_catalog.pg_roles r
            WHERE rolname::text=%s AND rolname<>current_user AND rolcanlogin
              AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
              AND NOT EXISTS(SELECT FROM pg_catalog.pg_auth_members WHERE member=r.oid OR roleid=r.oid)
              AND NOT EXISTS(SELECT FROM work_threads.acts_for WHERE login=r.rolname)
              AND NOT has_schema_privilege(r.oid,'work_threads','CREATE,USAGE')
              AND NOT EXISTS(SELECT FROM pg_catalog.pg_proc p WHERE pronamespace='work_threads'::regnamespace
                             AND has_function_privilege(r.oid,p.oid,'EXECUTE'))
              AND NOT EXISTS(SELECT FROM pg_catalog.pg_class c WHERE relnamespace='work_threads'::regnamespace
                             AND relkind IN ('r','v','p','m') AND has_table_privilege(r.oid,c.oid,
                                 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'))""", (login,))
        if not cur.fetchone():
            raise PermissionError('dedicated unprivileged login required')
        cur.execute("INSERT INTO work_threads.planning_reader VALUES (%s,%s)", (login,actor))
        role = sql.Identifier(login)
        cur.execute(sql.SQL('GRANT USAGE ON SCHEMA work_threads TO {}').format(role))
        for sig in CALLS:
            cur.execute(sql.SQL('GRANT EXECUTE ON FUNCTION work_threads.' + sig + ' TO {}').format(role))
        cur.execute("INSERT INTO work_threads.acts_for VALUES ('staging',%s,%s,'agent')", (login, actor))
