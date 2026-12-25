"""scripts/operations/mm13_production/setup.py on a real PostgreSQL (specs/mm13-path2.md, section 19).

The start is the release before 1.3: its own SQL from its own commit, applied in the order of its own migration script. The
script under test talks to `docker`; a stand-in here hands those calls to a local PostgreSQL that listens on a socket only.
"Old portal" and "new portal" are the two releases' real ledger code. Skipped where PostgreSQL's programs or the old commit
are missing: a skip is not acceptance.

MM13_WRITE_EXPECTED=1 writes work_threads_expected.json from the SQL in this checkout, after a deliberate change of it.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOME = ROOT / "scripts/operations/mm13_production"
OLD = "654f5e5d4"
psycopg2 = pytest.importorskip("psycopg2")


def _bin():
    for folder in (shutil.which("initdb") and Path(shutil.which("initdb")).parent, *sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True)):
        if folder and all((folder / name).exists() for name in ("initdb", "pg_ctl", "psql", "pg_dump", "pg_restore", "createdb")):
            return folder
    return None


BIN = _bin()
HAS_OLD = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", OLD + "^{commit}"], capture_output=True).returncode == 0
pytestmark = pytest.mark.skipif(BIN is None or not HAS_OLD, reason="needs PostgreSQL's programs and the commit of the earlier release")

STAND_IN = r'''#!{python}
import json, os, shutil, subprocess, sys
S = {state!r}
BIN = {bin!r}
args = sys.argv[1:]
assert args[:2] == ["--context", "default"], args
args = args[2:]
with open(S + "/calls", "a") as f:
    f.write(json.dumps(args) + "\n")
doc = json.load(open(S + "/docker.json"))
env = dict(os.environ, LC_ALL="en_US.UTF-8", PATH=BIN + ":" + os.environ["PATH"])
def pg(sock, argv):
    os.execvpe(BIN + "/" + argv[0], [argv[0], "-h", sock] + argv[1:], env)
if args[0] == "ps":
    print("\n".join(doc["env"])); sys.exit(0)
if args[0] == "inspect":
    form, name = args[2], args[3]
    if form == "{{{{.State.Running}}}}":
        print("true" if name in doc["env"] else "false"); sys.exit(0 if name in doc["env"] else 1)
    if form == "{{{{.Config.Image}}}}":
        print("postgres:stand-in"); sys.exit(0)
    print(json.dumps(doc["env"][name])); sys.exit(0)
if args[0] == "rm":
    assert "-v" in args, "the copy's volume would stay"
    if os.path.exists(S + "/copy/d"):
        subprocess.run([BIN + "/pg_ctl", "-D", S + "/copy/d", "-m", "immediate", "-w", "stop"], env=env, capture_output=True)
        shutil.rmtree(S + "/copy")
    sys.exit(0)
if args[0] == "run":
    assert args[args.index("--network") + 1] == "none"
    os.makedirs(S + "/copy")
    for cmd in (["initdb", "-D", S + "/copy/d", "-U", "postgres", "--auth-local=trust", "--auth-host=reject", "--encoding=UTF8", "--no-locale"],
                ["pg_ctl", "-D", S + "/copy/d", "-l", S + "/copy/log", "-o", "-k " + S + "/copy -c listen_addresses='' -c fsync=off", "-w", "start"]):
        subprocess.run([BIN + "/" + cmd[0]] + cmd[1:], env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sys.exit(0)
assert args[0] == "exec", args
args = args[1:]
while args[0].startswith("-"):
    if args[0] == "-e":
        key, value = args[1].split("=", 1); env[key] = value; args = args[2:]
    else:
        args = args[1:]
name, argv = args[0], args[1:]
if name == "minimoi-portal":
    assert argv[0] == "cat"
    sys.stdout.write(open(doc["ledger"]).read()); sys.exit(0)
if argv[0] == "pg_isready":
    argv = ["pg_isready", "-U", "postgres"]
pg({{"postgres-ai-agents": S, "mm13-setup-rehearsal": S + "/copy"}}[name], argv)
'''


def _load():
    spec = importlib.util.spec_from_file_location("mm13_setup", HOME / "setup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = _load()


class Host:
    """One pretended production host: a database, a folder for /opt/minimoi and the containers' settings."""

    def __init__(self, base, old):
        self.base, self.old, self.root = base, old, base / "opt"
        self.db = "personal_agents"

    def dsn(self, user="postgres", db=None):
        return f"host={self.base} user={user} dbname={db or self.db}"

    def sql(self, query, args=None, user="postgres"):
        conn = psycopg2.connect(self.dsn(user))
        try:
            with conn, conn.cursor() as cur:
                cur.execute(query, args)
                return cur.fetchall() if cur.description else None
        finally:
            conn.close()

    def portal(self, which, env=()):
        tree = {"old": self.old, "new": ROOT}.get(which)
        doc = {"env": {"postgres-ai-agents": [], **({"minimoi-portal": [f"{k}={v}" for k, v in env]} if tree else {})},
               "ledger": str(tree / "minimoi_portal/guild_ui/mc/turn_ledger.py") if tree else ""}
        (self.base / "docker.json").write_text(json.dumps(doc))

    def run(self, *args, approved=True, code=0, script=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MM13_", "PG"))}
        env.update(PATH=f"{self.base}/bin:{env['PATH']}", PYTHONDONTWRITEBYTECODE="1", **({"MM13_SETUP_APPROVED": "1"} if approved else {}))
        done = subprocess.run([sys.executable, str(script or HOME / "setup.py"), "--root", str(self.root), *args], capture_output=True, text=True, env=env)
        assert done.returncode == code, done.stdout + done.stderr
        self.shown = getattr(self, "shown", "") + done.stdout + done.stderr
        return done.stdout + done.stderr

    def ledger(self, which, body):
        """Runs ``body`` with that release's own TurnLedger, in its own process."""
        code = textwrap.dedent("""
            import sys, uuid
            from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger
            led = TurnLedger(lambda: %r, worker="test")
            def admit(conv, note=None, who="owner", **kw):
                note = note or "note-" + uuid.uuid4().hex
                return led.admit(principal=who, conversation_id=conv, note_request_id=note, turn_request_id="turn-" + note, **kw)
            """) % self.dsn("minimoi") + textwrap.dedent(body)
        tree = self.old if which == "old" else ROOT
        return subprocess.run([sys.executable, "-B", "-c", code], cwd=tree, env={**os.environ, "PYTHONPATH": str(tree)}, capture_output=True, text=True)

    def ok(self, which, body):
        done = self.ledger(which, body)
        assert done.returncode == 0, done.stderr[-1500:]
        return done.stdout

    def schema(self, *extra):
        """The whole schema as pg_dump writes it, without what the setup keeps for its own log."""
        out = subprocess.run([BIN / "pg_dump", "-h", self.base, "-U", "postgres", "-s", "-N", "minimoi_setup", *extra, self.db],
                             capture_output=True, text=True, check=True, env={**os.environ, "LC_ALL": "en_US.UTF-8"}).stdout
        return "\n".join(line for line in out.splitlines() if not line.startswith("\\"))      # \restrict carries a random word


@pytest.fixture(scope="session")
def server():
    """A folder with a short name: a socket's path may have about 100 characters."""
    base = Path(tempfile.mkdtemp(prefix="mm13", dir="/private/tmp" if Path("/private/tmp").is_dir() else "/tmp"))
    env = {**os.environ, "LC_ALL": "en_US.UTF-8"}
    old = base / "old"
    old.mkdir()
    packed = subprocess.run(["git", "-C", str(ROOT), "archive", OLD, "minimoi_portal", "core", "domains", "utils", "scripts/operations"],
                            capture_output=True, check=True).stdout
    subprocess.run(["tar", "x", "-C", str(old)], input=packed, check=True)
    subprocess.run([BIN / "initdb", "-D", base / "d", "-U", "postgres", "--auth-local=trust", "--auth-host=reject", "--encoding=UTF8", "--no-locale"],
                   check=True, capture_output=True, env=env)
    subprocess.run([BIN / "pg_ctl", "-D", base / "d", "-l", base / "log", "-o", f"-k {base} -c listen_addresses='' -c fsync=off", "-w", "start"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    try:
        host = Host(base, old)
        host.db = "postgres"
        for role in ("minimoi", "a_reader", "minimoi_agent"):
            host.sql(f"CREATE ROLE {role} LOGIN")
        _database(base, "before")
        host.db = "before"
        host.sql("CREATE EXTENSION pg_trgm")
        for schema in ("guild", "auth", "media"):
            host.sql(f"CREATE SCHEMA {schema} AUTHORIZATION minimoi")
        script = (old / "scripts/operations/mc_prod_db_migrate.sh").read_text()
        listed = [f for group in re.findall(r"(?ms)^(?:HOST_RUNTIME_)?MIGRATIONS=\((.*?)^\)", script) for f in re.findall(r"^\s+(\S+\.sql)", group, re.M)]
        assert len(listed) > 35
        for rel in ["minimoi_portal/guild_ui/sql/001_floor_b1.sql", *listed, "minimoi_portal/guild_ui/sql/010_floor_messages_search.sql"]:
            text = re.sub(r"(?m)^\s*CREATE SCHEMA IF NOT EXISTS \w+;", "", (old / rel).read_text())
            _file(host, text)
        folder = base / "bin"
        folder.mkdir()
        (folder / "docker").write_text(STAND_IN.format(python=sys.executable, state=str(base), bin=str(BIN)))
        (folder / "docker").chmod(0o755)
        yield base, old
    finally:
        subprocess.run([str(base / "bin/docker"), "--context", "default", "rm", "-f", "-v", "x"], capture_output=True)
        subprocess.run([BIN / "pg_ctl", "-D", base / "d", "-m", "immediate", "-w", "stop"], capture_output=True, env=env)
        if base.name.startswith("mm13"):
            shutil.rmtree(base, ignore_errors=True)


def _file(host, text):
    """As psql runs a file: it carries its own BEGIN and COMMIT."""
    done = subprocess.run([BIN / "psql", "-h", host.base, "-U", "minimoi", "-d", host.db, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-f", "-"],
                          input=text, text=True, capture_output=True, env={**os.environ, "LC_ALL": "en_US.UTF-8"})
    assert done.returncode == 0, done.stderr


def _database(base, name, template="template1"):
    conn = psycopg2.connect(f"host={base} user=postgres dbname=postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {name}")
        cur.execute(f"CREATE DATABASE {name} TEMPLATE {template}")
    conn.close()


ENV = ("SOME_SECRET=keep-this-out-of-sight\nMINIMOI_MC_TOOLS=1\nMINIMOI_GUILD_AGENT_REQUESTS=1\nMINIMOI_SUPERVISION=1\n")


@pytest.fixture
def host(server):
    base, old = server
    h = Host(base, old)
    _database(base, h.db, "before")
    if h.root.exists():
        shutil.rmtree(h.root)
    (h.root / "mc/portal").mkdir(parents=True)
    (h.root / ".env").write_text(ENV)
    (h.root / ".env").chmod(0o600)
    shutil.copy(ROOT / "services/mc_operations/policy/mc-policy.prod.json", h.root / "mc/portal/mc-policy.prod.json")
    (base / "calls").write_text("")
    h.portal("old")
    yield h
    h.sql("DROP OWNED BY coordwork_lead; DROP ROLE coordwork_lead") if h.sql("SELECT 1 FROM pg_roles WHERE rolname='coordwork_lead'") else None


def state(host):
    db = [f"SELECT {x}" for x in (setup.PAUSE, setup.JOINED, setup.THREADS_THERE)]
    return tuple(host.sql(q)[0][0] for q in db)


BEFORE = ("pause-both", "threads", "secret", "login", "seats")
AFTER = ("pause-new", "switch")

FAIL_A_TURN = """
    first = admit("c-1")
    assert first.result == "claimed", first.result
    assert led.finish(first.claim, "failed", {"turn_id": "x"})
"""


# ---- what is expected of the work-thread record ------------------------------------------------------------------------------

def test_the_expected_record_is_what_this_checkouts_sql_makes(host):
    sys.path.insert(0, str(ROOT / "coordination/src"))
    from native_coordination import threads
    threads.install(host.dsn())
    host.sql("CREATE ROLE coordwork_lead LOGIN NOINHERIT")
    threads.grant(host.dsn(), "production", "coordwork_lead", {"owner": "person"})
    now = host.sql(setup.THREADS_NOW)[0][0]
    granted = sorted(r[0] for r in host.sql("""SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'work_threads' AND has_function_privilege('coordwork_lead', p.oid, 'EXECUTE')"""))
    assert len(granted) == len(set(threads.CALLS)) and now.pop("open_to_all") == 0
    want = {"about": "What the work-thread SQL of this checkout makes, and what the portal's login may call. Written by "
                     "tests/mm13_production with MM13_WRITE_EXPECTED=1; compared there on every run.",
            "granted": granted, "functions": dict(sorted(now["functions"].items())), "columns": dict(sorted(now["columns"].items()))}
    path = HOME / "work_threads_expected.json"
    if os.environ.get("MM13_WRITE_EXPECTED") == "1":
        path.write_text(json.dumps(want, indent=1) + "\n")
    assert json.loads(path.read_text()) == want
    assert host.run("check", code=1).count("WRONG") == 0          # made by the package itself, it is the same record


# ---- the whole way there -------------------------------------------------------------------------------------------------------

def test_the_whole_path_forward_twice_and_back(host):
    start, start_schema = state(host), host.schema()
    assert start == ("old", "no", "no")
    out = host.run("check", code=1)
    assert "WRONG" not in out and "pause-both, before the release" in out and host.schema() == start_schema

    host.run("apply", *BEFORE)
    assert state(host) == ("both", "no", "yes")
    assert "WRONG" not in host.run("check", code=1)
    host.portal("new")
    host.run("apply", *AFTER)
    host.portal("new", [("MINIMOI_WORK_THREADS", "production"), *((n, "x") for n in setup.SWITCHES[1:])])
    out = host.run("check")
    assert "MISSING" not in out and "WRONG" not in out and "Codex" in out and "76 functions and 12 tables" in out

    done, files = host.schema(), {p: p.read_bytes() for p in host.root.rglob("*") if p.is_file() and "backups" not in p.parts}
    out = host.run("apply", *BEFORE, *AFTER)
    assert out.count("nothing to do") == 7 and ": done" not in out and host.schema() == done
    assert files == {p: p.read_bytes() for p in files}
    log = host.sql("SELECT step, action, cardinality(files), revision FROM minimoi_setup.step_log ORDER BY no")
    assert [r[:3] for r in log] == [("pause-both", "apply", 1), ("threads", "apply", 18), ("login", "apply", 0), ("pause-new", "apply", 1)]
    assert all(re.fullmatch("[0-9a-f]{40}", r[3]) for r in log)

    host.run("back", "pause-new", "switch")
    assert state(host) == ("both", "no", "yes") and (host.root / ".env").read_text() == ENV
    host.portal("old")
    host.run("back", *BEFORE)
    assert state(host) == start and host.schema() == start_schema
    assert not (host.root / setup.PASSWORD_FILE).exists() and not (host.root / setup.SEATS_HOST).exists()
    assert host.run("back", *BEFORE).count("nothing to do") == 5

    secret_words = "keep-this-out-of-sight"
    assert secret_words not in host.shown and "SCRAM" not in host.shown and "postgresql://" not in host.shown


def test_the_password_is_nowhere_but_in_its_two_files(host):
    host.run("apply", "threads", "secret", "login", "seats")
    secret = (host.root / setup.PASSWORD_FILE).read_text().strip().split("=")[1]
    assert len(secret) == 64
    for path in (setup.PASSWORD_FILE, setup.SEATS_HOST):
        assert stat.S_IMODE((host.root / path).stat().st_mode) == 0o600 and secret in (host.root / path).read_text()
    assert secret not in host.shown + (host.base / "calls").read_text() + (host.base / "log").read_text()
    kept = host.sql("SELECT rolpassword FROM pg_authid WHERE rolname='coordwork_lead'")[0][0]
    assert setup.is_password_of(secret, kept) and not setup.is_password_of("x" * 64, kept)


def test_postgresql_accepts_the_verifier_as_that_password(host):
    """The form is PostgreSQL's own: what it stores for the same password, salt and rounds is the same text."""
    host.sql("CREATE ROLE coordwork_lead LOGIN PASSWORD 'abc-DEF_123'")
    stored = host.sql("SELECT rolpassword FROM pg_authid WHERE rolname='coordwork_lead'")[0][0]
    assert setup.is_password_of("abc-DEF_123", stored)


# ---- both portals on each state --------------------------------------------------------------------------------------------------

def test_the_old_portal_keeps_working_after_the_first_step_and_would_not_after_the_last(host):
    host.run("apply", "pause-both")
    host.ok("old", FAIL_A_TURN + """
    held = admit("c-2")
    assert held.result == "paused", held.result
    """)
    assert host.sql("SELECT principal, reason FROM guild.mc_turn_barrier") == [("owner", "failed")]

    host.sql("DELETE FROM guild.mc_turn_barrier")
    host.portal("new")
    host.run("apply", "pause-new")
    done = host.ledger("old", FAIL_A_TURN.replace('"c-1"', '"c-9"'))
    assert done.returncode != 0 and "ON CONFLICT" in done.stderr        # why there are two steps, and why a default is not enough


def test_the_new_portal_needs_the_first_step_and_holds_two_paused_chats_after_the_last(host):
    assert host.ledger("new", 'admit("c-1")').returncode != 0            # without the column it fails on the first message
    host.run("apply", "pause-both")
    host.ok("new", FAIL_A_TURN + """
    assert admit("c-1").result == "paused"
    second = admit("c-2")
    assert second.result == "claimed", second.result
    assert led.finish(second.claim, "answered", {"turn_id": "y"})
    """)
    host.portal("new")
    host.run("apply", "pause-new")
    host.ok("new", FAIL_A_TURN.replace('"c-1"', '"c-2"') + """
    assert admit("c-1").result == admit("c-2").result == "paused"
    assert admit("c-3").result == "claimed"
    """)
    assert host.sql("SELECT conversation_id FROM guild.mc_turn_barrier ORDER BY 1") == [("c-1",), ("c-2",)]
    # Back: the oldest pause stays, and the old portal runs on.
    assert "1 paused chats beyond the oldest" in host.run("back", "pause-new")
    assert host.sql("SELECT conversation_id FROM guild.mc_turn_barrier") == [("c-1",)]
    host.ok("old", """
    assert admit("c-7").result == "paused"
    """)


def test_between_the_two_steps_a_second_paused_chat_is_refused_by_the_database(host):
    """Said in the runbook: the reason pause-new follows the release at once. The first pause is untouched."""
    host.run("apply", "pause-both")
    host.ok("new", FAIL_A_TURN)
    done = host.ledger("new", FAIL_A_TURN.replace('"c-1"', '"c-2"'))
    assert done.returncode != 0 and "mc_turn_barrier_pkey" in done.stderr
    assert host.sql("SELECT conversation_id FROM guild.mc_turn_barrier") == [("c-1",)]


@pytest.mark.parametrize("name", ["test_mc_turn_ledger_postgres.py", "test_mc_turn_queue_postgres.py"])
def test_the_portals_own_ledger_tests_pass_on_the_finished_database(host, name):
    host.portal("new")
    host.run("apply", "pause-both", "pause-new")
    done = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--basetemp={host.base}/pt", f"tests/guild/shop_floor/{name}"],
                          cwd=ROOT, env={**os.environ, "GUILD_FLOOR_TEST_DATABASE_URL": host.dsn("minimoi")}, capture_output=True, text=True)
    assert done.returncode == 0 and " passed" in done.stdout and "skipped" not in done.stdout, done.stdout[-3000:]


# ---- work threads with the file this makes ---------------------------------------------------------------------------------------

def test_an_ask_to_claude_code_works_and_one_to_codex_sends_nothing(host):
    host.run("apply", *BEFORE)
    settings = json.loads((host.root / setup.SEATS_HOST).read_text())
    # The file names the production host; here the same login comes by the socket.
    settings["seats"]["lead"] = host.dsn("coordwork_lead")
    local = host.root / "local.json"
    local.write_text(json.dumps(settings))
    code = f"""
import tempfile
from minimoi_portal.guild_ui import agent_ask, work_threads
assert work_threads.enabled()
svc = agent_ask.AskService(tempfile.mkdtemp())
svc.link_base = "/guild-next"
made = svc.ask({{"id": "c-1234567890ab"}}, {{"text": "Ask Claude Code and Codex whether the retry is safe."}}, "note-1", ["claude-code", "codex", "grok"])
print({{m["to"]: (m["ok"], str(m)) for m in made}})
again = svc.ask({{"id": "c-1234567890ab"}}, {{"text": "Ask Claude Code again."}}, "note-2", ["claude-code"])
assert again[0]["ok"]
work_threads.tick(svc.root, send=False)
"""
    env = {**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT}/coordination/src", "MINIMOI_WORK_THREADS": "production",
           "MINIMOI_HANDOFF_WORK_CONFIG": str(local)}
    done = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-2000:]
    import ast
    said = ast.literal_eval(done.stdout.strip().splitlines()[-1])
    assert said["claude-code"][0] is True
    assert said["codex"][0] is False and "Nothing was sent" in said["codex"][1] and said["grok"][0] is False
    assert host.sql("SELECT DISTINCT participant FROM work_threads.member ORDER BY 1") == [("claude-code",), ("mc",), ("owner",)]

    # The record now holds work: it is not dropped, whatever is typed.
    host.run("back", "login")
    assert "holds work threads" in host.run("back", "threads", code=2)
    assert state(host)[2] == "yes"


def test_the_portal_reads_the_file(host, monkeypatch):
    from minimoi_portal.guild_ui import handoff_work
    host.run("apply", "secret", "seats")
    monkeypatch.setenv("MINIMOI_HANDOFF_WORK_CONFIG", str(host.root / setup.SEATS_HOST))
    doc = handoff_work.config()
    assert set(doc["recipients"]) == {"claude-code"} and "@postgres:5432/personal_agents" in doc["seats"]["lead"]
    assert all("not-in-use.invalid" in doc["seats"][s] for s in ("approver", "coordinator", "verifier"))


# ---- refusals ------------------------------------------------------------------------------------------------------------------

def test_nothing_happens_without_the_approval(host):
    before = host.schema()
    assert "MM13_SETUP_APPROVED" in host.run("apply", "pause-both", approved=False, code=2)
    assert host.schema() == before and not (host.root / "backups").exists()


def test_the_last_pause_step_waits_for_the_new_portal(host):
    for runs in ("old", "none"):
        host.portal(runs)
        host.run("apply", "pause-both")
        assert "waits for the 1.3 portal" in host.run("apply", "pause-new", code=2)
    host.portal("new")
    assert "Start the older portal first" in host.run("back", "pause-both", code=2)
    assert state(host)[0] == "both"


def test_the_switch_waits_for_everything_it_needs(host):
    host.portal("new")
    out = host.run("apply", "switch", code=2)
    assert "threads, login, seats" in out and (host.root / ".env").read_text() == ENV
    host.run("apply", *BEFORE, *AFTER)
    assert "take switch back first" in host.run("back", "login", code=2)


def test_a_database_that_is_not_the_expected_one_is_refused(host):
    host.sql("ALTER TABLE guild.mc_turn_barrier ADD COLUMN note text")
    assert "a form that no migration makes" in host.run("apply", "pause-both", code=2)
    host.sql("ALTER TABLE guild.mc_turn_barrier DROP COLUMN note; DROP TABLE guild.mc_tool_refusals")
    assert "missing in guild: mc_tool_refusals" in host.run("apply", "pause-both", code=2)
    assert host.run("check", code=2)


def test_a_different_work_thread_record_is_refused_not_repaired(host):
    host.run("apply", "threads")
    host.sql("DROP FUNCTION work_threads.stop_v1(text,uuid,text,uuid,text)")
    assert "stop_v1" in host.run("apply", "threads", code=2) and "WRONG" in host.run("check", code=2)


def test_a_failing_step_leaves_nothing_behind(host):
    host.sql("CREATE ROLE coordwork_lead LOGIN")
    host.sql("CREATE SCHEMA other AUTHORIZATION coordwork_lead")
    host.sql("CREATE FUNCTION public.no() RETURNS event_trigger LANGUAGE plpgsql AS $$ BEGIN IF to_regclass('work_threads.escalation') IS NOT NULL "
             "THEN RAISE EXCEPTION 'stopped half way'; END IF; END $$; CREATE EVENT TRIGGER no ON ddl_command_end EXECUTE FUNCTION public.no()")
    assert "stopped half way" in host.run("apply", "threads", code=2)
    assert state(host)[2] == "no" and not host.sql("SELECT to_regnamespace('minimoi_setup')")[0][0]
    host.sql("DROP EVENT TRIGGER no")


def test_a_database_with_a_part_of_the_staging_trial_is_refused(host):
    _file(host, (ROOT / "minimoi_portal/guild_ui/sql/012_pause_per_chat.sql").read_text())
    host.portal("new")
    assert "WRONG" not in host.run("check", "--without-threads", code=0)
    _file(host, (ROOT / "minimoi_portal/guild_ui/sql/011_split_admission.sql").read_text())
    out = host.run("check", code=2)
    assert "staging trial" in out and "require_split_writer" in out
    assert "staging trial" in host.run("apply", "threads", code=2)


def test_the_production_path_never_holds_a_staging_migration(host, monkeypatch):
    listed = [f for group in (setup.UP, setup.DOWN) for files in group.values() for f in files]
    assert not [f for f in listed for name in setup.STAGING_ONLY if name in f]
    names = {p.name.split(".")[0] for p in (ROOT / setup.GUILD_SQL).glob("*.sql")}
    assert set(setup.STAGING_ONLY) <= names and not any("024" in f for f in listed)
    # A Guild migration that is new must be placed here on purpose: on production's path, or on the staging list.
    placed = {Path(f).name for f in listed} | {n for n in (p.name for p in (ROOT / setup.GUILD_SQL).glob("*.sql")) if n.startswith(setup.STAGING_ONLY)}
    shipped_before = {p.name for p in (host.old / setup.GUILD_SQL).glob("*.sql")}
    assert {p.name for p in (ROOT / setup.GUILD_SQL).glob("*.sql")} - shipped_before - placed == set()
    with pytest.raises(setup.Refused, match="staging trial"):
        setup.sql_of([f"{setup.GUILD_SQL}/011_split_admission.sql"])
    # What arrives in the database after the whole path holds none of the trial's objects.
    host.portal("new")
    host.run("apply", *setup.STEPS)
    assert host.sql(f"SELECT {setup.TRIAL_OBJECTS}")[0][0] == ""


def test_joined_lines_is_optional_and_its_way_back_keeps_a_record(host):
    host.run("apply", "joined-lines")
    assert state(host)[1] == "yes"
    host.ok("old", FAIL_A_TURN)
    host.sql("UPDATE guild.mc_turn_ledger SET state = 'joined'")
    assert "entries in state joined exist" in host.run("back", "joined-lines", code=2)
    host.sql("UPDATE guild.mc_turn_ledger SET state = 'failed'")
    host.run("back", "joined-lines")
    assert state(host)[1] == "no"


# ---- settings ----------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(setup.OFF))
def test_a_switch_that_must_be_off_fails_the_check_loudly(host, name):
    env = host.root / ".env"
    env.write_text(ENV + f"{name}=77001\n")
    out = host.run("check", code=2)
    assert f"OFF {name}" in out and "IT IS ON in .env" in out and "77001" not in out and "SOMETHING IS WRONG" in out
    env.write_text(ENV + f"{name}=0\n")
    assert "WRONG" not in host.run("check", code=1)
    host.portal("old", [(name, "1")])                 # on in the container although .env does not say so
    assert "IT IS ON in minimoi-portal" in host.run("check", code=2)


@pytest.mark.parametrize("grant", sorted(setup.POLICY_OFF))
def test_a_policy_that_grants_what_is_held_fails_the_check(host, grant):
    policy = host.root / setup.POLICY
    policy.write_text(policy.read_text().replace('"notes.agents.read"', f'"{grant}", "notes.agents.read"', 1))
    assert "IT IS GRANTED" in host.run("check", code=2)


def test_the_start_of_sending_must_be_a_past_time(host):
    host.portal("new")
    host.run("apply", *BEFORE, *AFTER)
    env = host.root / ".env"
    text = env.read_text()
    env.write_text(re.sub(r"(DELEGATION_SINCE)=.*", r"\1=2999-01-01T00:00:00Z", text))
    assert "must be a past time" in host.run("check", code=2)
    env.write_text(text.replace("MINIMOI_WORK_THREADS=production", "MINIMOI_WORK_THREADS=staging"))
    assert "does not have the value" in host.run("check", code=2)


def test_the_first_release_without_threads_has_its_own_check(host):
    host.portal("new")
    host.run("apply", "pause-both", "pause-new")
    out = host.run("check", "--without-threads")
    assert "work threads are off" in out and "MISSING" not in out
    (host.root / ".env").write_text(ENV + "MINIMOI_WORK_THREADS=production\n")
    assert "stay off" in host.run("check", "--without-threads", code=2)


# ---- rehearsal and bundle ---------------------------------------------------------------------------------------------------------

def test_the_rehearsal_leaves_the_live_database_alone(host):
    host.ok("old", FAIL_A_TURN)
    before = host.schema()
    out = host.run("rehearse", approved=False)
    assert "rehearsal passed" in out and "back to where it started" in out
    assert host.schema() == before and state(host) == ("old", "no", "no") and not (host.base / "copy").exists()
    assert not list((host.root / "backups").iterdir())
    assert not host.sql("SELECT to_regnamespace('minimoi_setup')")[0][0]


def test_a_bundle_runs_by_itself_and_a_changed_one_does_not(host, tmp_path):
    out = subprocess.run([sys.executable, "-B", str(HOME / "setup.py"), "bundle", str(tmp_path / "b.tgz")], capture_output=True, text=True)
    if "commit the files first" in out.stderr:
        pytest.skip("the files are not committed yet")
    assert out.returncode == 0, out.stderr
    with tarfile.open(tmp_path / "b.tgz") as tar:
        assert not [n for n in tar.getnames() if any(s in n for s in setup.STAGING_ONLY)]
        tar.extractall(tmp_path / "x", filter="data")
    script = tmp_path / "x" / setup.HERE / "setup.py"
    host.run("apply", *BEFORE, script=script)
    assert state(host) == ("both", "no", "yes")
    with open(tmp_path / "x" / setup.THREAD_FILES[3], "a") as f:
        f.write("-- changed\n")
    assert "is not the file that was bundled" in host.run("check", script=script, code=2)
