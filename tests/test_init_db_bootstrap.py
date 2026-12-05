"""domains/guild/db/init_db.sql against a real, throwaway PostgreSQL cluster (issue #42, Codex's #792 review).

The documented command passes shell variables (`-v minimoi_password="$MINIMOI_PASSWORD"`). An unset shell variable
reaches psql as a defined but EMPTY value, and PostgreSQL treats an empty password as NULL, so a role would be created
that cannot log in by password while the bootstrap reports success. The script must refuse a missing value and an
empty (or blank) value alike, before any schema or role exists, and still bootstrap with real values, whether they
come as psql variables or from the environment (MINIMOI_PASSWORD, ROBERT_RO_PASSWORD; no command line shows them).

Runs only where the PostgreSQL server binaries (initdb, pg_ctl) are found; skipped elsewhere. The cluster lives in a
temporary folder, listens on a Unix socket only (in a short /tmp folder), and is stopped and deleted afterwards. Passwords here are synthetic.
"""
from __future__ import annotations

import glob
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "domains" / "guild" / "db" / "init_db.sql"


def _binary(name):
    found = shutil.which(name)
    if found:
        return found
    for pattern in ("/opt/homebrew/opt/postgresql@*/bin/", "/usr/local/opt/postgresql@*/bin/", "/usr/lib/postgresql/*/bin/"):
        hits = sorted(glob.glob(pattern + name))
        if hits:
            return hits[-1]
    return None


INITDB, PG_CTL = _binary("initdb"), _binary("pg_ctl")
PSQL = _binary("psql")
pytestmark = pytest.mark.skipif(not (INITDB and PG_CTL and PSQL), reason="PostgreSQL server binaries not installed")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def cluster(tmp_path):
    data = tmp_path / "data"
    sock = Path(tempfile.mkdtemp(prefix="pgi-", dir="/tmp"))   # a Unix socket path must stay under 104 bytes (macOS)
    port = str(_free_port())
    env = dict(os.environ, LC_ALL="C", LANG="C")     # the server refuses to start without a valid locale (macOS)
    base = [PSQL, "-X", "-h", str(sock), "-p", port, "-U", "postgres"]

    def sql(query, db="personal_agents"):
        out = subprocess.run(base + ["-d", db, "-Atqc", query], check=True, capture_output=True, text=True)
        return out.stdout.strip()

    def bootstrap(environ=None, **variables):
        args = base + ["-d", "personal_agents", "-q"]
        for name, value in variables.items():
            args += ["-v", f"{name}={value}"]
        run_env = {k: v for k, v in os.environ.items() if k not in ("MINIMOI_PASSWORD", "ROBERT_RO_PASSWORD")}
        run_env.update(environ or {})
        return subprocess.run(args, input=SCRIPT.read_text(), capture_output=True, text=True, env=run_env)

    try:
        subprocess.run([INITDB, "-D", str(data), "-U", "postgres", "--auth=trust", "-E", "UTF8", "--locale=C"],
                       check=True, capture_output=True, env=env)
        subprocess.run([PG_CTL, "-D", str(data), "-l", str(tmp_path / "log"), "-w", "start",
                        "-o", f"-k {sock} -p {port} -c listen_addresses=''"], check=True, capture_output=True, env=env)
        subprocess.run(base + ["-d", "postgres", "-qc", "CREATE DATABASE personal_agents"], check=True, capture_output=True)
        sql("CREATE SCHEMA research")              # the Curator's schema exists before this script runs
        yield sql, bootstrap
    finally:
        if data.exists():
            subprocess.run([PG_CTL, "-D", str(data), "-m", "immediate", "stop"], capture_output=True, env=env)
        shutil.rmtree(sock, ignore_errors=True)


def _state(sql):
    schemas = sql("SELECT string_agg(nspname, ',' ORDER BY nspname) FROM pg_namespace WHERE nspname IN ('guild','jobs')")
    roles = sql("SELECT string_agg(rolname, ',' ORDER BY rolname) FROM pg_roles WHERE rolname IN ('minimoi','robert_ro')")
    return schemas, roles


@pytest.mark.parametrize("variables, word", [
    ({"robert_ro_password": "ro-synthetic-1"}, "minimoi_password"),                       # missing
    ({"minimoi_password": "app-synthetic-1"}, "robert_ro_password"),                      # missing
    ({"minimoi_password": "", "robert_ro_password": "ro-synthetic-1"}, "minimoi_password"),   # empty, as from $UNSET
    ({"minimoi_password": "app-synthetic-1", "robert_ro_password": ""}, "robert_ro_password"),
    ({"minimoi_password": "   ", "robert_ro_password": "ro-synthetic-1"}, "minimoi_password"),  # blank
    ({}, "minimoi_password"),
])
def test_a_missing_or_empty_password_stops_before_any_schema_or_role(cluster, variables, word):
    sql, bootstrap = cluster
    done = bootstrap(**variables)
    assert done.returncode != 0
    assert word in done.stderr + done.stdout
    assert _state(sql) == ("", "")                 # nothing was created
    assert "init_db.sql complete" not in done.stdout


def test_real_values_bootstrap_both_roles_with_working_passwords(cluster):
    sql, bootstrap = cluster
    done = bootstrap(minimoi_password="app-synthetic-1", robert_ro_password="ro-synthetic-1")
    assert done.returncode == 0, done.stderr
    assert "init_db.sql complete" in done.stdout
    assert _state(sql) == ("guild,jobs", "minimoi,robert_ro")
    # Both roles carry a password (not NULL), so they can log in by password.
    assert sql("SELECT count(*) FROM pg_authid WHERE rolname IN ('minimoi','robert_ro') AND rolpassword IS NOT NULL") == "2"
    again = bootstrap(minimoi_password="app-synthetic-1", robert_ro_password="ro-synthetic-1")
    assert again.returncode == 0, again.stderr      # safe to re-run, as the header says


def test_the_environment_supplies_the_passwords_so_no_command_line_shows_them(cluster):
    sql, bootstrap = cluster
    done = bootstrap(environ={"MINIMOI_PASSWORD": "app-synthetic-2", "ROBERT_RO_PASSWORD": "ro-synthetic-2"})
    assert done.returncode == 0, done.stderr
    assert _state(sql) == ("guild,jobs", "minimoi,robert_ro")
    assert sql("SELECT count(*) FROM pg_authid WHERE rolname IN ('minimoi','robert_ro') AND rolpassword IS NOT NULL") == "2"


@pytest.mark.parametrize("environ, word", [
    ({"MINIMOI_PASSWORD": "", "ROBERT_RO_PASSWORD": "ro-synthetic-2"}, "minimoi_password"),   # exported but empty
    ({"MINIMOI_PASSWORD": "app-synthetic-2"}, "robert_ro_password"),                         # not exported
])
def test_an_empty_or_absent_environment_value_stops_too(cluster, environ, word):
    sql, bootstrap = cluster
    done = bootstrap(environ=environ)
    assert done.returncode != 0 and word in done.stderr + done.stdout
    assert _state(sql) == ("", "")


def test_a_psql_variable_wins_over_the_environment(cluster):
    sql, bootstrap = cluster
    done = bootstrap(environ={"MINIMOI_PASSWORD": "", "ROBERT_RO_PASSWORD": ""},
                     minimoi_password="app-synthetic-3", robert_ro_password="ro-synthetic-3")
    assert done.returncode == 0, done.stderr
    assert _state(sql) == ("guild,jobs", "minimoi,robert_ro")
