"""The fixture database as the installed executor sees it: through its own role and exactly the listed rights."""
import psycopg2
from psycopg2.extensions import make_dsn
from postgres_fixture_support import DSN
from services.agent_executor_runtime.database_role import ROLE,grants,statements


def admin(sql,*args):
    conn=psycopg2.connect(DSN);conn.autocommit=True
    try:
        with conn.cursor() as cur:cur.execute(sql,args or None);return cur.fetchall() if cur.description else None
    finally:conn.close()


def executor_dsn(**change):
    """The role made again with the shipped statements, each table's rights replaceable for one test."""
    if admin('SELECT 1 FROM pg_roles WHERE rolname=%s',ROLE):admin(f'DROP OWNED BY {ROLE};DROP ROLE {ROLE}')
    admin(statements());admin(f'ALTER ROLE {ROLE} LOGIN') # the owner's own step, with a password
    for table,rights in change.items():
        admin(f'REVOKE ALL ON guild.{table} FROM {ROLE}')
        if rights:admin(grants({table:rights})[1])
    return make_dsn(DSN,user=ROLE)
