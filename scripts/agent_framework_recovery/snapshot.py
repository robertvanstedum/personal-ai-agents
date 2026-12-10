"""Offline synthetic qualification helpers, not a live backup/restore operator."""
from contextlib import contextmanager
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import time

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import parse_dsn

MIGRATIONS = (
    'core/mc_delegation_dispatcher/sql/001_delegations.sql',
    'core/mc_delegation_dispatcher/sql/002_host_runtime_v2.sql',
    'core/minimoi_actions/sql/004_action_receipts.sql',
    'core/minimoi_actions/sql/005_action_grants.sql',
    'core/mc_delegation_dispatcher/sql/003_task_fences.sql',
    'services/agent_coordinator/sql/001_duty_leases.sql',
    'core/minimoi_actions/sql/007_installation_authority.sql',
    'core/minimoi_actions/sql/008_runtime_enrollment.sql',
)


def connect(dsn):
    config = parse_dsn(dsn)
    host = Path(config.get('host', ''))
    allowed_databases = ('mm_recovery_source','mm_recovery_restored','mm_recovery_fresh',
                         'mm_recovery_barrier','mm_recovery_barrier_restore')
    if (set(config) != {'host','user','dbname'} or config['user'] != 'recovery_fixture'
            or config['dbname'] not in allowed_databases
            or not re.fullmatch(r'/private/tmp/mm-recovery-[a-z0-9_-]+/(source|restore)-socket', str(host))
            or any(key.startswith('PG') for key in os.environ)):
        raise ValueError('only private disposable recovery DSNs accepted')
    try:
        if host.resolve(strict=True) != host or not host.is_dir():
            raise ValueError('noncanonical fixture socket')
        for path in (host.parent, host):
            st = path.stat()
            if path.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ValueError('nonprivate fixture socket')
    except OSError as exc:
        raise ValueError('fixture socket unavailable') from exc
    return psycopg2.connect(dsn, connect_timeout=3, options='-c statement_timeout=10000 -c lock_timeout=2000')


@contextmanager
def database(dsn):
    conn = connect(dsn)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def initialize(dsn, repo):
    with database(dsn) as conn, conn.cursor() as cur:
        cur.execute('CREATE SCHEMA IF NOT EXISTS guild')
        for name in MIGRATIONS:
            # The existing v2 migration contains its own BEGIN/COMMIT. Execute
            # unchanged; this fixture is empty and has no concurrent migration.
            cur.execute((Path(repo) / name).read_text())


def tree_manifest(root):
    root = Path(root)
    out = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('snapshot symlink refused')
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError('snapshot special file refused')
        rel = str(path.relative_to(root))
        if rel == 'journal/.lock':
            continue
        out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def verify_tree(root, expected):
    if tree_manifest(root) != expected:
        raise ValueError('snapshot tree digest mismatch')


def table_names(cur):
    cur.execute("SELECT schemaname,tablename FROM pg_tables WHERE schemaname IN ('guild','agent_coordinator') ORDER BY schemaname,tablename")
    return cur.fetchall()


def fingerprint(dsn):
    """Exact row fingerprints, including IDs, generations, timestamps and histories."""
    with database(dsn) as conn, conn.cursor() as cur:
        result = {}
        for schema, name in table_names(cur):
            cur.execute(sql.SQL('SELECT row_to_json(t)::text FROM {}.{} t ORDER BY row_to_json(t)::text').format(sql.Identifier(schema), sql.Identifier(name)))
            rows = [r[0] for r in cur.fetchall()]
            result[f'{schema}.{name}'] = {'rows': len(rows), 'sha256': hashlib.sha256('\n'.join(rows).encode()).hexdigest()}
        return result


def snapshot(journal, dsn, destination, binaries, environment, *, during_barrier=None):
    """Journal.view holds its actual flock+thread lock and finishes pending intents.

    SHARE locks exclude ordinary table DML while pg_dump takes a consistent
    snapshot. Caller must first drain cross-store operations; there is no global
    application epoch/barrier here. Timeouts fail closed, never copy unlocked.
    """
    destination = Path(destination)
    destination.mkdir(mode=0o700, exist_ok=False)
    started = time.monotonic()
    def capture():
        with database(dsn) as conn, conn.cursor() as cur:
            names = table_names(cur)
            for schema, name in names:
                cur.execute(sql.SQL('LOCK TABLE {}.{} IN SHARE MODE').format(sql.Identifier(schema), sql.Identifier(name)))
            if during_barrier:
                during_barrier()
            head_entries = journal.entries_unlocked()
            head = {'seq': head_entries[-1]['seq'], 'hash': head_entries[-1]['hash']} if head_entries else {'seq': 0, 'hash': 'sha256:'+'0'*64}
            files = tree_manifest(journal.root)
            journal_copy = destination / 'journal-store'
            journal_copy.mkdir()
            for rel in files:
                target = journal_copy / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(journal.root / rel, target)
            verify_tree(journal_copy, files)
            dump = destination / 'database.dump'
            subprocess.run([str(Path(binaries)/'pg_dump'), '--dbname', dsn, '--format=custom', '--no-owner',
                            '--no-privileges', '--schema=guild', '--schema=agent_coordinator', '--file', str(dump)],
                           env=environment, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30)
            manifest = {'schema': 'minimoi.synthetic-recovery.snapshot.v1', 'journal_head': head,
                        'journal_files': files, 'database_sha256': hashlib.sha256(dump.read_bytes()).hexdigest(),
                        'locked_tables': [f'{s}.{t}' for s,t in names], 'barrier': 'drained fixture; Journal.view + PostgreSQL SHARE table locks',
                        'capture_seconds': round(time.monotonic()-started, 6), 'roles_and_keys': 'NOT INCLUDED; synthetic local fixture only'}
            (destination/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
            return manifest
    return journal.view(capture)


def restore(backup, dsn, journal_destination, binaries, environment):
    backup = Path(backup)
    manifest = json.loads((backup/'manifest.json').read_text())
    if manifest.get('schema') != 'minimoi.synthetic-recovery.snapshot.v1':
        raise ValueError('snapshot schema mismatch')
    verify_tree(backup/'journal-store', manifest['journal_files'])
    if hashlib.sha256((backup/'database.dump').read_bytes()).hexdigest() != manifest['database_sha256']:
        raise ValueError('database backup digest mismatch')
    # Refuse even an otherwise matching fixture DSN if target is not empty.
    with database(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')")
        if cur.fetchone()[0]:
            raise ValueError('restore target is not empty')
    target = Path(journal_destination)
    if target.exists():
        raise ValueError('journal restore target must be new')
    started = time.monotonic()
    subprocess.run([str(Path(binaries)/'pg_restore'), '--dbname', dsn, '--no-owner', '--no-privileges',
                    '--single-transaction', '--exit-on-error', str(backup/'database.dump')],
                   env=environment, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30)
    shutil.copytree(backup/'journal-store', target)
    verify_tree(target, manifest['journal_files'])
    return {'restore_seconds': round(time.monotonic()-started,6), 'journal_head': manifest['journal_head']}
