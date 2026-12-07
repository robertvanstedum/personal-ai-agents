"""
tests/test_no_hardcoded_db_passwords.py — issue #42.

A hardcoded "simple123" fallback password was scattered across ~17 files
(Postgres DSN defaults, direct psycopg2.connect() calls, and Neo4j's
NEO4J_AUTH) even though the real passwords were rotated off it in July
2026 — each fallback was already-dead code that just looked like a live
credential. Rather than relying on catching every future reintroduction by
code review, this test greps the tracked source tree directly so a new
hardcoded default anywhere fails CI immediately.
"""
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Files allowed to mention the string — the test that guards against a
# regression in Portuguese's db connection (asserts the string is ABSENT
# from db_conn's source, so the string appears in the assertion itself),
# this file's own docstring, and docs describing the historical rotation.
ALLOWED = {
    "tests/test_portuguese_db_and_state.py",
    "tests/test_no_hardcoded_db_passwords.py",
    "docs/DB_SCHEMA.md",
}


# Every kind of file a credential default has hidden in: code, compose, scripts,
# SQL bootstrap files and the environment templates people copy.
SCANNED = ("*.py", "*.yml", "*.yaml", "*.sh", "*.sql", "*.template", ".env.example", "*.env.example")


def test_simple123_not_hardcoded_anywhere_else():
    result = subprocess.run(
        ["git", "grep", "-l", "simple123", "--", *SCANNED],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    # git grep exits 1 when there are no matches at all -- that's a pass.
    if result.returncode not in (0, 1):
        raise RuntimeError(f"git grep failed: {result.stderr}")
    found = {line.strip() for line in result.stdout.splitlines() if line.strip()}
    unexpected = found - ALLOWED
    assert not unexpected, (
        f"Hardcoded 'simple123' fallback found outside the allow-list: {unexpected}. "
        "If this is a real new use, decide whether it belongs on the allow-list here "
        "or should read the real credential from an env var instead (issue #42)."
    )


# ── Bootstrap SQL takes its passwords from psql variables ──────────────────────
def test_init_db_requires_password_variables():
    """init_db.sql reads both passwords from -v variables and stops when either is missing."""
    sql = (REPO_ROOT / "domains/guild/db/init_db.sql").read_text()
    for name in ("minimoi_password", "robert_ro_password"):
        assert f":'{name}'" in sql, f"init_db.sql should use the psql variable {name}"
        assert f"\\if :{{?{name}}}" in sql, f"init_db.sql should stop when {name} is unset"
    assert "\\set ON_ERROR_STOP on" in sql
    assert "WITH PASSWORD '" not in sql, "a literal password is back in init_db.sql"
