"""What the executor's own database role may do, and nothing else.

  python -B -m services.agent_executor_runtime.database_role

prints the statements that make the role. It connects to nothing. The role cannot sign
in until the owner has given it a password and allowed it to.

One role serves the controller, the admissions service and the installer's enroll:
all three are root on one host and could read each other's file. No worker container
gets it. Each right below is there because a test fails without it; `readiness`
reports a role that has less, or more.

It can write the board's work, its grants and new enrollments, so whoever holds it can
also invent them, change any existing grant (what it allows, how often, until when) and
bring a revoked one back. PostgreSQL has no narrower right for the table lock that issuing
a grant takes. It cannot switch a board, activate an
installation or change its epoch, enable a disabled seat, lift a Stop, lengthen an
existing session, revive a revoked credential or qualification, change the policy, or
remove anything.
"""
import re

ROLE='minimoi_executor'
# A row lock needs UPDATE on one column. Where only the lock is needed, the column is one that a
# foreign key holds in place (installation) or a time nothing is decided by (updated_at, activated_at).
RIGHTS={
 # the board's work
 'mc_delegations':'SELECT,INSERT,UPDATE','mc_delegation_events':'SELECT,INSERT','mc_delegation_runners':'SELECT,INSERT,UPDATE',
 'mc_delegation_reservations':'SELECT,INSERT,UPDATE','mc_task_fences':'SELECT,INSERT,UPDATE','mc_task_operations':'SELECT,INSERT,UPDATE',
 # grants: issuing one locks the whole table, which PostgreSQL allows only with UPDATE on all of it
 'mc_action_grants':'SELECT,INSERT,UPDATE','mc_grant_epochs':'SELECT,INSERT','mc_action_receipts':'SELECT,UPDATE(updated_at)',
 # one enrollment: seat, session, binding, qualification, credential
 'mc_agent_seats':'SELECT,INSERT,UPDATE(installation)','mc_agent_seat_cards':'SELECT,INSERT','mc_agent_directory_requests':'SELECT,INSERT',
 'mc_runtime_sessions':'SELECT,INSERT,UPDATE(dispatch_id,generation,enrollment_revoked_at)',
 'mc_runtime_bindings':'SELECT,INSERT,UPDATE(run_id,state,updated_at)','mc_observed_qualifications':'SELECT,INSERT,UPDATE(installation)',
 'mc_runtime_enrollments':'SELECT,INSERT,UPDATE(installation)',
 # read before every step
 'mc_installations':'SELECT,UPDATE(installation)','mc_tool_policy':'SELECT,UPDATE(activated_at)','mc_scoped_controls':'SELECT',
 'mc_dispatcher_cutovers':'SELECT','mc_agent_directory_cutovers':'SELECT'}


def parts(rights):
    """{'SELECT': None, 'UPDATE': ('a','b')}: None is the whole table."""
    return {m[1]:tuple(m[2].split(',')) if m[2] else None for m in re.finditer(r'([A-Z]+)(?:\(([a-z_,]+)\))?',rights)}


def grants(rights=RIGHTS,role=ROLE):
    return [f'GRANT USAGE ON SCHEMA guild TO {role};',*(f"GRANT {text.replace(',',', ')} ON guild.{table} TO {role};" for table,text in rights.items())]


def statements():
    return '\n'.join(['BEGIN;',f'CREATE ROLE {ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 12;',
                      *grants(),'COMMIT;'])


def compare(cur,rights=RIGHTS):
    """(what this connection's role lacks, what it has beyond the list). Reads the catalogue only.

    What every role has through PUBLIC is counted only for guild itself and its tables."""
    less,more=[],[]
    cur.execute('SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls,'
                'EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid) FROM pg_roles r WHERE rolname=current_user')
    special,member=cur.fetchone();more+=[w for w,yes in (('special powers',special),('another role',member)) if yes]
    cur.execute("SELECT has_schema_privilege(oid,'USAGE'),has_schema_privilege(oid,'CREATE') FROM pg_namespace WHERE nspname='guild'")
    use,create=cur.fetchone() or (False,False)
    if not use:less.append('schema guild')
    if create:more.append('new tables in guild')
    cur.execute("""SELECT c.relname,ARRAY(SELECT p FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p
          WHERE has_table_privilege(c.oid,p)),
        ARRAY(SELECT a.attname::text FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped AND has_column_privilege(c.oid,a.attnum,'UPDATE')),
        ARRAY(SELECT p FROM unnest(ARRAY['SELECT','INSERT','REFERENCES']) p WHERE has_any_column_privilege(c.oid,p))
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind IN ('r','p','v','m','f') AND n.nspname='guild' ORDER BY 1""")
    for table,whole,columns,some in cur.fetchall():
        wanted=parts(rights.get(table,''))
        less+=[f'{right} {table}' for right,only in wanted.items() if not (right in whole or only and set(only)<=set(columns))]
        extra={*whole,*some}-set(wanted);update=wanted.get('UPDATE',())
        if update is not None and set(columns)-set(update):extra.add('UPDATE')
        more+=[f'{right} {table}' for right in sorted(extra)]
    # Everything else that names this role, of any kind and in any database: owned, or granted to it.
    cur.execute("""SELECT DISTINCT CASE WHEN d.dbid NOT IN (0,b.oid) THEN 'something in another database' ELSE pg_describe_object(d.classid,d.objid,0) END
        FROM pg_shdepend d CROSS JOIN pg_database b LEFT JOIN pg_class c ON d.classid='pg_class'::regclass AND c.oid=d.objid
          LEFT JOIN pg_namespace n ON n.oid=COALESCE(c.relnamespace,CASE WHEN d.classid='pg_namespace'::regclass THEN d.objid END)
        WHERE b.datname=current_database() AND d.refclassid='pg_authid'::regclass AND d.refobjid=current_user::regrole
          AND (d.deptype='a' AND d.dbid IN (0,b.oid) AND (d.classid='pg_database'::regclass AND d.objid=b.oid AND NOT has_database_privilege(b.oid,'CREATE')
            OR n.nspname='guild' AND (c.oid IS NULL OR c.relname=ANY(%s)))) IS NOT TRUE ORDER BY 1""",(list(rights),))
    more+=[row[0] for row in cur.fetchall()]
    # The right to pass rights on, and kinds of right that only some versions know.
    cur.execute("""SELECT DISTINCT x.privilege_type||CASE WHEN x.is_grantable THEN ' to pass on' ELSE '' END||' '||c.relname FROM pg_class c
          JOIN pg_namespace n ON n.oid=c.relnamespace AND n.nspname='guild' LEFT JOIN pg_attribute a ON a.attrelid=c.oid AND a.attacl IS NOT NULL
          CROSS JOIN LATERAL (SELECT * FROM aclexplode(c.relacl) UNION ALL SELECT * FROM aclexplode(a.attacl)) x
        WHERE x.grantee=current_user::regrole AND (x.is_grantable OR x.privilege_type NOT IN ('SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER')) ORDER BY 1""")
    return less,more+[row[0] for row in cur.fetchall()]


if __name__=='__main__':print(statements())
