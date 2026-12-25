#!/usr/bin/env python3
"""Brings a production host from the release before MiniMoi 1.3 (commit 654f5e5d4) to what 1.3 needs: the database, the
work-thread login, the portal's seats file and the switches. Serves specs/mm13-path2.md, section 19. Runbook: README.md
beside this file.

  check [--without-threads]       reads only. What is there, what is missing, what is wrong. Exit 0 ready, 1 something is
                                  missing, 2 something is wrong.
  rehearse                        the whole path, forward, again, back and forward, on a copy of the database in a throwaway
                                  container without a network. The live database is only read.
  apply STEP...                   needs MM13_SETUP_APPROVED=1. Always in the order below, whatever order is typed.
  back STEP...                    needs MM13_SETUP_APPROVED=1. In the reverse order.
  bundle FILE                     on a workstation, from a clean checkout: this script and its SQL as one archive, with the
                                  commit and a digest of each file. The host needs them before the release, so no release step
                                  can bring them.

Steps, in order:
  pause-both     guild.mc_turn_barrier works for the old and the new portal. Before the release.
  joined-lines   optional: held lines may be answered together (015). Either portal.
  threads        the work-thread record, threads.sql and steps 2 to 18, all or nothing. Either portal.
  secret         makes the login's password file, if there is none
  login          the login, its grants and who it may act for
  seats          the portal's configuration file
  pause-new      one pause per chat (012). After the release: refused while an older portal runs.
  switch         the four settings that turn work threads on, in .env. The portal reads them when it is next recreated.

What it keeps to: a step that is already done is not done again; a database in a state it does not know is refused, not repaired;
each database step is one transaction, which also writes what was done to minimoi_setup.step_log; a full dump is taken before the
first change; no password is printed, logged, or put in an argument or an SQL statement. The staging trial's migrations
(STAGING_ONLY) are not in it, and a database that holds any of their objects is refused.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import time

REPO = Path(__file__).resolve().parents[3]             # the checkout, or the folder the bundle was unpacked in
HERE = "scripts/operations/mm13_production"
GUILD_SQL = "minimoi_portal/guild_ui/sql"
THREADS_SQL = "coordination/src/native_coordination"
SEATS_FILE, EXPECTED_FILE, BUNDLE_LIST = f"{HERE}/seats.production.json", f"{HERE}/work_threads_expected.json", "BUNDLE.json"

THREAD_FILES = tuple([f"{THREADS_SQL}/threads.sql"] + [f"{THREADS_SQL}/threads_step{n}.sql" for n in range(2, 19)])
UP = {"pause-both": (f"{GUILD_SQL}/012_pause_per_chat_before.sql",), "joined-lines": (f"{GUILD_SQL}/015_joined_lines.sql",),
      "threads": THREAD_FILES, "pause-new": (f"{GUILD_SQL}/012_pause_per_chat.sql",)}
DOWN = {"pause-both": (f"{GUILD_SQL}/012_pause_per_chat_before_down.sql",),
        "joined-lines": (f"{GUILD_SQL}/015_joined_lines_down.sql",),
        "pause-new": (f"{GUILD_SQL}/012_pause_per_chat_down.sql",)}
STEPS = ("pause-both", "joined-lines", "threads", "secret", "login", "seats", "pause-new", "switch")
# A staging trial of several turns at once. 011 makes the database refuse every portal that is not part of the trial.
STAGING_ONLY = ("011_split_admission", "013_chat_pair_on_split", "014_pair_drop_class_claim", "chat_pair_trial")

DOCKER = "docker"
POSTGRES, PORTAL, REHEARSAL, DB = "postgres-ai-agents", "minimoi-portal", "mm13-setup-rehearsal", "personal_agents"
LEDGER_CODE = "/app/minimoi_portal/guild_ui/mc/turn_ledger.py"
PASSWORD_SETTING, PASSWORD_FILE = "MINIMOI_WORK_THREADS_DB_PASSWORD", "work-threads.env"
SEATS_HOST, SEATS_PORTAL = "mc/portal/handoff-work.json", "/run/secrets/mc/handoff-work.json"    # docker-compose.prod.yml mounts it
POLICY = "mc/portal/mc-policy.prod.json"
NOT_USED = "postgresql://not-in-use.invalid/none?connect_timeout=1"      # .invalid never resolves (RFC 2606)

# The switch plan of the release. Names only are ever printed.
SWITCHES = ("MINIMOI_WORK_THREADS", "MINIMOI_HANDOFF_WORK_CONFIG", "MINIMOI_THREAD_DELEGATION", "MINIMOI_THREAD_DELEGATION_SINCE")
ALREADY_ON = {"MINIMOI_MC_TOOLS": "Master Craftsman's tools", "MINIMOI_GUILD_AGENT_REQUESTS": "asks to agents",
              "MINIMOI_SUPERVISION": "the Mac's sync: requests, answers and the agents' notes"}
OFF = {"MINIMOI_THREAD_WORK": "agents changing files from a thread", "MINIMOI_THREAD_NEXT_STEPS": "named next steps",
       "MINIMOI_ESCALATIONS": "escalations to the phone", "MINIMOI_ESCALATIONS_MIN_LEVEL": "escalations to the phone",
       "MINIMOI_OWNER_TELEGRAM_TO": "escalations to the phone", "MINIMOI_THREAD_RECHECK": "a staging-only route",
       # The older coordinator route would use the three seats that are not set up here.
       "MINIMOI_HANDOFF_WORK": "the coordinator route, whose seats do not exist here",
       "MINIMOI_SPLIT_ADMISSION": "a staging trial without its database part here",
       "MC_RELAY_CHAT_PAIR": "a staging trial without its database part here"}
POLICY_ON = {"notes.agents.read": "the agents' notes readable in chat"}
POLICY_OFF = {"work.threads.read": "Master Craftsman reading threads", "agent.ask.own_words": "Master Craftsman asking in his own words",
              "owner.escalate": "Master Craftsman raising escalations"}


class Refused(SystemExit):
    """Nothing was changed by the step that raises this. The message is safe to show."""

    def __init__(self, why):
        super().__init__(f"mm13-setup: REFUSED: {why}")
        self.code_words = why


def say(text):
    print(f"mm13-setup: {text}", flush=True)


# ---- the files this script came with ------------------------------------------------------------------------------------

def shipped():
    """Every repository path the host needs."""
    return sorted({f"{HERE}/setup.py", f"{HERE}/README.md", SEATS_FILE, EXPECTED_FILE,
                   *(f for group in (UP, DOWN) for files in group.values() for f in files)})


def revision():
    """The commit the files are from. A bundle is checked file by file first: a changed or missing one is refused."""
    listing = REPO / BUNDLE_LIST
    if not listing.is_file():
        found = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
        return found.stdout.strip() if found.returncode == 0 else "unknown"
    doc = json.loads(listing.read_text("utf-8"))
    if sorted(doc["files"]) != shipped():
        raise Refused("the bundle does not hold exactly the files this script needs")
    for rel, digest in doc["files"].items():
        if hashlib.sha256((REPO / rel).read_bytes()).hexdigest() != digest:
            raise Refused(f"{rel} is not the file that was bundled")
    return doc["commit"]


def bundle(out):
    dirty = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", *shipped()], capture_output=True, text=True, check=True)
    if dirty.stdout.strip():
        raise Refused("commit the files first: a bundle names the commit it is from")
    commit = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    files = {rel: (REPO / rel).read_bytes() for rel in shipped()}
    listing = {"commit": commit, "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}}
    with tarfile.open(out, "w:gz") as tar:
        for rel, data in {**files, BUNDLE_LIST: json.dumps(listing, indent=1).encode()}.items():
            info = tarfile.TarInfo(rel)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    say(f"{out}: {len(files)} files of {commit}")


def sql_of(files):
    """The files as one text without their own BEGIN and COMMIT, which would end the step's transaction part way."""
    out = []
    for rel in files:
        if any(name in rel for name in STAGING_ONLY):
            raise Refused(f"{rel} belongs to the staging trial")
        text = re.sub(r"(?m)^\s*(BEGIN|COMMIT)\s*;\s*$", "", (REPO / rel).read_text("utf-8"))
        if re.search(r"(?mi)^\s*((BEGIN|COMMIT|ROLLBACK)(\s+(TRANSACTION|WORK))?\s*;|(START|END)\s+TRANSACTION)", text):
            raise Refused(f"{rel} controls its own transaction")
        out.append(text)
    return "\n".join(out)


def plan():
    """seats.production.json, checked."""
    doc = json.loads((REPO / SEATS_FILE).read_text("utf-8"))
    names = r"[a-z][a-z0-9_-]{0,40}"
    if (doc.get("format") != "mm13-seats/1" or set(doc["seats"]) != {"approver", "lead", "coordinator", "verifier"}
            or doc["seats"]["lead"] != "login" or set(doc["seats"].values()) - {"login", "not used"}
            or not re.fullmatch(names, doc["installation"]) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", doc["login"])):
        raise Refused("the seats file is not in the form this script reads")
    people = doc["participants"]
    if any(not re.fullmatch(names, who) or p["kind"] not in ("person", "agent", "program") or type(p["available"]) is not bool
           or (not p["available"] and not p.get("why")) for who, p in people.items()):
        raise Refused("each participant needs a kind and whether it is available, and why when it is not")
    if not all(people.get(who, {}).get("available") for who in ("owner", "mc", "claude-code")):
        raise Refused("the owner, mc and claude-code must be available: every ask goes from the first two to an agent")
    return doc


def available(doc):
    return {who: p["kind"] for who, p in doc["participants"].items() if p["available"]}


# ---- docker and the database ----------------------------------------------------------------------------------------------

def docker(*args, stdin=None, timeout=300, binary=False, stdout=subprocess.PIPE):
    """This host's own daemon only. The caller decides what of the output may be shown."""
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")}
    source = {"stdin": stdin} if hasattr(stdin, "fileno") else {"input": stdin}         # a file is passed on, not read here
    return subprocess.run([DOCKER, "--context", "default", *args], **source, stdout=stdout, stderr=subprocess.PIPE, text=not binary,
                          timeout=timeout, check=False, env=env)


class Database:
    def __init__(self, container=POSTGRES):
        self.container = container

    def _psql(self, sql, read_only):
        options = "-c default_transaction_read_only=on" if read_only else ""
        return docker("exec", "-i", "-e", f"PGOPTIONS={options}", self.container, "psql", "-U", "postgres", "-d", DB, "-X", "-q",
                      "-At", "-v", "ON_ERROR_STOP=1", "-f", "-", stdin=sql)

    def value(self, expression):
        """One expression, read in a transaction that can't write."""
        done = self._psql(f"SELECT {expression};", True)
        if done.returncode != 0:
            raise Refused(f"the database in {self.container} could not be read (psql exit {done.returncode})")
        return done.stdout.rstrip("\n")

    def json(self, expression):
        return json.loads(self.value(f"coalesce(({expression})::text, 'null')"))

    def step(self, name, action, sql, *, state, role=None, files=(), secret=False):
        """One transaction: the state is looked at again under a lock, the SQL runs, and the log line is written with it.
        ``state`` is (expression, the value it must have). ``secret`` keeps psql's own words out of a refusal."""
        expression, must_be = state
        names = "{" + ",".join(files) + "}"
        body = f"""BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '120s';
SELECT pg_advisory_xact_lock(hashtextextended('mm13-production-setup', 0)) IS NULL;
DO $mm13$ BEGIN IF ({expression}) IS DISTINCT FROM '{must_be}' THEN
  RAISE EXCEPTION 'the database changed since it was checked'; END IF; END $mm13$;
{f'SET LOCAL ROLE {role};' if role else ''}
{sql}
RESET ROLE;
CREATE SCHEMA IF NOT EXISTS minimoi_setup;
REVOKE ALL ON SCHEMA minimoi_setup FROM PUBLIC;
CREATE TABLE IF NOT EXISTS minimoi_setup.step_log (no bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, step text NOT NULL,
  action text NOT NULL CHECK (action IN ('apply', 'back')), revision text NOT NULL, files text[] NOT NULL,
  at timestamptz NOT NULL DEFAULT clock_timestamp());
INSERT INTO minimoi_setup.step_log (step, action, revision, files) VALUES ('{name}', '{action}', '{revision()}', '{names}');
COMMIT;
"""
        done = self._psql(body, False)
        if done.returncode != 0:
            why = next((line.split("ERROR:", 1)[1].strip() for line in done.stderr.splitlines() if "ERROR:" in line), "")
            raise Refused(f"{action} {name} failed and changed nothing (psql exit {done.returncode})"
                          + (f": {why}" if why and not secret else ""))


# What guild.mc_turn_barrier is now. 'old': migration 007 (one pause per owner). 'both': 012_pause_per_chat_before.sql.
# 'new': 012 (one pause per chat). Columns are named exactly, so a table somebody changed by hand is 'unknown'.
PAUSE = """(SELECT CASE
  WHEN cols = 'principal,ledger_id,reason,created_at' AND pk = 'principal' THEN 'old'
  WHEN cols = 'principal,ledger_id,reason,created_at,conversation_id' AND pk = 'principal' AND NOT must
       AND to_regclass('guild.mc_turn_barrier_chat') IS NOT NULL THEN 'both'
  WHEN cols = 'principal,ledger_id,reason,created_at,conversation_id' AND pk = 'principal,conversation_id' AND must THEN 'new'
  ELSE 'unknown' END
  FROM (SELECT string_agg(attname, ',' ORDER BY attnum) AS cols, coalesce(bool_or(attnotnull) FILTER (WHERE attname = 'conversation_id'), false) AS must
          FROM pg_attribute WHERE attrelid = to_regclass('guild.mc_turn_barrier') AND attnum > 0 AND NOT attisdropped) a,
       (SELECT (SELECT string_agg(t.attname, ',' ORDER BY k.n) FROM pg_constraint c, unnest(c.conkey) WITH ORDINALITY k(num, n)
          JOIN pg_attribute t ON t.attrelid = to_regclass('guild.mc_turn_barrier') AND t.attnum = k.num
         WHERE c.conrelid = to_regclass('guild.mc_turn_barrier') AND c.contype = 'p') AS pk) b)"""
JOINED = """(SELECT CASE WHEN pg_get_constraintdef(oid) LIKE '%''joined''%' THEN 'yes' ELSE 'no' END FROM pg_constraint
  WHERE conrelid = to_regclass('guild.mc_turn_ledger') AND conname = 'mc_turn_ledger_state_check')"""
THREADS_THERE = "(CASE WHEN to_regnamespace('work_threads') IS NULL THEN 'no' ELSE 'yes' END)"
# What no production database may hold: the objects of the staging trial (STAGING_ONLY).
TRIAL_OBJECTS = """(SELECT coalesce(string_agg(name, ', ' ORDER BY name), '') FROM (
  SELECT p.proname::text AS name FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
   WHERE n.nspname = 'guild' AND p.proname IN ('require_split_writer', 'require_pair_writer', 'mc_assign_pair_slot')
  UNION SELECT c.relname::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE n.nspname = 'guild' AND c.relname IN ('mc_one_chat_claim', 'mc_one_class_claim', 'mc_pair_first', 'mc_pair_second')
  UNION SELECT 'trigger ' || t.tgname FROM pg_trigger t WHERE NOT t.tgisinternal
   AND t.tgrelid IN (to_regclass('guild.mc_turn_ledger'), to_regclass('guild.mc_turn_barrier'))
  UNION SELECT 'column pair_slot' FROM pg_attribute WHERE attrelid = to_regclass('guild.mc_turn_ledger') AND attname = 'pair_slot'
   AND NOT attisdropped) x)"""
# Tables and one index that the release before 1.3 has and 1.3's own code uses. Without them this is some other database.
EXPECTED_BEFORE = ("floor_messages", "mc_turn_ledger", "mc_turn_barrier", "mc_turn_ledger_one_claim_per_owner", "mc_tool_turns",
                   "mc_tool_admissions", "mc_tool_refusals", "mc_tool_proposals", "mc_host_artifacts", "mc_host_artifact_challenges",
                   "mc_delegations", "mc_task_fences", "supervision_outbox", "supervision_connections")
THREADS_NOW = """SELECT json_build_object(
  'functions', (SELECT coalesce(json_object_agg(p.oid::regprocedure::text, md5(p.prosrc)), '{}') FROM pg_proc p WHERE p.pronamespace = n.oid),
  'columns', (SELECT coalesce(json_object_agg(relname, cols), '{}') FROM (SELECT c.relname, string_agg(a.attname || ' ' ||
      format_type(a.atttypid, a.atttypmod) || CASE WHEN a.attnotnull THEN ' required' ELSE '' END, ', ' ORDER BY a.attnum) AS cols
      FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
      WHERE c.relnamespace = n.oid AND c.relkind = 'r' GROUP BY c.relname) t),
  'open_to_all', (SELECT count(*) FROM pg_proc p WHERE p.pronamespace = n.oid AND EXISTS (SELECT 1 FROM
      aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) x WHERE x.grantee = 0)))
  FROM pg_namespace n WHERE n.nspname = 'work_threads'"""


def expected():
    return json.loads((REPO / EXPECTED_FILE).read_text("utf-8"))


def threads_state(db):
    """('no' | 'complete' | 'different', what differs)."""
    now = db.json(THREADS_NOW)
    if now is None:
        return "no", []
    want, wrong = expected(), []
    for part in ("functions", "columns"):
        for name in sorted(set(want[part]) | set(now[part])):
            if want[part].get(name) != now[part].get(name):
                wrong.append(f"{name} is " + ("missing" if name not in now[part] else "not expected" if name not in want[part] else "different"))
    if now["open_to_all"]:
        wrong.append(f"{now['open_to_all']} functions are open to every login")
    return ("different" if wrong else "complete"), wrong


def rows(db):
    """How many rows the record holds, without the table that says who may act."""
    return int(db.value("(SELECT count(*) FROM work_threads.work)"))


# ---- the login ------------------------------------------------------------------------------------------------------------

def scram(password, salt=None, iterations=4096):
    """What PostgreSQL stores for a password. The password itself never reaches the server or its log."""
    salt = salt if salt is not None else secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, iterations)
    stored = hashlib.sha256(hmac.new(salted, b"Client Key", "sha256").digest()).digest()
    server = hmac.new(salted, b"Server Key", "sha256").digest()
    coded = [base64.b64encode(x).decode("ascii") for x in (salt, stored, server)]
    return f"SCRAM-SHA-256${iterations}:{coded[0]}${coded[1]}:{coded[2]}"


def is_password_of(password, verifier):
    found = re.fullmatch(r"SCRAM-SHA-256\$(\d+):([^$]+)\$.+", verifier or "")
    return bool(found) and hmac.compare_digest(scram(password, base64.b64decode(found[2]), int(found[1])), verifier)


def login_state(db, doc, password):
    """('no' | 'complete' | 'partly' | 'different', words). ``partly`` can be finished by applying the step again."""
    login = doc["login"]
    role = db.json(f"""SELECT json_build_object('login', rolcanlogin, 'more', rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls
        OR rolreplication, 'member', EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member = a.oid), 'verifier', rolpassword)
        FROM pg_authid a WHERE rolname = '{login}'""")
    if role is None:
        return "no", []
    wrong, missing = [], []
    if not role["login"] or role["more"] or role["member"]:
        wrong.append(f"{login} is not a plain login without further rights")
    if password is None:
        missing.append(f"no password file, so the password of {login} cannot be compared")
    elif not is_password_of(password, role["verifier"]):
        wrong.append(f"the password of {login} is not the one in {PASSWORD_FILE}")
    if db.value(THREADS_THERE) != "yes":
        return ("different" if wrong else "partly"), wrong + missing + ["the work-thread record is not there"]
    now = db.json(f"""SELECT json_build_object(
        'may', (SELECT coalesce(json_agg(p.oid::regprocedure::text), '[]') FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'work_threads' AND has_function_privilege('{login}', p.oid, 'EXECUTE')),
        'tables', (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'work_threads'
                AND c.relkind = 'r' AND has_table_privilege('{login}', c.oid, 'SELECT, INSERT, UPDATE, DELETE')),
        'schema', has_schema_privilege('{login}', 'work_threads', 'USAGE'),
        'acts', (SELECT coalesce(json_agg(json_build_array(installation, login, participant, kind)), '[]') FROM work_threads.acts_for))""")
    granted = set(expected()["granted"])
    if set(now["may"]) - granted or now["tables"]:
        wrong.append(f"{login} may do more than the portal needs")
    if granted - set(now["may"]) or not now["schema"]:
        missing.append(f"{login} lacks {len(granted - set(now['may']))} of {len(granted)} functions")
    acts, want = {tuple(a) for a in now["acts"]}, {(doc["installation"], login, who, kind) for who, kind in available(doc).items()}
    for inst, who_login, who, _ in sorted(acts - want):
        wrong.append(f"{who_login} may act for {who} on {inst}, which the seats file does not say")
    if want - acts:
        missing.append("not entered yet: " + ", ".join(sorted(a[2] for a in want - acts)))
    return ("different" if wrong else "partly" if missing else "complete"), wrong + missing


def login_sql(doc, password, make):
    login, inst = doc["login"], doc["installation"]
    out = []
    if make:
        out.append(f"CREATE ROLE {login} LOGIN PASSWORD '{scram(password)}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                   f"NOINHERIT CONNECTION LIMIT 20;")
    out += [f"GRANT CONNECT ON DATABASE {DB} TO {login};", f"GRANT USAGE ON SCHEMA work_threads TO {login};"]
    out += [f"GRANT EXECUTE ON FUNCTION {call} TO {login};" for call in expected()["granted"]]
    out += [f"INSERT INTO work_threads.acts_for (installation, login, participant, kind) VALUES ('{inst}', '{login}', '{who}', '{kind}') "
            "ON CONFLICT (installation, login, participant) DO NOTHING;" for who, kind in available(doc).items()]
    return "\n".join(out)


# ---- files on the host ------------------------------------------------------------------------------------------------------

def private(path):
    """The text of a file that only its owner can read, or None when there is none. Anything else is refused."""
    if not os.path.lexists(path):
        return None
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
        raise Refused(f"{path.name} must be a plain file of this user with mode 0600")
    return path.read_text("utf-8")


def write(path, text, like=None):
    """Whole or not at all, mode 0600, or the owner and mode of ``like``."""
    if not path.parent.is_dir():
        raise Refused(f"the folder for {path.name} is not there")
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            if like is not None:
                os.fchown(handle.fileno(), like.st_uid, like.st_gid)
                os.fchmod(handle.fileno(), stat.S_IMODE(like.st_mode))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


def settings(text):
    """[(name, value)] of an env file, every line, as Compose reads it."""
    out = []
    for line in text.splitlines():
        found = re.fullmatch(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*", line)
        if found:
            value = found[2]
            out.append((found[1], value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"" else value))
    return out


def password(root):
    """The login's password, or None when there is no file yet. Never shown."""
    text = private(root / PASSWORD_FILE)
    if text is None:
        return None
    found = [v for k, v in settings(text) if k == PASSWORD_SETTING]
    if len(found) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{32,200}", found[0]):
        raise Refused(f"{PASSWORD_FILE} must hold {PASSWORD_SETTING} once, 32 letters or digits or more")
    return found[0]


def seats_text(doc, secret):
    """The portal's configuration file (minimoi_portal/guild_ui/handoff_work.py, config()). Work threads use the lead seat only;
    the reader wants all four and at least one recipient, so the others point nowhere."""
    base = doc["database"]
    lead = f"postgresql://{doc['login']}:{secret}@{base['host']}:{base['port']}/{base['name']}"
    recipients = {who: {"route": "not in use", "reviewer": NOT_USED, "label": p["label"]} for who, p in doc["participants"].items()
                  if p["available"] and p["kind"] == "agent" and who != "mc"}
    return json.dumps({"seats": {name: lead if what == "login" else NOT_USED for name, what in doc["seats"].items()},
                       "recipients": recipients}, indent=1) + "\n"


def seats_state(root, doc, secret):
    now = private(root / SEATS_HOST)
    return "no" if now is None else "complete" if secret and now == seats_text(doc, secret) else "different"


# ---- the portal that runs, and the switches -----------------------------------------------------------------------------------

def portal():
    """'old' or 'new': which pause the running portal writes, read from its own code. 'none': no portal runs."""
    running = docker("inspect", "--format", "{{.State.Running}}", PORTAL, timeout=30)
    if running.returncode != 0 or running.stdout.strip() != "true":
        return "none"
    code = docker("exec", PORTAL, "cat", LEDGER_CODE, timeout=30)
    if code.returncode != 0 or "guild.mc_turn_barrier" not in code.stdout:
        return "unknown"
    return "new" if "ON CONFLICT (principal, conversation_id)" in code.stdout else "old"


def is_on(value):
    """Wider than the code, which wants exactly 1: a setting that must be off should not be there half on either."""
    return value.strip().lower() not in ("", "0", "off", "false", "no")


def wanted_switches(doc, since):
    return dict(zip(SWITCHES, (doc["installation"], SEATS_PORTAL, "1", since)))


def switch_state(pairs, doc):
    """('no' | 'complete' | 'different', words) for the four settings."""
    have = {name: {v for k, v in pairs if k == name} for name in SWITCHES}
    if not any(have.values()):
        return "no", []
    wrong = []
    for name, value in wanted_switches(doc, None).items():
        if not have[name]:
            wrong.append(f"{name} is missing while others are set")
        elif len(have[name]) > 1:
            wrong.append(f"{name} is there twice with different values")
        elif value is None:
            try:
                start = datetime.fromisoformat(next(iter(have[name])).replace("Z", "+00:00"))
                if start.tzinfo is None or start > datetime.now(timezone.utc):
                    raise ValueError
            except ValueError:
                wrong.append(f"{name} must be a past time with its zone: until then nothing is sent to an agent")
        elif have[name] != {value}:
            wrong.append(f"{name} does not have the value the plan says")
    return ("different" if wrong else "complete"), wrong


def running_settings():
    """{container: [(name, value)]} of every container that runs. Values stay in this process."""
    names = docker("ps", "--format", "{{.Names}}", timeout=30)
    if names.returncode != 0:
        raise Refused("the running containers could not be listed")
    out = {}
    for name in names.stdout.split():
        found = docker("inspect", "--format", "{{json .Config.Env}}", name, timeout=30)
        if found.returncode == 0:
            out[name] = [tuple(x.split("=", 1)) for x in json.loads(found.stdout) or () if "=" in x]
    return out


# ---- check ----------------------------------------------------------------------------------------------------------------

class Report:
    def __init__(self):
        self.lines = []

    def add(self, state, what):
        self.lines.append((state, what))
        print(f"  {state:<8} {what}")

    def code(self):
        states = {s for s, _ in self.lines}
        return 2 if "WRONG" in states else 1 if "MISSING" in states else 0


def unexpected(db):
    """Why this is not a database this script may change, or an empty list."""
    out = []
    absent = db.value("(SELECT coalesce(string_agg(t, ', '), '') FROM unnest(ARRAY[" + ",".join(f"'{t}'" for t in EXPECTED_BEFORE)
                      + "]) t WHERE to_regclass('guild.' || t) IS NULL)")
    if absent:
        out.append(f"not the release before 1.3; missing in guild: {absent}")
    trial = db.value(TRIAL_OBJECTS)
    if trial:
        out.append(f"holds parts of the staging trial, which must not be on production: {trial}")
    if not absent and db.value(PAUSE) == "unknown":
        out.append("guild.mc_turn_barrier has a form that no migration makes")
    if not absent and db.value(JOINED) not in ("yes", "no"):
        out.append("guild.mc_turn_ledger has no state check")
    return out


def check_database(db, doc, secret, runs, report, threads):
    found = unexpected(db)
    for why in found:
        report.add("WRONG", why)
    if found:
        return
    pause = db.value(PAUSE)
    if (runs, pause) in (("new", "old"), ("old", "new")):
        report.add("WRONG", "pause: " + ("the new portal runs without its column; every message to Master Craftsman fails. Apply pause-both and pause-new"
                                        if runs == "new" else "the old portal can't record a pause here; after a failed turn it stops. Take pause-new back"))
    elif pause == "new":
        report.add("ok", "pause: one per chat (012)")
    else:
        report.add("MISSING", "pause: " + ("pause-both, before the release" if pause == "old" else
                   "pause-new, after the release; until then a second paused chat can't be recorded by the new portal"))
    report.add("info", "joined-lines (optional): " + ("there" if db.value(JOINED) == "yes" else "not there; held lines are answered one by one"))
    state, words = threads_state(db)
    if state == "different":
        report.add("WRONG", "threads: not the record of this release: " + "; ".join(words[:5]) + (" and more" if len(words) > 5 else ""))
    elif state == "complete":
        report.add("ok", f"threads: complete, {len(expected()['functions'])} functions and {len(expected()['columns'])} tables")
    elif threads:
        report.add("MISSING", "threads: the record is not there")
    if state != "complete":
        return
    state, words = login_state(db, doc, secret)
    if state == "complete":
        report.add("ok", f"login: {doc['login']} acts for " + ", ".join(available(doc)))
    elif state == "different" or threads:
        report.add("WRONG" if state == "different" else "MISSING", "login: " + ("; ".join(words) or f"{doc['login']} is not there"))


def check(root, threads=True):
    """Reads only, and prints names, never a value."""
    doc, report = plan(), Report()
    say(f"check of {revision()}, " + ("work threads on" if threads else "work threads left off"))
    runs, db = portal(), Database()
    report.add("WRONG" if runs == "unknown" else "info", f"the portal that runs: {runs}")
    print("database")
    secret = password(root)
    check_database(db, doc, secret, runs, report, threads)
    print("files")
    if threads or secret:
        report.add("ok" if secret else "MISSING", f"{PASSWORD_FILE} with {PASSWORD_SETTING}")
    state = seats_state(root, doc, secret)
    if state == "different":
        report.add("WRONG", f"{SEATS_HOST} is not what the seats file and the password give")
    elif threads or state == "complete":
        report.add("ok" if state == "complete" else "MISSING", SEATS_HOST)
    for who, p in doc["participants"].items():
        if not p["available"]:
            report.add("info", f"not available on threads: {p['label']}. {p['why']}")
    print("settings")
    env = root / ".env"
    if env.is_symlink() or not env.is_file():
        raise Refused(".env must be a plain file")
    pairs = settings(env.read_text("utf-8"))
    state, words = switch_state(pairs, doc)
    if not threads:
        report.add("ok" if state == "no" else "WRONG", "work threads are " + ("off" if state == "no" else "set in .env, and this check says they stay off"))
    elif state == "complete":
        report.add("ok", "ON  work threads, sending the owner's asks, the career mark: " + ", ".join(SWITCHES))
    elif state == "no":
        report.add("MISSING", "ON  work threads: " + ", ".join(SWITCHES))
    for word in words if threads else ():
        report.add("WRONG", word)
    for name, what in ALREADY_ON.items():
        fine = {v for k, v in pairs if k == name} == {"1"}
        report.add("ok" if fine else "MISSING", f"ON  {name} ({what})")
    live = running_settings()
    for name, what in OFF.items():
        where = [".env"] if any(k == name and is_on(v) for k, v in pairs) else []
        where += [c for c, env_pairs in live.items() if any(k == name and is_on(v) for k, v in env_pairs)]
        report.add("WRONG" if where else "ok", f"OFF {name} ({what})" + (": IT IS ON in " + ", ".join(where) if where else ""))
    if any(k == "MINIMOI_ENV" and v == "staging" for source in (pairs, live.get(PORTAL, ())) for k, v in source):
        report.add("WRONG", "MINIMOI_ENV says staging: that opens staging-only routes")
    if threads and state == "complete" and PORTAL in live and not set(wanted_switches(doc, None)) <= {k for k, _ in live[PORTAL]}:
        report.add("MISSING", "the running portal has not read the switches yet: recreate it")
    print("Master Craftsman's policy")
    policy = root / POLICY
    if not policy.is_file():
        report.add("MISSING", POLICY)
    else:
        granted = {m[1] for m in re.finditer(r'"([a-z_.]+)"', policy.read_text("utf-8"))}
        for name, what in POLICY_ON.items():
            report.add("ok" if name in granted else "MISSING", f"ON  {what}" + ("" if name in granted else ": comes with his own release"))
        for name, what in POLICY_OFF.items():
            report.add("WRONG" if name in granted else "ok", f"OFF {what}" + (": IT IS GRANTED" if name in granted else ""))
    print("not visible from here")
    report.add("info", "one session per thread, and work from a thread, are options of the connections on the Mac: check them there")
    code = report.code()
    say({0: "ready", 1: "something is missing", 2: "SOMETHING IS WRONG, see the lines that say so"}[code])
    return code


# ---- apply, back, rehearse ---------------------------------------------------------------------------------------------------

def guild_owner(db):
    """The guild steps run as the owner of the Guild's tables, as mc_prod_db_migrate.sh does, so nothing changes owner."""
    role = db.value("(SELECT tableowner FROM pg_tables WHERE schemaname = 'guild' AND tablename = 'mc_turn_barrier')")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise Refused("the owner of the Guild's tables can't be read")
    return role


def dump(path):
    """The live database as one file, mode 0600. Straight to disk: it may be larger than the host's free memory."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        done = docker("exec", POSTGRES, "pg_dump", "-U", "postgres", "-Fc", DB, timeout=1800, binary=True, stdout=handle)
        handle.flush()
        os.fsync(handle.fileno())
    with open(path, "rb") as handle:
        if done.returncode != 0 or handle.read(5) != b"PGDMP":
            path.unlink()
            raise Refused("the live database could not be copied; nothing was changed")


def copies(root):
    folder = root / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def stamp():
    return f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(2)}"


def backup(root):
    path = copies(root) / f"mm13-setup-{stamp()}.dump"
    dump(path)
    say(f"database copied to {path} ({path.stat().st_size // 1024} KB)")


def database_step(db, doc, name, secret, runs):
    """One forward database step. True when it changed something, False when it was done already."""
    pause = db.value(PAUSE)
    if name == "pause-both":
        if pause in ("both", "new"):
            return False
        db.step(name, "apply", sql_of(UP[name]), state=(PAUSE, "old"), role=guild_owner(db), files=UP[name])
    elif name == "pause-new":
        if pause == "new":
            return False
        if runs != "new":
            raise Refused(f"pause-new waits for the 1.3 portal; the one that runs is: {runs}. An older one could not record a pause after it")
        if pause != "both":
            raise Refused("apply pause-both first")
        db.step(name, "apply", sql_of(UP[name]), state=(PAUSE, "both"), role=guild_owner(db), files=UP[name])
    elif name == "joined-lines":
        if db.value(JOINED) == "yes":
            return False
        db.step(name, "apply", sql_of(UP[name]), state=(JOINED, "no"), role=guild_owner(db), files=UP[name])
    elif name == "threads":
        state, words = threads_state(db)
        if state == "complete":
            return False
        if state == "different":
            raise Refused("a work-thread record is there that is not this release's: " + "; ".join(words[:5]))
        db.step(name, "apply", sql_of(UP[name]), state=(THREADS_THERE, "no"), files=UP[name])
        state, words = threads_state(db)
        if state != "complete":
            raise Refused("the record was made but is not what was expected: " + "; ".join(words[:5]))
    elif name == "login":
        if secret is None:
            raise Refused(f"no {PASSWORD_FILE}: apply secret first")
        state, words = login_state(db, doc, secret)
        if state == "complete":
            return False
        if state == "different" or threads_state(db)[0] != "complete":
            raise Refused("; ".join(words) or "apply threads first")
        db.step(name, "apply", login_sql(doc, secret, state == "no"), state=(THREADS_THERE, "yes"), secret=True)
        state, words = login_state(db, doc, secret)
        if state != "complete":
            raise Refused("the login was made but is not what was expected: " + "; ".join(words))
    return True


def database_back(db, doc, name, runs):
    """One step back. True when it changed something."""
    if name == "pause-new":
        if db.value(PAUSE) != "new":
            return False
        lost = int(db.value("(SELECT count(*) - count(DISTINCT principal) FROM guild.mc_turn_barrier)"))
        db.step(name, "back", sql_of(DOWN[name]), state=(PAUSE, "new"), role=guild_owner(db), files=DOWN[name])
        if lost:
            say(f"{lost} paused chats beyond the oldest of each owner are no longer paused; their turns still say failed or unknown")
    elif name == "pause-both":
        if db.value(PAUSE) == "old":
            return False
        if runs in ("new", "unknown"):
            raise Refused("the portal that runs reads this column on every message. Start the older portal first; it works with the column there")
        db.step(name, "back", sql_of(DOWN[name]), state=(PAUSE, "both"), role=guild_owner(db), files=DOWN[name])
    elif name == "joined-lines":
        if db.value(JOINED) == "no":
            return False
        db.step(name, "back", sql_of(DOWN[name]), state=(JOINED, "yes"), role=guild_owner(db), files=DOWN[name])
    elif name == "login":
        login = doc["login"]
        if db.value(f"(SELECT count(*) FROM pg_roles WHERE rolname = '{login}')") == "0":
            return False
        entries = f"DELETE FROM work_threads.acts_for WHERE login = '{login}';" if db.value(THREADS_THERE) == "yes" else ""
        db.step(name, "back", f"{entries}\nDROP OWNED BY {login};\nDROP ROLE {login};",
                state=(f"(SELECT count(*)::text FROM pg_roles WHERE rolname = '{login}')", "1"), secret=True)
    elif name == "threads":
        if db.value(THREADS_THERE) == "no":
            return False
        if rows(db):
            raise Refused("the record holds work threads. Leave it: the older portal does not look at it. Only restoring the "
                          "database copy removes it, together with everything else written since")
        if db.value("(SELECT count(*) FROM work_threads.acts_for)") != "0":
            raise Refused("take login back first")
        db.step(name, "back", "DROP SCHEMA work_threads CASCADE;",
                state=("(SELECT count(*)::text FROM work_threads.work)", "0"))
    return True


def switch(root, doc, on, db):
    env = root / ".env"
    if env.is_symlink() or not env.is_file():
        raise Refused(".env must be a plain file")
    text = env.read_text("utf-8")
    state, words = switch_state(settings(text), doc)
    if state == ("complete" if on else "no"):
        return False
    if on:
        if state == "different":
            raise Refused("; ".join(words) + ". Take switch back, then apply it")
        secret = password(root)
        lacking = [name for name, state in (("threads", threads_state(db)[0]), ("login", login_state(db, doc, secret)[0]),
                                            ("seats", seats_state(root, doc, secret))) if state != "complete"]
        if lacking or portal() != "new":
            raise Refused("work threads can't be switched on yet: " + (f"not complete: {', '.join(lacking)}" if lacking else "the 1.3 portal does not run")
                          + ". With the switch on and any of it missing, every ask to an agent is refused")
    kept = copies(root) / f"env-before-mm13-switch-{stamp()}"
    write(kept, text)
    drop = re.compile(r"\s*(?:export\s+)?(" + "|".join(SWITCHES) + r")\s*=")
    lines = [line for line in text.splitlines() if not drop.match(line)]
    if on:
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        lines += [f"{k}={v}" for k, v in wanted_switches(doc, now).items()]
    write(env, "\n".join(lines) + "\n", like=env.stat())
    say(f"the earlier .env is kept as {kept.name}. Recreate the portal: it reads .env only then (README.md)")
    return True


def host_step(root, doc, name, forward, db):
    if name == "switch":
        return switch(root, doc, forward, db)
    path = root / (PASSWORD_FILE if name == "secret" else SEATS_HOST)
    if name == "secret" and forward:
        if password(root) is not None:
            return False
        if db.value(f"(SELECT count(*) FROM pg_roles WHERE rolname = '{doc['login']}')") != "0":
            raise Refused(f"{doc['login']} is there and its password file is not. Take login back, then apply secret and login")
        write(path, f"{PASSWORD_SETTING}={secrets.token_hex(32)}\n")
    elif name == "seats" and forward:
        secret = password(root)
        if secret is None:
            raise Refused(f"no {PASSWORD_FILE}: apply secret first")
        state = seats_state(root, doc, secret)
        if state == "complete":
            return False
        if state == "different":
            raise Refused(f"{SEATS_HOST} is there with other content. Take seats back, then apply it")
        write(path, seats_text(doc, secret))
    else:
        if not os.path.lexists(path):
            return False
        if name == "secret" and db.value(f"(SELECT count(*) FROM pg_roles WHERE rolname = '{doc['login']}')") != "0":
            raise Refused("take login back first: without this file nobody knows its password")
        path.unlink()
    return True


DATABASE_STEPS = ("pause-both", "joined-lines", "threads", "login", "pause-new")


def run(root, names, forward):
    """Every named step in order. It stops at the first refusal; the steps before it stay done and are named."""
    if os.environ.get("MM13_SETUP_APPROVED") != "1":
        raise Refused("this changes production: set MM13_SETUP_APPROVED=1 on the owner's word")
    doc, db, runs = plan(), Database(), portal()
    say(f"{'apply' if forward else 'back'} with the files of {revision()}; the portal that runs: {runs}")
    found = unexpected(db)
    if found:
        raise Refused("; ".join(found))
    if not forward and {"login", "seats", "secret", "threads"} & set(names) and "switch" not in names \
            and switch_state(settings((root / ".env").read_text("utf-8")), doc)[0] != "no":
        raise Refused("work threads are switched on; take switch back first and recreate the portal")
    if set(names) & set(DATABASE_STEPS):
        backup(root)
    for name in [s for s in (STEPS if forward else STEPS[::-1]) if s in names]:
        if name in DATABASE_STEPS:
            changed = database_step(db, doc, name, password(root), runs) if forward else database_back(db, doc, name, runs)
        else:
            changed = host_step(root, doc, name, forward, db)
        say(f"{name}: " + ("done" if changed else "nothing to do"))


def rehearse(root):
    """Never touches the live database: it is dumped, and everything else happens in the copy."""
    doc, live, copy = plan(), Database(), Database(REHEARSAL)
    image = docker("inspect", "--format", "{{.Config.Image}}", POSTGRES, timeout=30).stdout.strip()
    docker("rm", "-f", "-v", REHEARSAL)          # -v: its volume is a copy of production's data
    made = docker("run", "-d", "--pull", "never", "--name", REHEARSAL, "--network", "none", "-e", "POSTGRES_HOST_AUTH_METHOD=trust", image)
    if made.returncode != 0:
        raise Refused("the throwaway database could not be started")
    try:
        for _ in range(60):
            # By TCP: during its first start the image runs a temporary server that answers on the socket only.
            if docker("exec", REHEARSAL, "pg_isready", "-h", "127.0.0.1", "-U", "postgres", timeout=30).returncode == 0:
                break
            time.sleep(1)
        else:
            raise Refused("the throwaway database did not become ready")
        # The same owners as on production, without their passwords: ownership is what the guild steps depend on.
        roles = live.value("(SELECT coalesce(string_agg(quote_ident(rolname), ' '), '') FROM pg_roles WHERE rolname !~ '^pg_' AND rolname <> 'postgres')")
        docker("exec", "-i", REHEARSAL, "psql", "-U", "postgres", "-X", "-q", stdin="".join(f"CREATE ROLE {r};\n" for r in roles.split()))
        docker("exec", REHEARSAL, "createdb", "-U", "postgres", DB)
        taken = copies(root) / f"mm13-rehearsal-{stamp()}.dump"
        try:
            dump(taken)
            with open(taken, "rb") as handle:
                back = docker("exec", "-i", REHEARSAL, "pg_restore", "-U", "postgres", "--exit-on-error", "-d", DB, stdin=handle, timeout=1800, binary=True)
        finally:
            taken.unlink(missing_ok=True)
        if back.returncode != 0:
            raise Refused("the copy could not be loaded completely, so it proves nothing")
        found = unexpected(copy)
        if found:
            raise Refused("; ".join(found))
        start = (copy.value(PAUSE), copy.value(JOINED), copy.value(THREADS_THERE))
        say(f"copy loaded; pause {start[0]}, joined lines {start[1]}, threads {start[2]}")
        secret = secrets.token_hex(32)                 # for the copy only
        if copy.value(f"(SELECT count(*) FROM pg_roles WHERE rolname = '{doc['login']}')") != "0":
            copy._psql(f"ALTER ROLE {doc['login']} LOGIN NOINHERIT PASSWORD '{scram(secret)}';", False)
        order = DATABASE_STEPS

        def forward():
            for name in order:
                began = time.monotonic()
                changed = database_step(copy, doc, name, secret, "new")
                say(f"  {name}: {'done' if changed else 'nothing to do'} in {time.monotonic() - began:.1f} s")
                yield changed

        any(list(forward()))
        if any(list(forward())):
            raise Refused("a second run changed something")
        if start == ("old", "no", "no"):
            for name in order[::-1]:
                database_back(copy, doc, name, "none")
            if (copy.value(PAUSE), copy.value(JOINED), copy.value(THREADS_THERE)) != start:
                raise Refused("going back did not reach the state it started from")
            say("  back to where it started, and forward again:")
            any(list(forward()))
        say("rehearsal passed; the live database was only read")
    finally:
        docker("rm", "-f", "-v", REHEARSAL)          # -v: its volume is a copy of production's data


def main(argv=None):
    parser = argparse.ArgumentParser(prog="setup.py", description="MiniMoi 1.3 production setup. Read README.md beside this file.")
    parser.add_argument("--root", type=Path, default=Path("/opt/minimoi"), help=argparse.SUPPRESS)       # tests only
    sub = parser.add_subparsers(dest="mode", required=True)
    one = sub.add_parser("check")
    one.add_argument("--without-threads", action="store_true")
    sub.add_parser("rehearse")
    for mode in ("apply", "back"):
        sub.add_parser(mode).add_argument("steps", nargs="+", choices=STEPS, metavar="STEP")
    sub.add_parser("bundle").add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == "check":
            return check(args.root, not args.without_threads)
        if args.mode == "rehearse":
            return rehearse(args.root)
        if args.mode == "bundle":
            return bundle(args.file)
        return run(args.root, args.steps, args.mode == "apply")
    except Refused as exc:
        print(exc.args[0] if exc.args else f"mm13-setup: REFUSED: {exc.code_words}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
