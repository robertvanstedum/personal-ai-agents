"""Part 3b of the door: staging is a served environment on the partner-to-tutor path."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.minimoi_actions.context import (
    ACTION_ENVIRONMENTS,
    ActionContext,
    ActionContractError,
    served_action_environment,
)
from core.minimoi_actions.grants import GrantDefinition
from core.minimoi_actions.receipts import _scope
from domains.cos.binding import COS_BINDING_ENVIRONMENTS, BindingStore
from minimoi_portal.guild_ui import mc_tools_wiring as wiring

REPO = Path(__file__).resolve().parents[1]
NOW = datetime.now(timezone.utc) + timedelta(minutes=10)
OWNER = 'robert'
CONV = 'c-door-3b'
NOTE = 'note-door-3b'
INSTANCE = 'c' * 32
EPOCH = '00000000-0000-4000-8000-0000000000e3'
USER = 'guild-mc:' + hashlib.sha256(f'guild:{OWNER}:{CONV}'.encode()).hexdigest()[:32]
ON = {
    'MINIMOI_MC_TOOLS': '1',
    'MINIMOI_MC_TOOLS_ENV': 'dev',
    'MINIMOI_MC_TOOLS_PRINCIPAL': 'robert',
    'MINIMOI_MC_TURN_LEDGER': '1',
    'MINIMOI_MC_TOOLS_TOKEN_SHA256': 'a' * 64,
}

MIGRATIONS = (
    'minimoi_portal/guild_ui/sql/007_mc_turn_ledger.sql',
    'core/minimoi_actions/sql/004_action_receipts.sql',
    'core/minimoi_actions/sql/005_action_grants.sql',
    'core/mc_domain_actions/sql/001_guest_action_evidence.sql',
    'core/mc_domain_actions/sql/002_guest_proposals.sql',
    'core/mc_tools/sql/001_tool_turns.sql',
    'core/mc_tools/sql/002_tool_run_binding.sql',
    'core/mc_tools/sql/003_offer_display_and_clocks.sql',
    'core/mc_tools/sql/004_tool_turn_revocation.sql',
    'core/mc_tools/sql/005_tool_runtime_instance.sql',
    'core/mc_tools/sql/006_tool_policy.sql',
    'core/mc_tools/sql/007_admission_outcome.sql',
    'core/mc_tools/sql/008_handoffs.sql',
    'core/mc_tools/sql/009_turn_revocations.sql',
    'core/mc_tools/sql/010_runtime_instance_history.sql',
    'core/mc_tools/sql/011_portal_epoch.sql',
    'core/mc_tools/sql/022_pre_admission_refusals.sql',
    'core/mc_tools/sql/025_staging_environment.sql',
    'core/minimoi_actions/sql/013_staging_environment.sql',
)


def context(environment='staging', grant_id=None):
    grants = () if grant_id is None else (grant_id,)
    return ActionContext(
        OWNER, 'mc', environment, CONV, 'turn-1', 'dispatch-1', 1, NOW,
        'policy', 'role', 'recorded', 'budget', grants,
    )


def test_python_path_serves_staging_and_refuses_lab():
    assert served_action_environment('staging')
    assert served_action_environment('dev')
    assert served_action_environment('prod')
    assert not served_action_environment('lab')
    assert not served_action_environment('production')
    assert ACTION_ENVIRONMENTS == COS_BINDING_ENVIRONMENTS
    context('staging')
    context('dev')
    context('prod')
    with pytest.raises(ActionContractError, match='context_environment_invalid'):
        context('lab')
    with pytest.raises(ActionContractError, match='context_environment_invalid'):
        context('production')
    GrantDefinition(
        str(uuid.uuid4()), OWNER, 'staging', CONV, ('turn-1',), ('mc',), 'policy',
        'work.artifact.save', 1, ('a' * 64,), 1, NOW,
    )
    with pytest.raises(ActionContractError, match='grant_definition_invalid|grant_scope_invalid'):
        GrantDefinition(
            str(uuid.uuid4()), OWNER, 'lab', CONV, ('turn-1',), ('mc',), 'policy',
            'work.artifact.save', 1, ('a' * 64,), 1, NOW,
        )
    _scope(OWNER, 'staging', str(uuid.uuid4()))
    with pytest.raises(ActionContractError, match='receipt_scope_invalid'):
        _scope(OWNER, 'lab', str(uuid.uuid4()))


def test_portal_wiring_serves_staging_and_keeps_host_value_separate(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused')
    assert wiring.settings(dict(ON, MINIMOI_MC_TOOLS_ENV='staging'))['environment'] == 'staging'
    assert wiring.settings(dict(ON, MINIMOI_MC_TOOLS_ENV='dev'))['environment'] == 'dev'
    assert wiring.settings(dict(ON, MINIMOI_MC_TOOLS_ENV='lab')) is None
    assert wiring.settings(dict(ON, MINIMOI_MC_TOOLS_ENV='production')) is None


def test_cos_binding_store_serves_staging_and_refuses_lab(tmp_path):
    staging = BindingStore(tmp_path / 'staging' / 'b.sqlite3', 'staging')
    assert staging.environment == 'staging'
    staging.start_epoch('epoch-1')
    assert staging.register_instance(INSTANCE)
    assert staging.record(
        't1', principal=OWNER, origin='owner', scope='owner', audience='owner',
        agent_entry='cos-agent-a', session_user='cos-confer:' + '0' * 32, lifetime_s=600,
        owner_request_id='req-t1', supersession_key='staging:owner',
    )
    BindingStore(tmp_path / 'dev' / 'b.sqlite3', 'dev')
    BindingStore(tmp_path / 'prod' / 'b.sqlite3', 'prod')
    with pytest.raises(ValueError, match='listed name this store serves'):
        BindingStore(tmp_path / 'lab' / 'b.sqlite3', 'lab')
    with pytest.raises(ValueError, match='listed name this store serves'):
        BindingStore(tmp_path / 'production' / 'b.sqlite3', 'production')


def test_historical_migrations_still_name_only_dev_and_prod():
    historic = (
        REPO / 'core/mc_tools/sql/001_tool_turns.sql',
        REPO / 'core/mc_tools/sql/005_tool_runtime_instance.sql',
        REPO / 'core/mc_tools/sql/006_tool_policy.sql',
        REPO / 'core/mc_tools/sql/010_runtime_instance_history.sql',
        REPO / 'core/mc_tools/sql/011_portal_epoch.sql',
        REPO / 'core/mc_tools/sql/022_pre_admission_refusals.sql',
        REPO / 'core/minimoi_actions/sql/004_action_receipts.sql',
        REPO / 'core/minimoi_actions/sql/005_action_grants.sql',
        REPO / 'minimoi_portal/guild_ui/sql/008_board_operations.sql',
    )
    for path in historic:
        text = path.read_text()
        assert "IN ('dev', 'prod')" in text or "IN ('dev','prod')" in text, path
        assert 'staging' not in text
    added = (
        REPO / 'core/mc_tools/sql/025_staging_environment.sql',
        REPO / 'core/minimoi_actions/sql/013_staging_environment.sql',
    )
    for path in added:
        assert "IN ('dev', 'staging', 'prod')" in path.read_text()
        assert 'board_operations' not in path.read_text()


def _pg_bindir() -> Path | None:
    pg_config = shutil.which('pg_config')
    if not pg_config:
        return None
    bindir = Path(subprocess.check_output([pg_config, '--bindir'], text=True).strip())
    if not (bindir / 'initdb').is_file() or not (bindir / 'pg_ctl').is_file():
        return None
    return bindir


@pytest.fixture(scope='module')
def pg():
    """A throwaway local cluster. Never an application database."""
    import psycopg2

    bindir = _pg_bindir()
    if bindir is None:
        pytest.skip('local PostgreSQL is not installed')
    # A short folder: a socket path has a small length limit, and macOS's own temporary folder is too long.
    short = '/private/tmp' if Path('/private/tmp').is_dir() else None
    root = Path(tempfile.mkdtemp(prefix='door3b.', dir=short))
    data, sock = root / 'data', root / 's'
    sock.mkdir(mode=0o700)
    env = {**os.environ, 'TZ': 'UTC'}
    subprocess.check_call(
        [str(bindir / 'initdb'), '-D', str(data), '-U', 'mc_fixture',
         '--auth-local=trust', '--auth-host=reject', '--no-locale', '--encoding=UTF8'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
    )
    subprocess.check_call(
        [str(bindir / 'pg_ctl'), '-D', str(data), '-l', str(root / 'log'),
         '-o', f"-k {sock} -c listen_addresses='' -c max_connections=20", '-w', 'start'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
    )
    subprocess.check_call(
        [str(bindir / 'createdb'), '-h', str(sock), '-U', 'mc_fixture', 'mc12_test_door3b'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
    )
    dsn = f'host={sock} user=mc_fixture dbname=mc12_test_door3b'
    try:
        conn = psycopg2.connect(dsn, connect_timeout=3)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute('CREATE SCHEMA IF NOT EXISTS guild')
            for migration in MIGRATIONS:
                cur.execute((REPO / migration).read_text())
            cur.execute((REPO / 'core/mc_tools/sql/025_staging_environment.sql').read_text())
        conn.close()
        yield dsn
    finally:
        subprocess.call(
            [str(bindir / 'pg_ctl'), '-D', str(data), 'stop', '-m', 'fast'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize("table,script", [
    ("mc_tool_runtime", "core/mc_tools/sql/025_staging_environment.sql"),
    ("mc_action_grants", "core/minimoi_actions/sql/013_staging_environment.sql"),
])
@pytest.mark.parametrize("predicate", [
    "environment IN ('dev', 'staging', 'prod', 'sandbox')",
    "environment IN ('dev', 'staging', 'prod') OR environment = 'sandbox'",
    "environment IN ('dev', 'staging', 'prod') AND environment <> 'prod'",
    "environment NOT IN ('dev', 'prod')",
])
def test_unknown_same_column_rule_survives(pg, table, script, predicate):
    """INIT-2026-0037 3b. Unknown single-column checks must abort without changing the original."""
    import psycopg2
    conn = psycopg2.connect(pg)
    conn.autocommit = True
    key = table + "_environment_check"
    sql = (REPO / script).read_text()
    with conn.cursor() as cur:
        cur.execute(f"ALTER TABLE guild.{table} DROP CONSTRAINT {key}, ADD CONSTRAINT {key} CHECK ({predicate})")
        lookup = "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname=%s AND conrelid=%s::regclass"
        args = (key, "guild." + table)
        cur.execute(lookup, args)
        original = cur.fetchone()
        try:
            with pytest.raises(psycopg2.errors.RaiseException, match="unexpected target definition"):
                cur.execute(sql)
            cur.execute("ROLLBACK")
            cur.execute(lookup, args)
            assert cur.fetchone() == original
        finally:
            cur.execute("ROLLBACK")
            cur.execute(f"ALTER TABLE guild.{table} DROP CONSTRAINT {key}, ADD CONSTRAINT {key} CHECK (environment IN ('dev','staging','prod'))")
    conn.close()


def test_disposable_postgres_runtime_binding_grant_receipt_and_evidence(pg):
    import psycopg2
    from psycopg2 import errors

    from core.mc_tools import binding, effects
    from core.mc_tools.binding import TurnBinding

    conn = psycopg2.connect(pg, connect_timeout=3)
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO guild.mc_tool_runtime (environment, instance_id) VALUES ('lab', %s)",
                (INSTANCE,),
            )
        pytest.fail('lab must be refused by the runtime check')
    except errors.CheckViolation:
        conn.rollback()

    asserted = binding.register_instance(conn, environment='staging', instance_id=INSTANCE)
    assert asserted is True
    binding.start_portal_epoch(conn, environment='staging', epoch=EPOCH)
    conn.commit()

    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO guild.mc_turn_ledger (
                principal, conversation_id, note_request_id, turn_request_id,
                kind, state, claim_token, claim_generation, lease_until)
               VALUES (%s,%s,%s,%s,'typed','claimed','tok',1, now() + interval '120 seconds')
               RETURNING id, lease_until""",
            (OWNER, CONV, NOTE, 'turn-' + NOTE),
        )
        ledger_id, lease_until = cur.fetchone()
    recorded = binding.record(
        conn, ledger_id=ledger_id, claim_generation=1, principal=OWNER,
        conversation_id=CONV, note_request_id=NOTE, session_user=USER,
        runtime_agent='mc-agent', environment='staging', portal_epoch=EPOCH,
    )
    assert recorded is True
    conn.commit()

    if lease_until.tzinfo is None:
        lease_until = lease_until.replace(tzinfo=timezone.utc)
    turn = TurnBinding(
        OWNER, 'staging', CONV, NOTE, ledger_id, 1, lease_until, 'mc-tools-v1',
    )
    req = effects.request('work.artifact.save', {'path': 'synthetic.txt', 'text': 'hallo'})
    operation_id = str(uuid.uuid4())
    effect = effects.begin_standing_effect(conn, turn, req, operation_id=operation_id, worker='door3b')
    receipt = effect.finish(conn, 'artifact', {'ok': True}, verified=True)
    conn.commit()
    assert receipt['state'] == 'verified'
    assert str(receipt['operation_id']) == operation_id

    with conn.cursor() as cur:
        cur.execute(
            'SELECT environment FROM guild.mc_tool_runtime WHERE environment=%s', ('staging',),
        )
        assert cur.fetchone()[0] == 'staging'
        cur.execute(
            'SELECT environment FROM guild.mc_action_grants WHERE environment=%s', ('staging',),
        )
        assert cur.fetchone()[0] == 'staging'
        cur.execute(
            'SELECT environment FROM guild.mc_action_receipts WHERE environment=%s', ('staging',),
        )
        assert cur.fetchone()[0] == 'staging'
        cur.execute(
            'SELECT environment FROM guild.mc_tool_evidence WHERE environment=%s', ('staging',),
        )
        assert cur.fetchone()[0] == 'staging'
        cur.execute(
            """INSERT INTO guild.mc_action_grants (
                grant_id, principal_id, environment, definition, definition_digest,
                expires_at, max_operations)
               VALUES (%s,%s,'dev','{}',%s, now() + interval '10 minutes', 1)""",
            (str(uuid.uuid4()), OWNER, 'b' * 64),
        )
        cur.execute('SELECT environment FROM guild.mc_action_grants ORDER BY environment')
        envs = [row[0] for row in cur.fetchall()]
        assert 'dev' in envs and 'staging' in envs
        cur.execute(
            """INSERT INTO guild.mc_tool_refusals (
                refusal_id, principal, environment, tool, code)
               VALUES (%s,%s,'staging','minimoi_save','not_bound')""",
            (str(uuid.uuid4()), OWNER),
        )
    conn.commit()
    conn.close()


def test_extra_environment_checks_survive_two_runs_and_unexpected_definitions_stop(pg):
    import psycopg2
    from psycopg2 import errors

    conn = psycopg2.connect(pg, connect_timeout=3)
    conn.autocommit = True
    sql_025 = (REPO / 'core/mc_tools/sql/025_staging_environment.sql').read_text()
    sql_013 = (REPO / 'core/minimoi_actions/sql/013_staging_environment.sql').read_text()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """ALTER TABLE guild.mc_tool_runtime
                     ADD CONSTRAINT mc_tool_runtime_env_instance_pair
                     CHECK (char_length(environment) > 0 AND instance_id IS NOT NULL)"""
            )
            cur.execute(
                """ALTER TABLE guild.mc_action_grants
                     ADD CONSTRAINT mc_action_grants_env_principal_pair
                     CHECK (char_length(environment) > 0 AND char_length(principal_id) > 0)"""
            )
            cur.execute(sql_025)
            cur.execute(sql_025)
            cur.execute(sql_013)
            cur.execute(sql_013)
            cur.execute(
                """SELECT conname FROM pg_constraint
                   WHERE conrelid = 'guild.mc_tool_runtime'::regclass
                     AND conname = 'mc_tool_runtime_env_instance_pair'"""
            )
            assert cur.fetchone() is not None
            cur.execute(
                """SELECT conname FROM pg_constraint
                   WHERE conrelid = 'guild.mc_action_grants'::regclass
                     AND conname = 'mc_action_grants_env_principal_pair'"""
            )
            assert cur.fetchone() is not None
            cur.execute(
                """SELECT environment FROM guild.mc_tool_runtime WHERE environment='staging'"""
            )
            assert cur.fetchone()[0] == 'staging'
            cur.execute(
                """INSERT INTO guild.mc_tool_conversation_taint
                     (principal_id, environment, conversation_id)
                   VALUES (%s, 'staging', %s)""",
                (OWNER, CONV),
            )
            cur.execute(
                """INSERT INTO guild.mc_handoffs
                     (transfer_id, digest, principal_id, environment, source, approval)
                   VALUES (%s, %s, %s, 'staging', '{}'::jsonb, '{}'::jsonb)""",
                (str(uuid.uuid4()), 'a' * 64, OWNER),
            )
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO guild.mc_tool_conversation_taint
                         (principal_id, environment, conversation_id)
                       VALUES (%s, 'lab', %s)""",
                    (OWNER, CONV + '-lab'),
                )
            pytest.fail('lab must be refused on taint')
        except errors.CheckViolation:
            pass
        with conn.cursor() as cur:
            cur.execute(
                """ALTER TABLE guild.mc_tool_runtime
                     DROP CONSTRAINT mc_tool_runtime_environment_check"""
            )
            cur.execute(
                """ALTER TABLE guild.mc_tool_runtime
                     ADD CONSTRAINT mc_tool_runtime_environment_check
                     CHECK (environment IN ('dev', 'staging', 'prod') AND instance_id IS NOT NULL)"""
            )
        try:
            with conn.cursor() as cur:
                cur.execute(sql_025)
            pytest.fail('an unexpected membership definition must stop the migration')
        except Exception as error:
            assert 'unexpected target definition' in str(error)
    finally:
        conn.close()


def test_handoff_python_serves_staging_and_refuses_lab():
    from core.mc_tools.handoffs import HandoffRefused, canonical

    text = 'please look at the German save'
    body = {
        'transfer_id': str(uuid.uuid4()),
        'principal': OWNER,
        'environment': 'staging',
        'source': {
            'agent': 'cos',
            'conversation_id': CONV,
            'request_note_id': NOTE,
            'request_text': text,
            'request_text_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
        },
        'approval': {
            'note_id': 'ok-1',
            'text': 'yes',
            'at': NOW.isoformat(),
        },
        'summary': 'German save',
    }
    canonical(body)
    body['environment'] = 'lab'
    with pytest.raises(HandoffRefused):
        canonical(body)


def test_board_installation_standing_and_guest_stay_off_staging():
    off = (
        REPO / 'minimoi_portal/guild_ui/sql/008_board_operations.sql',
        REPO / 'core/minimoi_actions/sql/007_installation_authority.sql',
        REPO / 'core/minimoi_actions/sql/002_standing_ingress.sql',
        REPO / 'core/minimoi_actions/sql/003_standing_control.sql',
        REPO / 'core/mc_delegation_dispatcher/sql/001_delegations.sql',
        REPO / 'core/mc_domain_actions/sql/001_guest_action_evidence.sql',
        REPO / 'core/mc_domain_actions/sql/002_guest_proposals.sql',
    )
    for path in off:
        text = path.read_text()
        assert 'staging' not in text
        assert "IN ('dev', 'prod')" in text or "IN ('dev','prod')" in text
    migrate = (REPO / 'scripts/operations/mc_prod_db_migrate.sh').read_text()
    assert 'core/mc_tools/sql/025_staging_environment.sql' in migrate
    assert 'core/minimoi_actions/sql/013_staging_environment.sql' in migrate
