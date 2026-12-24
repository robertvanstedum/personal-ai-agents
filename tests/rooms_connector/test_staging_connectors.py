"""The staging meeting connectors on the Mac (scripts/rooms/staging_connectors.py; specs/mm13-path2.md section 15).

No launch agent, no Keychain and no network: ``FakeMac`` stands in for launchctl and ``security``. The last tests run the real
connection program with a stand-in agent, and the real worker through the real portal door to a real Records.
"""
from __future__ import annotations

import hashlib
import json
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "guild" / "shop_floor"))
from rooms_helpers import records_app  # noqa: E402

from scripts.rooms import staging_connectors as S  # noqa: E402
from services.rooms_connector import keychain  # noqa: E402
from services.rooms_worker import transport_profile as T  # noqa: E402

STAGING = "https://dev.minimoi.ai/internal/records"
PRODUCTION_ADDRESSES = ["https://minimoi.ai/internal/records", "http://minimoi-records:18880", "http://127.0.0.1:18881",
                        "https://dev.minimoi.ai.evil.invalid/internal/records", STAGING + "/", "http://dev.minimoi.ai/internal/records"]


class FakeMac:
    """``subprocess.run`` for launchctl and security, with what they would remember."""

    def __init__(self):
        self.running, self.items, self.calls, self.refuse_start = set(), {}, [], set()

    def __call__(self, args, input=None, **_):
        self.calls.append((list(args), input))
        code, out = 0, ""
        if args[0] == "launchctl":
            label = args[-1].rsplit("/", 1)[-1].removesuffix(".plist")
            if args[1] == "bootstrap":
                code = 5 if label in self.refuse_start or label in self.running else 0
                if not code:
                    self.running.add(label)
            else:
                code = 0 if label in self.running else 113
                if args[1] == "bootout":
                    self.running.discard(label)
        elif args[1] == "-i":
            words = input.split()
            self.items[words[words.index("-s") + 1], words[words.index("-a") + 1]] = words[words.index("-w") + 1]
        else:
            key = (args[args.index("-s") + 1], args[args.index("-a") + 1])
            code = 0 if key in self.items else 44
            if args[1] == "delete-generic-password":
                self.items.pop(key, None)
            else:
                out = self.items.get(key, "") + "\n"
        return SimpleNamespace(returncode=code, stdout=out, stderr="")


@pytest.fixture
def place(tmp_path, monkeypatch):
    home = (tmp_path / "home").resolve()
    (home / "Library/LaunchAgents").mkdir(parents=True)
    fake = FakeMac()
    mac = S.Mac(home, run=fake, sleep=lambda s: None)
    binary = home / "agent"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o755)
    monkeypatch.setattr(S, "copy_code", lambda code, commit: code.mkdir(exist_ok=True))
    root = home / "minimoi-runtime/rooms-staging"
    pin = hashlib.sha256(binary.read_bytes()).hexdigest()
    said = []

    def docs(commit="c" * 40):
        return S.jobs(root, root / f"release-{commit[:12]}", "/usr/bin/python3", {a: (str(binary), pin) for a in S.AGENTS})

    def install(commit="c" * 40, **kw):
        S.install(mac, root, docs(commit), root / f"release-{commit[:12]}", commit, new_keys=kw.get("new_keys", False),
                  apply=kw.get("apply", True), say=said.append)
    return SimpleNamespace(home=home, fake=fake, mac=mac, root=root, binary=binary, pin=pin, docs=docs, install=install, said=said,
                           folder=home / "Library/LaunchAgents")


def files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


# ── what the jobs are ──
def test_the_four_jobs_are_staging_ones_with_their_own_places_and_production_s_rights(place):
    docs = place.docs()
    assert sorted(docs) == ["ai.minimoi.rooms-connection.claude-code.dev", "ai.minimoi.rooms-connection.codex.dev",
                            "ai.minimoi.rooms-managed.claude-code.dev", "ai.minimoi.rooms-managed.codex.dev"]
    for agent in S.AGENTS:
        env = docs[S.LABELS[agent, "connector"]]["EnvironmentVariables"]
        assert env["RECORDS_URL"] == STAGING and env["ROOMS_RECORDS_PROFILE"] == "staging" and env["ROOMS_TEAMMATE"] == agent
        assert env["ROOMS_CONNECTOR_KEYCHAIN"] == "minimoi_rooms_staging" and "ROOMS_CONNECTOR_SECRETS" not in env
        args = docs[S.LABELS[agent, "connection"]]["ProgramArguments"]
        assert args[args.index("--root") + 1] == env["ROOMS_MANAGED_LEDGER"] == str(place.root / "ledger")
        # A new session for each turn, no work requests, and nothing sent to the owner's phone about staging.
        assert "--thread-sessions" in args and "--no-telegram-backstop" in args and args[-2:] == ["run", "--start"]
        assert not {"--session-id", "--thread-id", "--create", "--relay-manifest"} & set(args) and not any(a.startswith("--work") for a in args)
    for doc in docs.values():
        assert doc["KeepAlive"] is True and doc["RunAtLoad"] is True
        assert "MINIMOI_THREAD_WORK" not in doc["EnvironmentVariables"]


def test_the_agents_rights_are_those_of_production_s_meeting_seats(place):
    from scripts.rooms import production_connector as P
    given = {"root": str(place.home / "production"), "release": str(ROOT), "python": "/usr/bin/python3", "jobs_root": str(place.home / "jobs"),
             "agents": {a: {"binary": str(place.binary), "sha256": place.pin} for a in S.AGENTS}}
    P.prepare(given)
    for agent, names in (("claude-code", ("--allowed-tools", "--permission-mode", "--max-budget-usd")), ("codex", ("--approval-policy", "--sandbox"))):
        theirs = P.manager_args(given, agent, initialize=agent == "codex")
        ours = place.docs()[S.LABELS[agent, "connection"]]["ProgramArguments"]
        assert [ours[ours.index(n) + 1] for n in names] == [theirs[theirs.index(n) + 1] for n in names]


# ── staging only ──
@pytest.mark.parametrize("address", PRODUCTION_ADDRESSES)
def test_no_other_address_than_staging_s_is_accepted(place, address):
    with pytest.raises(S.Refused, match="does not point at staging"):
        S.jobs(place.root, place.root / "release", "/usr/bin/python3", {a: (str(place.binary), place.pin) for a in S.AGENTS}, address)


def test_the_command_refuses_a_production_address_and_changes_nothing(place, monkeypatch, capsys):
    monkeypatch.setattr(S, "revision", lambda: "c" * 40)
    code = S.main(["install", "--apply", "--python", sys.executable, "--claude-bin", str(place.binary), "--codex-bin", str(place.binary),
                   "--records", "https://minimoi.ai/internal/records"], mac=place.mac)
    assert code == 2 and "does not point at staging" in capsys.readouterr().err
    assert files(place.folder) == {} and not place.fake.calls and not place.root.exists()


@pytest.mark.parametrize("name", ["ROOMS_RECORDS_PRODUCTION", "MINIMOI_THREAD_WORK"])
def test_a_launch_file_with_a_right_staging_does_not_have_is_refused(place, name):
    doc = place.docs()[S.LABELS["codex", "connector"]]
    doc["EnvironmentVariables"][name] = "1"
    with pytest.raises(S.Refused):
        S.check(doc)


@pytest.mark.parametrize("label", ["ai.minimoi.rooms-managed.codex", "ai.minimoi.production.rooms.codex.connector",
                                   "ai.minimoi.connection.codex.dev", "ai.minimoi.rooms-managed.mc.dev"])
def test_no_other_job_can_be_touched(place, label):
    for touch in (place.mac.plist, place.mac.stop, place.mac.start, place.mac.loaded):
        with pytest.raises(S.Refused, match="not one of the staging meeting jobs"):
            touch(label)
    assert not place.fake.calls


def test_the_other_jobs_on_the_mac_stay_as_they_are(place):
    for label in ("ai.minimoi.rooms-managed.codex", "ai.minimoi.connection.codex.dev", "ai.minimoi.production.rooms.codex.connector"):
        (place.folder / f"{label}.plist").write_bytes(b"theirs")
        place.fake.running.add(label)
    before, running = files(place.folder), set(place.fake.running)
    place.install()
    S.remove(place.mac, place.root, forget_keys=True, apply=True, say=place.said.append)
    assert files(place.folder) == before and place.fake.running == running
    named = {a[-1].rsplit("/", 1)[-1].removesuffix(".plist") for a, _ in place.fake.calls if a[0] == "launchctl"}
    assert named == set(S.LABELS.values())


def staging_env(**changes):
    env = {"ROOMS_RECORDS_PROFILE": "staging", "RECORDS_URL": STAGING, "ROOMS_CONNECTOR_KEYCHAIN": "minimoi_rooms_staging",
           "ROOMS_CONNECTOR_STATE": "/srv/rooms-staging/state", "ROOMS_MANAGED_LEDGER": "/srv/rooms-staging/ledger", **changes}
    return {k: v for k, v in env.items() if v is not None}


@pytest.mark.parametrize("change", [
    *({"RECORDS_URL": a} for a in PRODUCTION_ADDRESSES), {"RECORDS_URL": None}, {"ROOMS_RECORDS_PRODUCTION": "1"},
    {"ROOMS_CONNECTOR_KEYCHAIN": None}, {"ROOMS_CONNECTOR_KEYCHAIN": "minimoi_rooms_production"}, {"ROOMS_CONNECTOR_SECRETS": "/srv/keys"},
    {"ROOMS_MANAGED_LEDGER": None}, {"ROOMS_MANAGED_LEDGER": "/home/x/minimoi-staging/data/guild/agent_requests"},
    {"ROOMS_CONNECTOR_STATE": "relative"}, {"ROOMS_CONNECTOR_STATE": "/srv/../x"}])
def test_the_connector_itself_refuses_anything_but_staging(change):
    assert T.admit_runtime(staging_env(), kind="connector") == (STAGING, "staging")
    with pytest.raises(ValueError):
        T.admit_runtime(staging_env(**change), kind="connector")


def test_no_other_profile_reaches_staging_or_uses_its_keys():
    for profile in ("dev", "production", "production_internal"):
        with pytest.raises(ValueError):
            T.validate_endpoint(STAGING, profile)
    production = {"ROOMS_RECORDS_PROFILE": "production", "ROOMS_RECORDS_PRODUCTION": "1", "RECORDS_URL": "https://minimoi.ai/internal/records",
                  "ROOMS_CONNECTOR_SECRETS": "/srv/a", "ROOMS_CONNECTOR_STATE": "/srv/b"}
    assert T.admit_runtime(production, kind="connector")[1] == "production"
    with pytest.raises(ValueError, match="staging_only"):
        T.admit_runtime({**production, "ROOMS_CONNECTOR_KEYCHAIN": "minimoi_rooms_staging"}, kind="connector")
    with pytest.raises(ValueError):
        T.admit_runtime(staging_env(), kind="worker")


# ── install, again, and remove ──
def test_a_dry_run_changes_nothing(place):
    place.install(apply=False)
    S.remove(place.mac, place.root, forget_keys=True, apply=False, say=place.said.append)
    assert files(place.home) == {"agent": place.binary.read_bytes()} and not place.root.exists()
    assert place.fake.items == {} and place.fake.running == set()


def test_install_starts_the_jobs_and_a_second_one_changes_nothing(place):
    place.install()
    assert place.fake.running == set(S.LABELS.values())
    first, keys = files(place.folder), dict(place.fake.items)
    assert {plistlib.loads(v)["Label"] for v in first.values()} == set(S.LABELS.values())
    assert all((place.folder / name).stat().st_mode & 0o777 == 0o600 for name in first)
    assert place.root.stat().st_mode & 0o777 == 0o700
    place.fake.calls.clear()
    place.install()
    assert files(place.folder) == first and place.fake.items == keys
    assert not [a for a, _ in place.fake.calls if a[:2] in (["launchctl", "bootout"], ["launchctl", "bootstrap"]) or a[1] == "-i"]


def test_a_newer_commit_replaces_the_jobs_and_keeps_a_copy_and_the_keys(place):
    place.install()
    old, keys = files(place.folder), dict(place.fake.items)
    place.install("d" * 40)
    assert place.fake.items == keys and place.fake.running == set(S.LABELS.values())
    saved = {p.name: p.read_bytes() for p in (place.root / "backups").rglob("*.plist")}
    assert saved == old and not (place.root / "backups/before-first").exists()


def test_remove_puts_back_what_was_there_before_and_nothing_else(place):
    label = S.LABELS["codex", "connector"]
    (place.folder / f"{label}.plist").write_bytes(b"by hand")
    place.fake.running.add(label)
    place.install()
    place.install("d" * 40)
    S.remove(place.mac, place.root, forget_keys=False, apply=True, say=place.said.append)
    assert files(place.folder) == {f"{label}.plist": b"by hand"} and place.fake.running == {label}
    assert len(place.fake.items) == 4
    # A second removal does not take the file that was put back for one of its own.
    S.remove(place.mac, place.root, forget_keys=True, apply=True, say=place.said.append)
    assert files(place.folder) == {f"{label}.plist": b"by hand"} and place.fake.items == {}


def test_a_job_that_does_not_start_leaves_the_launch_file_as_it_was(place):
    label = S.LABELS["claude-code", "connection"]
    place.fake.refuse_start.add(label)
    with pytest.raises(S.Refused, match="did not start"):
        place.install()
    assert files(place.folder) == {} and place.fake.running == set()


def test_a_link_in_place_of_a_launch_file_is_refused(place):
    (place.folder / f"{S.LABELS['codex', 'connector']}.plist").symlink_to(place.binary)
    with pytest.raises(S.Refused, match="link"):
        place.install()


@pytest.mark.parametrize("where", ["minimoi-staging/rooms", "production"])
def test_a_folder_that_belongs_to_another_set_is_refused(place, where):
    root = place.home / where
    root.mkdir(parents=True)
    if where == "production":
        (root / "config.json").write_text("{}")
    with pytest.raises(S.Refused):
        S.folder(place.mac, str(root))


# ── the programs and the keys ──
def test_a_program_is_read_from_the_job_that_runs_it_and_a_changed_one_is_refused(place):
    label = S.PROGRAMS["codex"][0]
    args = ["python", "agent_connection.py", "--codex-bin", str(place.binary), "--codex-bin-sha256", place.pin, "run", "--start"]
    (place.folder / f"{label}.plist").write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": args}))
    assert S.program(place.mac, "codex", None) == (str(place.binary), place.pin)
    place.binary.write_text("#!/bin/sh\nexit 1\n")
    with pytest.raises(S.Refused, match="pinned"):
        S.program(place.mac, "codex", None)
    with pytest.raises(S.Refused, match="--claude-bin"):
        S.program(place.mac, "claude-code", None)
    (place.home / "link").symlink_to(place.binary)              # the connection refuses a linked program at every start
    with pytest.raises(S.Refused, match="absolute path"):
        S.program(place.mac, "claude-code", str(place.home / "link"))


def test_keys_stay_in_the_keychain_and_only_their_hashes_are_shown(place):
    place.install()
    values = list(place.fake.items.values())
    assert len(set(values)) == 4 and {k[0] for k in place.fake.items} == {"minimoi_rooms_staging"}
    everything = "\n".join(place.said) + "".join(v.decode("utf-8", "replace") for v in files(place.home).values())
    arguments = " ".join(word for args, _ in place.fake.calls for word in args)
    for value in values:
        assert value not in everything and value not in arguments
        assert hashlib.sha256(value.encode()).hexdigest() in everything
    place.install(new_keys=True)
    assert not set(values) & set(place.fake.items.values())


def test_a_key_that_cannot_be_read_counts_as_not_reachable_and_is_read_again():
    from services.rooms_worker.clients import Unavailable
    fake, now = FakeMac(), [0.0]
    read = keychain.reader("minimoi_rooms_staging", "codex.worker", run=fake, clock=lambda: now[0])
    with pytest.raises(Unavailable):
        read()
    fake.items["minimoi_rooms_staging", "codex.worker"] = "k" * 49
    assert read() == read() == "k" * 49 and len(fake.calls) == 2
    fake.items["minimoi_rooms_staging", "codex.worker"], now[0] = "n" * 49, keychain.CACHE_S + 1
    assert read() == "n" * 49


@pytest.mark.parametrize("code,data,words", [(200, {"teammates": ["codex"]}, "ok"), (200, {"teammates": ["mc"]}, "another agent"),
                                             (401, {}, "keys command"), (404, {}, "no door")])
def test_status_says_what_records_answers(place, code, data, words):
    place.install()

    class Records:
        def __init__(self, url, token, profile):
            assert (url, profile) == (STAGING, "staging") and token()

        def call(self, method, path):
            return code, data
    assert words in S.reach(place.mac, "codex", Records)
    assert S.status(place.mac, place.root, say=place.said.append, records=Records) is False       # no agent session is running


# ── with the real programs ──
def test_the_real_connection_accepts_the_job_and_is_ready_for_a_meeting(place):
    """The launch file's own command, with a stand-in agent that no turn starts. The connector's readiness check is the real one."""
    from services.rooms_connector.managed_runner import ManagedRunner
    for name in ("ledger", "workspaces/claude-code"):
        (place.root / name).mkdir(parents=True, mode=0o700)
    (place.home / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "test-only"}}))
    doc = S.jobs(place.root, ROOT, sys.executable, {a: (str(place.binary), place.pin) for a in S.AGENTS})[S.LABELS["claude-code", "connection"]]
    env = {**doc["EnvironmentVariables"], "HOME": str(place.home), "TMPDIR": str(place.home)}
    process = subprocess.Popen(doc["ProgramArguments"], cwd=doc["WorkingDirectory"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        runner, end = ManagedRunner(place.root / "ledger", "claude-code"), time.monotonic() + 20
        while not runner.ready() and process.poll() is None and time.monotonic() < end:
            time.sleep(0.1)
        ready = runner.ready()
    finally:
        process.terminate()
        said = process.communicate(timeout=20)[0]
    assert ready, said


class Door:
    """requests.Session for the worker: the real portal door, in front of the real Records."""

    def __init__(self, records):
        from flask import Flask
        from minimoi_portal import records_machine_bridge as B
        inner = records.test_client(use_cookies=False)

        class Upstream:
            def request(self, method, url, headers=None, data=None, **_):
                p = urlsplit(url)
                r = inner.open(p.path + (f"?{p.query}" if p.query else ""), base_url=f"{p.scheme}://{p.netloc}", method=method, headers=headers, data=data)
                return _Answer(r)
        portal = Flask("portal")
        env = {"MINIMOI_ROLE": "standby", "MINIMOI_RECORDS_MACHINE_BRIDGE": "1", "RECORDS_BACKEND": "http://minimoi-records:18880"}
        assert B.install_configured(portal, base_url="https://dev.minimoi.ai", environ=env, transport=Upstream())
        self.client, self.trust_env = portal.test_client(use_cookies=False), False

    def request(self, method, url, headers=None, data=None, **_):
        p = urlsplit(url)
        r = self.client.open(p.path + (f"?{p.query}" if p.query else ""), base_url=f"{p.scheme}://{p.netloc}", method=method, headers=headers, data=data)
        return SimpleNamespace(status_code=r.status_code, json=lambda: json.loads(r.data or b"{}"))


class _Answer:
    def __init__(self, r):
        self.status_code, self.headers, self.data = r.status_code, {"Content-Type": r.content_type}, r.data

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def iter_content(self, n):
        yield self.data


def test_an_agent_joins_and_answers_through_the_door_with_keys_records_never_saw(tmp_path):
    """Case E17 in small: approved by the owner, invited, joined, answered, and vouched for as a workshop agent."""
    from domains.records.approved_agents import room_members
    from domains.records.manage import provision_rooms
    from services.rooms_worker.clients import Records
    from services.rooms_worker.journal import TurnJournal
    from services.rooms_worker.worker import Worker
    app = records_app(tmp_path / "records")
    store = app.extensions["records_store"]
    provision_rooms(store, "codex", "Codex", tmp_path / "old")
    with store.connect() as db:
        db.execute("UPDATE teammates SET proven_at=? WHERE principal='codex'", ("2026-10-02T00:00:00+00:00",))
    member, work = "k" + "m" * 48, "k" + "w" * 48
    approve = store.approved_agents
    from domains.records.platform_access import AccessError
    hashes = keychain.digest(member), keychain.digest(work)
    with pytest.raises(AccessError, match="not switched this agent on"):
        approve.install_hashes("codex", *hashes)
    approve.change("robert", "codex", True)
    assert approve.install_hashes("codex", *hashes)["changed"] is True
    assert approve.install_hashes("codex", *hashes)["changed"] is False

    door = Door(app)
    relay = SimpleNamespace(ready=lambda: True, unready_reason=None, stop=lambda c: 200,
                            stream=lambda messages, user, correlation, admit=None, **_: (admit(), {"outcome": "done", "text": "42", "usage": None, "detail": "done"})[1])
    worker = Worker(Records(STAGING, lambda: work, session=door, profile="staging"), Records(STAGING, lambda: member, session=door, profile="staging"),
                    relay, TurnJournal(tmp_path / "journal"), teammate="codex", agent_id="codex", runtime="test")
    owner = app.test_client(use_cookies=False)
    key = {"Authorization": "Bearer " + (Path(store.root) / "owner-key.txt").read_text().strip()}

    def call(method, path, body=None):
        r = owner.open("/api/v1" + path, method=method, json=body, base_url="http://minimoi-records:18880",
                       headers={**key, "Idempotency-Key": str(uuid4())})
        assert r.status_code < 300, r.data
        return r.json
    worker.housekeeping()
    room = call("POST", "/rooms", {"title": "t", "purpose": "p", "mode": "meeting", "recording_acknowledged": True})["result"]["id"]
    call("POST", f"/rooms/{room}/invite", {"actor": "codex"})
    worker.housekeeping()
    with store.connect() as db:
        joined = {m["id"]: m.get("standing") for m in room_members(db, room)}
    assert joined["codex"] == "workshop_agent"
    call("POST", f"/rooms/{room}/events", {"body": "@Codex what is 17 plus 25?"})
    assert worker.run_once()
    said = [e["body"] for e in call("GET", f"/rooms/{room}")["events"] if e["actor"] == "codex" and e["kind"] == "message"]
    assert said == ["42"]
    # New keys: the old ones stop at once, and an earlier pair is never taken again.
    new = keychain.digest("k" + "x" * 48), keychain.digest("k" + "y" * 48)
    assert approve.install_hashes("codex", *new)["changed"] is True
    assert worker.work.call("GET", "/hosted-teammates")[0] == 401
    with pytest.raises(AccessError, match="used before"):
        approve.install_hashes("codex", *hashes)
