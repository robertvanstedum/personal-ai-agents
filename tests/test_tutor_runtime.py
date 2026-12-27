"""INIT-2026-0036 Language. Real listener admissions and recovery on disposable stores."""
from contextlib import closing, contextmanager
from dataclasses import replace
import http.client
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
from uuid import uuid4

import pytest
from werkzeug.serving import make_server

from test_tutor_api import postgres, signed, tutor
from core import names
from core.domain_operations.partner_tutor import PartnerTutor, TutorRequest
from core.domain_operations.partner_selection import ExchangeRead, NativeSelection
from core.domain_operations.tutor_returns import QUESTIONS, Turn
from core.mc_tools import binding, policy
from core.mc_tools.service import ToolService
from domains.cos.binding import BindingStore
from domains.cos.store.writer import StoreWriter
from domains.cos.tool_listener import create_app as cos_app
from services.mc_tools.listener import create_app as mc_app

TOKEN = "t" * 40
DIGEST = hashlib.sha256(TOKEN.encode()).hexdigest()
INSTANCE = "a" * 32
AUTH = {"Authorization": "Bearer " + TOKEN}
TEST_ENV = os.environ.get("MM15_SYNTHETIC_ENV", "dev")
EPOCH = str(uuid4())


@pytest.fixture(scope="module")
def ledger(postgres):
    root = Path(__file__).resolve().parents[1]
    with closing(postgres()) as conn, conn, conn.cursor() as cur:
        cur.execute("CREATE SCHEMA guild")
        cur.execute((root / "minimoi_portal/guild_ui/sql/001_floor_b1.sql").read_text())
        cur.execute((root / "minimoi_portal/guild_ui/sql/007_mc_turn_ledger.sql").read_text())
        cur.execute((root / "core/mc_domain_actions/sql/002_guest_proposals.sql").read_text())
        for name in ("004_action_receipts", "005_action_grants"):
            cur.execute((root / "core/minimoi_actions/sql" / (name + ".sql")).read_text())
        for path in sorted((root / "core/mc_tools/sql").glob("*.sql")):
            if int(path.name[:3]) <= 11 or int(path.name[:3]) in (22, 25):
                cur.execute(path.read_text())
        cur.execute((root / "core/minimoi_actions/sql/013_staging_environment.sql").read_text())
        binding.register_instance(conn, environment=TEST_ENV, instance_id=INSTANCE)
        binding.start_portal_epoch(conn, environment=TEST_ENV, epoch=EPOCH)
    # This fresh ledger starts numbering at one. Give it its own process
    # fence so an unrelated portal test's stopped claim cannot collide.
    from collections import OrderedDict
    from core.mc_tools import fence
    with pytest.MonkeyPatch.context() as local:
        local.setattr(fence, "_FENCED", OrderedDict())
        yield postgres


def _restore_database(socket):
    """Copy only the idle disposable test database. Never select an installed instance."""
    # Only the disposable test cluster can be selected. No installed DSN or PG settings.
    assert socket.startswith("/tmp/mm15-")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    options = ["-h", socket, "-p", "5432", "-U", "fixture"]
    database = "restore_" + uuid4().hex
    dump = subprocess.check_output(["pg_dump", *options, "-Fc", "-d", "postgres"], env=env)
    subprocess.run(["createdb", *options, database], check=True, env=env)
    subprocess.run(["pg_restore", *options, "--exit-on-error", "-d", database],
                   input=dump, check=True, env=env)
    return database


def _restore_host(root, ledger):
    """Verify a quiescent synthetic snapshot before reopening either partner on its restored data."""
    import psycopg2
    with closing(ledger()) as conn:
        socket = conn.get_dsn_parameters()["host"]
    database = _restore_database(socket)

    def inventory(path):
        return {p.relative_to(path): hashlib.sha256(p.read_bytes()).digest()
                for p in path.rglob("*") if p.is_file()}

    expected = inventory(root)
    assert {"cos-native", "mc-native", "cos", "mc"} <= {p.parts[0] for p in expected}
    assert {"sessions", "conversas_sessions"} & {p.parts[0] for p in expected}
    snapshot = root.with_name(root.name + "-private")
    shutil.copytree(root, snapshot)
    assert inventory(snapshot) == expected
    root.rename(root.with_name(root.name + "-offline"))
    shutil.copytree(snapshot, root)
    assert inventory(root) == expected
    return lambda: psycopg2.connect(host=socket, port=5432, dbname=database, user="fixture")


def _policy(folder, read_only):
    rule = dict(capability="tutor.save", version=1, actors=["mc"], origins=["owner_turn"],
                tier=2, approval="standing", source_requirement="current_owner_turn", handler="tutor_save_v1",
                verify="tutor_receipt_v1", undo=None, egress="none", max_operations_per_turn=10)
    read = dict(rule, capability="tutor.read", handler="tutor_read_v1", tier=1, approval="none", verify=None)
    doc = dict(schema=policy.SCHEMA, revision="fixture-1", rules=[read] if read_only else [read, rule])
    auth = dict(schema=policy.AUTHORITY_SCHEMA, revision=doc["revision"], digest=policy.digest_of(doc),
                approved_by="fixture", approved_at="synthetic", ref="offline")
    for name, data in (("policy", doc), ("authority", auth)):
        (folder / name).write_text(json.dumps(data))
    return policy.PolicySource(str(folder / "policy"), str(folder / "authority"))


def _runtime(seat, folder, connect, source, resume_run=None, *, renew=False, native_turn=None, network=False, read_only=False,
             audience="owner"):
    owner, conv, note = source[2:]
    run = resume_run or "chatcmpl_" + str(uuid4())
    instance = uuid4().hex if renew else INSTANCE
    if seat == "cos":
        user, agent, prefix, tool = "cos-confer:" + "0"*32, "cos-agent-a", "X-CoS-", "cos_tutor"
        db = folder / "bindings" / "live.db"

        def create(adapter):
            return cos_app(bindings=BindingStore(db, TEST_ENV), writer=StoreWriter(folder / "store", TEST_ENV),
                           token_sha256=DIGEST, wait_s=0, tutor_tool=adapter)
        if not resume_run:
            bindings = BindingStore(db, TEST_ENV)
            bindings.start_epoch(str(uuid4()))
            assert create(None).test_client().post("/internal/cos/v1/instance", json={"instance": instance},
                                                   headers=AUTH).status_code == 200
            assert bindings.record("turn-"+instance, principal=owner, origin="owner", scope="owner", audience=audience,
                                   agent_entry=agent, session_user=user, lifetime_s=600, owner_request_id=note,
                                   supersession_key=TEST_ENV + ":owner", source_ref={"conversation_id": conv, "turn_id": native_turn or note})
            assert bindings.attach_run("turn-"+instance, run)
    else:
        user, agent, prefix, tool = "guild-mc:" + "0"*32, "mc-chat", "X-MC-", "minimoi_tutor_save"
        installed = _policy(folder, read_only)
        def create(adapter):
            service = ToolService(connect, principal=owner, environment=TEST_ENV, policy=installed,
                                  isolated_runtime=True, tutor_tool=adapter)
            return mc_app(service, token_sha256=DIGEST)

        if renew:
            announced = create(None).test_client().post("/internal/mc/v1/instance",
                                                        json={"instance": instance}, headers=AUTH)
            assert announced.status_code == 200, announced.data
        with closing(connect()) as conn, conn, conn.cursor() as cur:
            if renew:
                binding.start_portal_epoch(conn, environment=TEST_ENV, epoch=str(uuid4()))
            cur.execute("SELECT instance_id FROM guild.mc_tool_runtime WHERE environment=%s", (TEST_ENV,))
            instance, = cur.fetchone()
            cur.execute("SELECT epoch::text FROM guild.mc_tool_portal_epoch WHERE environment=%s", (TEST_ENV,))
            epoch, = cur.fetchone()
        if not resume_run:
            with closing(connect()) as conn, conn, conn.cursor() as cur:
                binding.activate_policy(conn, environment=TEST_ENV, policy_version=installed.current()[0].version)
                generation = 2 if renew else 1
                if renew:
                    cur.execute("""UPDATE guild.mc_turn_ledger SET claim_generation=2, claim_token='renewed',
                        lease_until=now()+interval '120 seconds' WHERE principal=%s AND conversation_id=%s
                        AND note_request_id=%s AND state='claimed' AND claim_generation=1 RETURNING id""",
                                (owner, conv, note))
                else:
                    cur.execute("UPDATE guild.mc_turn_ledger SET state='answered', claim_token=NULL, lease_until=NULL")
                    cur.execute("""INSERT INTO guild.mc_turn_ledger (principal, conversation_id, note_request_id,
                        turn_request_id, kind, state, claim_token, claim_generation, lease_until)
                        VALUES (%s,%s,%s,%s,'typed','claimed','fixture',1, now() + interval '120 seconds') RETURNING id""",
                                (owner, conv, note, "note-" + note))
                lid = cur.fetchone()[0]
                assert binding.record(conn, ledger_id=lid, claim_generation=generation, principal=owner, conversation_id=conv,
                                      note_request_id=note, session_user=user, runtime_agent=agent,
                                      environment=TEST_ENV, portal_epoch=epoch)
                assert binding.attach_run(conn, ledger_id=lid, claim_generation=generation, run_id=run, environment=TEST_ENV)

    def call(adapter, operation="save", current=run, **extra):
        headers = {**AUTH, prefix+"Session": f"agent:{agent}:openai-user:{user}", prefix+"Agent": agent,
                   prefix+"Run": current, prefix+"Instance": instance, prefix+"Tool-Call": "call-"+uuid4().hex}
        route = "minimoi_tutor_read" if seat == "mc" and operation != "save" else tool
        if network:
            path = f"/internal/{seat}/v1/tools/{route}"
            body = json.dumps({"arguments": dict(operation=operation, **extra)})
            with make_server("127.0.0.1", 0, create(adapter)) as listener:
                thread = threading.Thread(target=listener.serve_forever, args=(0.01,), daemon=True)
                thread.start()
                try:
                    def send(token):
                        with closing(http.client.HTTPConnection("127.0.0.1", listener.server_port, timeout=5)) as conn:
                            conn.request("POST", path, body, {**headers, "Authorization": token,
                                                              "Content-Type": "application/json"})
                            response = conn.getresponse()
                            return response.status, response.read()
                    assert send("Bearer " + "x"*40)[0] in (401, 403)
                    status, payload = send(AUTH["Authorization"])
                    assert status == 200, payload
                    return json.loads(payload)
                finally:
                    listener.shutdown()
                    thread.join()
        response = create(adapter).test_client().post(f"/internal/{seat}/v1/tools/{route}", headers=headers,
                                                      json={"arguments": dict(operation=operation, **extra)})
        assert response.status_code == 200, response.data
        return response.get_json()
    return call, run


def _restart():
    """Run inside a new interpreter with the same bindings and no original turn text."""
    from core.domain_api.client import DomainClient, Endpoint
    from core.domain_api.contract import KeyProfile
    from core.domain_operations.partner_tutor import PendingSave
    from core.domain_operations.tutor_api import TutorClient
    config = json.load(sys.stdin)
    source = tuple(config["source"])
    seat, _, owner, _, _ = source
    language = config["language"]
    folder = Path(config["folder"])
    profile = KeyProfile(config["credential_id"], owner, seat, TEST_ENV, language,
                         frozenset(f"{language}.tutor.{action}" for action in ("save", "read", "review", "word")),
                         bytes.fromhex(config["key"]), numeric_user_id=71, installation=config["installation"])
    partner = TutorClient(DomainClient(profile, Endpoint(language, "127.0.0.1", config["port"]), version="2"))
    approved = {source: PendingSave(config["installation"], config["intent"])}
    adapter = PartnerTutor(folder / seat, {language: partner}, lambda *key: approved.get(key))

    def connect():
        import psycopg2
        return psycopg2.connect(host=config["socket"], port=5432, dbname=config["database"], user="fixture")

    stale, _ = _runtime(seat, folder, connect, source, config["run"])
    if config["renew"]:
        call, _ = _runtime(seat, folder, connect, source, renew=True)
        assert stale(adapter)["status"] == "refused"
    else:
        call = stale
    print(json.dumps(call(adapter)))


@pytest.fixture
def runtime(request, tmp_path, signed, tutor):
    read_only = request.param == "mc-read"
    seat = "mc" if read_only else request.param
    client, select, registry, profiles, app, exchange = signed
    source = (seat, TEST_ENV, names.principal(), "conv-"+uuid4().hex, "req-"+uuid4().hex)
    connect = request.getfixturevalue("ledger") if seat == "mc" else None
    call, run = _runtime(seat, tmp_path, connect, source, read_only=read_only)
    item = select(seat)
    folder = tmp_path / seat
    port = None
    if os.environ.get("MM15_TEST_HTTP") == "1":
        http = make_server("127.0.0.1", 0, app)
        worker = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        port = http.server_port

    def adapter(selected=item, lose=False, operation="save", word=None):
        partner = client(seat, None, port) if port else client(seat)
        send = partner.client.exchange
        def lost(*args):
            send(*args)
            raise TimeoutError
        if lose:
            partner.client.exchange = lost
        retained = TutorRequest(operation, selected, word)
        if operation == "save":
            retained = NativeSelection(selected.origin.installation, selected.language, ("prompt", "answer"),
                                       selected.reason, selected.review_requested, selected.topic, selected.target)
        rows = {source[-1]: Turn(source[-1], "owner", "Please save this exchange for Draft email or different"),
                "prompt": replace(selected.turns[0], turn_id="prompt"),
                "answer": replace(selected.turns[1], turn_id="answer")}
        def read(*key):
            return rows.get(key[-1]) if key[:-1] == source else None
        def lookup(*key):
            if key == source and selected.origin.principal == source[2]:
                return retained
        return PartnerTutor(folder, {item.language: partner}, lookup, read_turn=read)

    def restart(pending, *, renew=False, restore_db=False):
        if not port:
            return call(adapter())
        socket = None
        if connect:
            with closing(connect()) as conn:
                socket = conn.get_dsn_parameters()["host"]
        database = "postgres"
        if restore_db and connect:
            database = _restore_database(socket)
        config = dict(folder=str(tmp_path), source=source, run=run, socket=socket, port=port, renew=renew,
                      database=database,
                      credential_id=profiles[seat].key_id, key=profiles[seat].secret.hex(), language=item.language,
                      installation=item.origin.installation, intent=pending["intent"])
        code = "import sys; sys.path.insert(0, 'tests'); from test_tutor_runtime import _restart; _restart()"
        result = subprocess.run([sys.executable, "-B", "-c", code], input=json.dumps(config), text=True,
                                cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, timeout=20, check=True)
        return json.loads(result.stdout)

    try:
        yield call, adapter, folder, item, restart
    finally:
        if port:
            http.shutdown()
            worker.join()
            http.server_close()


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_runtime_recovery(runtime, tutor, signed, request):
    call, adapter, folder, item, restart = runtime
    provider = tutor[2]
    assert call(adapter(lose=True))["status"] == "unknown"
    provider.assert_called_once()
    journal, = folder.glob("*.json")
    pending = json.loads(journal.read_text())
    identities = json.loads(next((folder / "identities").glob("*.json")).read_text())
    selection = pending.pop("selection")
    assert selection["origin"]["conversation_id"] == identities["conversation"]
    assert selection["turns"][1]["turn_id"] == identities["turns"]["answer"]["id"]
    assert selection["requesting_turn"] == next(row["id"] for key, row in identities["turns"].items()
                                               if key.startswith("req-"))
    assert set(pending) == {"operation_id", "intent"}
    assert call(adapter(replace(item, reason="different")))["code"] == "selection_changed"
    result = restart(pending)
    assert result["status"] == "done", result
    data = result["data"]
    assert data["receipt"]["replayed"] and data["receipt"]["operation_id"] == pending["operation_id"]
    assert data["feedback"] is None and data["review"] == "reviewed"
    assert json.loads(journal.read_text()) == dict(pending, receipt=dict(reference=data["reference"],
                                                                        session_id=data["session_id"]))
    if item.origin.partner == "cos":
        with closing(sqlite3.connect(folder.parent / "bindings/live.db")) as db:
            rows = db.execute("SELECT receipt_id FROM calls WHERE command_id=?", (pending["operation_id"],))
            assert rows.fetchall() == [(data["receipt"]["target_ref"],)]
    else:
        with closing(request.getfixturevalue("ledger")()) as conn, conn.cursor() as cur:
            cur.execute("SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s", (pending["operation_id"],))
            assert cur.fetchall() == [("verified",)]
            cur.execute("SELECT outcome FROM guild.mc_tool_evidence WHERE operation_id=%s", (pending["operation_id"],))
            assert cur.fetchall() == [({"reference": data["reference"]},)]
    signed[2].replace([])
    assert call(adapter())["status"] == "unknown"
    provider.assert_called_once()


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_runtime_denials(runtime, tutor):
    call, adapter, folder, item, restart = runtime
    assert call(None)["status"] == "refused"
    assert call(adapter(), current="chatcmpl_"+str(uuid4()))["status"] == "refused"
    assert call(adapter(), operation_id=str(uuid4()))["status"] == "refused"
    assert call(adapter(), operation="practice")["status"] == "refused"
    assert call(adapter(replace(item, origin=replace(item.origin, principal="different"))))["status"] == "refused"
    assert not folder.exists()
    tutor[2].assert_not_called()


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_runtime_cross_partner_practice(runtime, tutor, signed):
    call, adapter, folder, item, _ = runtime
    client, selection = signed[:2]
    other = "cos" if item.origin.partner == "mc" else "mc"
    assert client(other).submit(selection(other)).receipt["actor"] == other
    answer = call(adapter(operation="practice"), operation="practice")
    assert answer["data"] == {"question": QUESTIONS[item.language, item.topic]}
    assert item.target not in answer["data"]["question"]
    assert not folder.exists()


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_runtime_word(runtime, tutor, monkeypatch, request):
    call, adapter, folder, item, _ = runtime
    store, _, _, server, _ = tutor
    headers = {"X-Minimoi-Auth-Id": "71", "X-Minimoi-User-Tier": "owner"}
    page = server.app.test_client()
    if item.language == "german":
        import german_domain as de
        monkeypatch.setattr(de, "_PHRASEBOOK_FILE", store.root / "config/phrasebook.json")
        path, phrase = "/api/", "in Kauf nehmen"
    else:
        monkeypatch.setattr(server, "_db_conn", request.getfixturevalue("postgres"))
        # Re-saving a hidden Portuguese word only updates its translation.
        path = "/api/pt/"
        phrase = "levar em conta" if item.origin.partner == "cos" else "ter em mente"
    response = page.post(path + "save-phrase", headers=headers,
                         json={item.language: phrase, "english": "fixture", "context_sentence": "private"})
    assert response.status_code == 200
    word = (response.get_json()["id"] if item.language == "german"
            else next(r["id"] for r in server._get_vocabulary(71) if r[item.language] == phrase))
    tool = adapter(operation="word", word=word)
    answer = call(tool, operation="word")
    assert answer["data"].get("word", {}).get(item.language) == phrase, answer
    assert "private" not in str(answer)
    assert page.post(path + "phrase-hide", headers=headers, json={"id": word}).get_json()["ok"]
    assert call(tool, operation="word")["data"] == {"word": None}
    assert not folder.exists()


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_no_new_save_on_reconciliation(runtime, tutor):
    call, adapter, folder, item, _ = runtime
    disconnected = adapter()
    def offline(*args):
        raise TimeoutError
    disconnected.clients[item.language].client.exchange = offline
    assert call(disconnected)["status"] == "unknown"
    assert call(adapter())["status"] == "unknown"
    journal, = folder.glob("*.json")
    journal.write_text("{")
    assert call(adapter())["status"] == "unknown"
    assert journal.read_text() == "{"
    assert not list(tutor[0].root.glob("sessions/*.json"))
    assert not list(tutor[0].root.glob("conversas_sessions/*.json"))
    tutor[2].assert_not_called()


@pytest.mark.parametrize("seat,other", [("cos", "mc"), ("mc", "cos")])
def test_native_selection_find_open(tmp_path, signed, tutor, ledger, seat, other, request, monkeypatch):
    from datetime import datetime, timezone
    from core import platform_ids
    from core.domain_operations import tutor_sessions
    from core.domain_operations.return_context import Reference

    client, _, _, _, app, _ = signed
    store, sample, provider, _, corrected = tutor
    language, installation = store.language, store.installation
    port = None
    if os.environ.get("MM15_TEST_HTTP") == "1":
        http = make_server("127.0.0.1", 0, app)
        worker = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        port = http.server_port
        def stop():
            http.shutdown()
            worker.join()
            http.server_close()
        request.addfinalizer(stop)

    # Even a tied wall clock must leave a unique first and latest.
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(tutor_sessions, "datetime", Fixed)
    original = sample.turns[-1].text
    transcript = {"example": Turn("example", seat, "Try it yourself"),
                  "attempt": Turn("attempt", "owner", original)}

    runs = {}
    prefix = uuid4().hex
    def invoke(actor, choice, note, conv="native-chat", **extra):
        note = prefix + note
        folder = tmp_path / actor / ("run-" + note)
        folder.mkdir(exist_ok=True, parents=True)
        source = (actor, TEST_ENV, names.principal(), conv, note)
        call, runs[source] = _runtime(actor, folder, ledger, source, runs.get(source))
        partner = client(actor, None, port) if port else client(actor)
        rows = {note: Turn(note, "owner", "Please " + choice.operation + " for Recruiter email and Second draft")}
        if actor == seat:
            rows.update(transcript)
        def read(*key):
            return rows.get(key[-1]) if key[:-1] == source else None
        adapter = PartnerTutor(tmp_path / actor, {language: partner}, lambda *k: choice if k == source else None,
                               read_turn=read)
        answer = call(adapter, operation=choice.operation, **extra)
        return answer

    save = NativeSelection(installation, language, ("example", "attempt"), "Recruiter email", True)
    first = invoke(seat, save, "first")
    assert first["status"] == "done", first
    a = first["data"]["reference"]
    replay = invoke(seat, save, "first")
    assert replay["data"]["receipt"]["replayed"] and replay["data"]["reference"] == a
    b = invoke(seat, replace(save, reason="Second draft"), "second")["data"]["reference"]
    assert a != b
    assert provider.call_count == 2
    transcript["attempt"] = Turn("attempt", "owner", "changed wording")
    assert invoke(seat, save, "third")["code"] == "source_unavailable"
    assert invoke(seat, replace(save, turns=("missing",)), "fourth")["status"] == "refused"

    find = ExchangeRead(installation, language, "find", original.upper())
    def lookup(choice):
        answer = invoke(other, choice, uuid4().hex)
        assert answer["status"] == "done", answer
        return answer["data"]
    hits = lookup(find)
    assert [r["reference"] for r in hits["matches"]] == [a, b]
    assert hits["message"] == "Which exchange?"
    assert original not in str(hits) and corrected not in str(hits)
    assert [r["reason"] for r in hits["matches"]] == ["Recruiter email", "Second draft"]
    assert lookup(replace(find, query="recruiter"))["matches"] == hits["matches"][:1]
    assert lookup(replace(find, which="first"))["matches"] == hits["matches"][:1]
    assert lookup(replace(find, which="latest", query=""))["matches"] == hits["matches"][1:]
    def opening(ref):
        return ExchangeRead(installation, language, "open", reference=Reference(**ref))
    opened = lookup(opening(a))["exchange"]
    second = lookup(opening(b))["exchange"]
    assert opened["conversation_id"] == second["conversation_id"]
    assert opened["requesting_turn"] != second["requesting_turn"]
    assert opened["turns"] == second["turns"]
    assert opened["saved_at"] == second["saved_at"]
    platform_ids.parse(opened["conversation_id"], "cnv")
    platform_ids.parse(opened["requesting_turn"], "trn")
    for t in opened["turns"]:
        platform_ids.parse(t["turn_id"], "trn")
    assert [t["speaker"] for t in opened["turns"]] == [seat, "owner"]
    correction, = opened["feedback"]["corrections"]
    assert correction["turn_id"] == opened["turns"][1]["turn_id"]
    assert correction["original"] == original and correction["correction"] == corrected
    assert correction["explanation"] and opened["review"] == "reviewed"
    assert "operation_id" not in opened
    assert invoke(other, find, "forged", reference=a)["status"] == "refused"
    app.config["allow_exchange"] = lambda p, r: r.exchange_id != a["platform_id"]
    assert lookup(find)["matches"] == hits["matches"][1:]
    missing = lookup(opening(dict(a, platform_id=platform_ids.make("exc"))))
    assert lookup(opening(a)) == missing == lookup(replace(find, query="recruiter"))
    assert missing == {"message": "Not found, or not available to you."}
    checks = iter([True, False])
    app.config["allow_exchange"] = lambda p, r: next(checks)
    assert lookup(opening(b)) == missing
    assert provider.call_count == 2
    maps = [json.loads(next((tmp_path / actor / "identities").glob("*.json")).read_text()) for actor in (seat, other)]
    assert maps[0]["conversation"] != maps[1]["conversation"]
    assert original not in str(maps)


class _ActiveTurns:
    """Local test harness only. Pin each HTTP request to one active listener call.

    Never reuse a stopped registration, even when an identical retry arrives.
    Host checks read native stores, so do not hold the registry lock during them.
    """

    def __init__(self, app):
        self.lock = threading.Lock()
        self.calls = {}
        app.config.update(bound=self.current, current=self.current, chosen=self.selection)

    @contextmanager
    def register(self, host, stopped):
        token = object()
        key = (host.source.seat, host.conversation, host.asking)
        with self.lock:
            if key in self.calls:
                raise ValueError("turn already registered")
            self.calls[key] = (token, host, stopped)
        try:
            yield
        finally:
            with self.lock:
                del self.calls[key]

    def _resolve(self, ctx):
        from flask import request
        pinned = request.environ.get("minimoi.tutor_call")
        with self.lock:
            active = tuple(self.calls.values())
        if pinned is None:
            matches = [call for call in active if call[1].source.seat == ctx.profile.actor
                       and call[1].permits(ctx)]
            if len(matches) != 1:
                return None
            pinned = request.environ["minimoi.tutor_call"] = matches[0]
        token, host, stopped = pinned
        if stopped.is_set() or not host.permits(ctx):
            return None
        with self.lock:
            if any(call[0] is token for call in self.calls.values()):
                return host
        return None

    def current(self, ctx):
        return self._resolve(ctx) is not None

    def selection(self, ctx, item):
        host = self._resolve(ctx)
        return host is not None and host.selection(ctx, item)


@pytest.mark.parametrize("writer,reader", [("mc", "cos"), ("cos", "mc")])
@pytest.mark.parametrize("network", [False, True, "private"])
def test_native_transcript_access(tmp_path, monkeypatch, signed, tutor, ledger, writer, reader, network, request):
    """Exercise native access and, over HTTP, require fresh host grants after a verified restore."""
    from domains.cos import history
    from minimoi_portal.guild_ui.conversations import ConversationStore
    from minimoi_portal.guild_ui.stores import Author, FloorStores, MASTER_CRAFTSMAN, GUILD_PLATFORM
    from core.domain_operations.return_context import Reference
    from core.domain_operations.tutor_sources import CosTurns, McTurns, TutorSource

    client, _, registry, profiles, app, _ = signed
    turns = _ActiveTurns(app)
    if network:
        if os.environ.get("MM15_TEST_HTTP") != "1":
            pytest.skip("Requires isolated HTTP listeners")
        http = make_server("127.0.0.1", 0, app, threaded=True)
        worker = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        def stop():
            http.shutdown()
            worker.join()
            http.server_close()
        request.addfinalizer(stop)
    store, sample, provider, server, corrected = tutor
    owner = names.principal()
    install, language = store.installation, store.language
    monkeypatch.setattr(history.push_raise, "reply_saved", lambda *a: None)
    cos = history.History(tmp_path / "cos-native", TEST_ENV)
    cid = cos.create("Tutor test")["conversation_id"]
    mc = ConversationStore(str(tmp_path / "mc-native"), base_floor="shop")
    conv, _ = mc.create(owner, key=uuid4().hex)
    floor = FloorStores(lambda: "fixture", connect=lambda url: ledger(), floor="shop")
    notes = floor.for_floor(conv["notes_floor"])
    author = Author(owner, "owner", "Owner")
    ids = {"cos": cid, "mc": conv["id"]}
    grants = {(writer, ids[writer]), (reader, ids[writer]), (reader, ids[reader])}
    def allowed(actor, conversation):
        return (actor, conversation) in grants
    sources = {actor: TutorSource(tmp_path / actor, install, actor, native, allowed, environment=TEST_ENV)
               for actor, native in [("cos", CosTurns(cos)), ("mc", McTurns(mc, floor, owner))]}
    app.config["allow_exchange"] = sources[writer].can_open

    private = network == "private"
    if private:
        import socket
        port = {"german": 8767, "portuguese": 8770}[language]
        def bind(caller, destination, enabled):
            return caller.bind({language: profiles[writer]}, {language: destination}, 71, lambda *a: None,
                               staging_network=enabled)
        for destination, enabled in [(port + 1, True), (port, "true")]:
            with pytest.raises(ValueError):
                bind(sources[writer], destination, enabled)
        if TEST_ENV != "staging":
            with pytest.raises(ValueError):
                bind(sources[writer], port, True)
            return
        # Exercise real signatures and HTTP without resolving a real deployment during tests.
        original_resolve = socket.getaddrinfo
        def isolated(host, number, *args, **kwargs):
            if host == "minimoi-" + language:
                assert number == port
                return original_resolve("127.0.0.1", http.server_port, *args, **kwargs)
            assert host in ("127.0.0.1", "localhost")
            return original_resolve(host, number, *args, **kwargs)
        monkeypatch.setattr(socket, "getaddrinfo", isolated)

    def say(actor, text, reply=None):
        key = "t-" + uuid4().hex
        if actor == "cos":
            cos.begin(dict(schema="minimoi.cos.send/1", conversation_id=cid, turn_id=key, text=text, channel="web"))
            if reply:
                cos.answer(cid, key, reply)
        else:
            assert notes.add_note(key, text, author).outcome == "kept"
            if reply:
                assert notes.add_note("reply/"+key, reply, MASTER_CRAFTSMAN).outcome == "kept"
        return key

    def invoke(actor, text, selection, *, approved=None, stopped=False):
        note = say(actor, text)
        # Use distinct request and message IDs just as a UUID sent to CoS becomes a t- turn.
        request_key = str(uuid4()) if actor == "cos" else note
        source = (actor, TEST_ENV, owner, ids[actor], request_key)
        folder = tmp_path / ("runtime-" + uuid4().hex)
        folder.mkdir()
        call, _ = _runtime(actor, folder, ledger, source, native_turn=note, network=network)
        def lookup(*key):
            return selection if key == source else None
        if network:
            adapter = sources[actor].bind({language: profiles[actor]}, {language: port if private else http.server_port},
                                          71, lookup, staging_network=private)
        else:
            adapter = PartnerTutor(tmp_path / actor, {language: client(actor)}, lookup, read_turn=sources[actor].read)
        from core.domain_operations.tutor_sources import HostRequest
        host = HostRequest(sources[actor], ids[actor], note, request_key, approved or selection)
        stop_event = threading.Event()
        if stopped:
            stop_event.set()
        class Bound:
            """Keep approval within the listener's admitted call, across real loopback HTTP."""
            def serve(self, seat, bound, *args, **kwargs):
                if seat == 'cos':
                    assert bound.owner_request_id == request_key and bound.source_ref['turn_id'] == note
                    assert bound.source_ref['conversation_id'] == ids[actor]
                else:
                    assert bound.conversation_id == ids[actor] and bound.note_request_id == note
                assert seat == actor and bound.principal == owner and bound.environment == TEST_ENV
                with turns.register(host, stop_event):
                    return adapter.serve(seat, bound, *args, **kwargs)
        result = call(Bound(), operation=selection.operation)
        if actor == "cos":
            cos.answer(cid, note, "Done")
        return result

    original = sample.turns[-1].text
    prompt = say(writer, "Start", "Try a sentence")
    attempt = say(writer, original, "Thanks")
    save = NativeSelection(install, language, ("reply/"+prompt, attempt), "Supplier draft", True)
    if network:
        save = replace(save, topic=sample.topic, target=sample.target)
    assert invoke(writer, "Save for Supplier draft", save, approved=replace(save, review_requested=False))["status"] != "done"
    assert invoke(writer, "Save for Supplier draft", save, approved=replace(save, turns=save.turns[::-1]))["status"] != "done"
    assert invoke(writer, "Save for Supplier draft", save, approved=replace(save, turns=(attempt, attempt)))["status"] != "done"
    assert invoke(writer, "Save for Supplier draft", save, approved=replace(save, work_id="wrong"))["status"] != "done"
    assert invoke(writer, "Save for Supplier draft", save, stopped=True)["status"] != "done"
    # Hold the review open while the other partner completes an independent
    # search. The reader leaving must not clear the writer's live approval.
    from concurrent.futures import ThreadPoolExecutor
    reviewing, resume = threading.Event(), threading.Event()
    def pause_review(*args, **kwargs):
        reviewing.set()
        assert resume.wait(12)
        return provider.return_value

    provider.side_effect = pause_review
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(invoke, writer, "Save for Supplier draft", save)
        try:
            assert reviewing.wait(10)
            unrelated = ExchangeRead(install, language, "find", "unrelated subject")
            result = invoke(reader, "Find unrelated subject", unrelated)
            assert result["status"] == "done", result
            assert result["data"] == {"message": "Not found, or not available to you."}
            assert not pending.done()
        finally:
            resume.set()
        saved = pending.result(timeout=12)
    provider.side_effect = None
    assert saved["status"] == "done", saved
    reference = Reference(**saved["data"]["reference"])
    if language == "portuguese":
        for i in range(101):
            server._pt_save_conversas_session(71, {"id": "fixture-"+str(i), "user_id": 71, "source": "html"})
    find = ExchangeRead(install, language, "find", "supplier draft")
    assert invoke(reader, "Find supplier draft", find, approved=replace(find, query="unrelated"))["status"] != "done"
    hit = invoke(reader, "Find supplier draft", find)
    assert hit["data"]["matches"][0]["reference"] == saved["data"]["reference"], hit
    opening = ExchangeRead(install, language, "open", reference=reference)
    if network:
        for bad in (profiles[writer], replace(profiles[reader], numeric_user_id=72),
                    replace(profiles[reader], environment="prod"), replace(profiles[reader], enabled=False)):
            with pytest.raises(ValueError):
                sources[reader].bind({language: bad}, {language: http.server_port}, 71, lambda *k: opening)
        page = server.app.test_client()
        if language == "german":
            import german_domain as de
            monkeypatch.setattr(de, "_PHRASEBOOK_FILE", store.root / "config/phrasebook.json")
            path = "/api/"
        else:
            monkeypatch.setattr(server, "_db_conn", ledger)
            path = "/api/pt/"
        phrase = sample.target + " " + uuid4().hex[:6]
        response = page.post(path + "save-phrase", headers={"X-Minimoi-Auth-Id": "71", "X-Minimoi-User-Tier": "owner"},
                             json={language: phrase, "english": "fixture", "context_sentence": "private"})
        assert response.status_code == 200
        word = (response.get_json()["id"] if language == "german"
                else next(r["id"] for r in server._get_vocabulary(71) if r[language] == phrase))
        ledger = _restore_host(tmp_path, ledger)
        if language == "portuguese":
            monkeypatch.setattr(server, "_db_conn", ledger)
        cos = history.History(tmp_path / "cos-native", TEST_ENV)
        mc = ConversationStore(str(tmp_path / "mc-native"), base_floor="shop")
        floor = FloorStores(lambda: "fixture", connect=lambda url: ledger(), floor="shop")
        notes = floor.for_floor(conv["notes_floor"])
        sources = {"cos": replace(sources["cos"], reader=CosTurns(cos)),
                   "mc": replace(sources["mc"], reader=McTurns(mc, floor, owner))}
        app.config["allow_exchange"] = sources[writer].can_open
        grants.remove((reader, ids[reader]))
        assert invoke(reader, "Revoked", opening)["status"] == "refused"
        grants.add((reader, ids[reader]))
        registry.replace([profiles[writer]])
        assert invoke(reader, "Expired", opening)["status"] != "done"
        profiles[reader] = replace(profiles[reader], secret=os.urandom(32))
        registry.replace(list(profiles.values()))
        assert invoke(reader, "Find restored", find)["data"] == hit["data"]
        lookup = ExchangeRead(install, language, "word", word_id=word)
        for actor in (reader, writer):
            assert invoke(actor, "Look up the word", lookup, approved=replace(lookup, word_id="other"))["status"] != "done"
            entry = invoke(actor, "Look up the word", lookup)["data"]
            assert entry["word"][language] == phrase and "private" not in str(entry)
        practice = ExchangeRead(install, language, "practice", topic=sample.topic)
        assert invoke(reader, "Practice", practice)["data"] == {"question": QUESTIONS[language, sample.topic]}
        grants.remove((reader, ids[writer]))
        assert invoke(reader, "Practice again", practice)["data"] == {"question": None}
        grants.add((reader, ids[writer]))
    other_ref = replace(reference, platform_id="different")
    assert invoke(reader, "Open it", opening, approved=replace(opening, reference=other_ref))["status"] != "done"
    result = invoke(reader, "Open it", opening)["data"]["exchange"]
    assert [t["speaker"] for t in result["turns"]] == [writer, "owner"]
    assert result["turns"][1]["text"] == original
    assert result["feedback"]["corrections"][0]["correction"] == corrected
    from core.partner_identities import backup_map, restore_map
    from utils import credential_scrub
    source_root = tmp_path / writer
    backup = tmp_path / "private-snapshot.json"
    backup_map(source_root, result["conversation_id"], backup)
    mapping, = (source_root / "identities").glob("*.json")
    mapping.rename(tmp_path / "lost-map")
    assert invoke(writer, "Save for Supplier draft", save)["code"] == "identity_restore_required"
    assert not mapping.exists()
    restore_map(source_root, backup)
    (source_root / "identities" / "unrelated.json").write_text("{")
    assert invoke(reader, "Open restored", opening)["data"]["exchange"] == result
    # A strengthened scrubber must not split native identity or echo earlier wording.
    word = original.split()[0]
    with monkeypatch.context() as m:
        scrub = credential_scrub.scrub
        m.setattr(credential_scrub, "scrub", lambda text: (scrub(text)[0].replace(word, "[removed]"), True))
        safe = invoke(reader, "Open safely", opening)["data"]["exchange"]
        assert safe["cleaned"] and original not in str(safe)
        assert not safe["cleaned_at_save"] and safe["cleaned_on_read"]
        assert safe["turns"][1]["turn_id"] == result["turns"][1]["turn_id"]
        another = invoke(writer, "Save for Supplier draft", replace(save, review_requested=False))
        assert another["status"] == "done"
        newer = replace(opening, reference=Reference(**another["data"]["reference"]))
        again = invoke(reader, "Open later save", newer)["data"]["exchange"]
        assert again["turns"] == safe["turns"]
    grants.remove((reader, ids[writer]))
    denied = {"message": "Not found, or not available to you."}
    assert invoke(reader, "Try again", opening)["data"] == denied
    grants.add((reader, ids[writer]))
    if writer == "mc":
        assert notes.add_note("notice", "Notice", GUILD_PLATFORM).outcome == "kept"
        assert invoke(writer, "Keep notice", replace(save, turns=("notice",)))["status"] == "refused"
        mc.set_archived(ids[writer], owner, True)
        assert invoke(reader, "Find again", find)["data"] == denied
    else:
        assert invoke(writer, "Keep missing", replace(save, turns=("absent",)))["status"] == "refused"
    provider.assert_called_once()


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_replacement_gateway(runtime, tutor):
    if os.environ.get("MM15_TEST_HTTP") != "1":
        pytest.skip("Requires an isolated loopback tutor and a separate interpreter")
    call, adapter, folder, item, restart = runtime
    assert call(adapter(lose=True))["status"] == "unknown"
    journal, = folder.glob("*.json")
    pending = json.loads(journal.read_text())
    result = restart(pending, renew=True)
    assert result["status"] == "done", result
    receipt = result["data"]["receipt"]
    assert receipt["replayed"] and receipt["operation_id"] == pending["operation_id"]
    assert result["data"]["feedback"] is None and result["data"]["review"] == "reviewed"
    assert call(adapter())["status"] == "refused"
    assert "selection" not in json.loads(journal.read_text())
    tutor[2].assert_called_once()


@pytest.mark.parametrize("seat", ["cos", "mc"])
def test_distinct_saves_one_owner_request(tmp_path, signed, tutor, ledger, seat):
    client, _, _, profiles, _, _ = signed
    store, sample, provider, _, _ = tutor
    note = "req-"+uuid4().hex
    source = (seat, TEST_ENV, names.principal(), "native-"+uuid4().hex, note)
    call, _ = _runtime(seat, tmp_path, ledger, source)
    reason = "Draft password=fixture-only"
    transcript = {note: Turn(note, "owner", "Keep these for " + reason),
                  "line": Turn("line", "owner", "My test password=fixture-only")}
    selection = NativeSelection(store.installation, store.language, ("line",), reason)
    def save(choice):
        adapter = PartnerTutor(tmp_path / seat, {store.language: client(seat)},
                               lambda *k: choice if k == source else None,
                               read_turn=lambda *k: transcript[k[-1]])
        return call(adapter)
    assert save(replace(selection, reason="Invented reason"))["status"] == "refused"
    a = save(selection)["data"]
    b = save(replace(selection, slot=1))["data"]
    assert a["cleaned"] and b["cleaned"] and a["reference"] != b["reference"]
    assert a["receipt"]["operation_id"] != b["receipt"]["operation_id"]
    assert save(replace(selection, slot=1))["data"]["reference"] == b["reference"]
    from core.domain_operations.return_context import Reference
    from core import platform_ids
    from test_tutor_api import _reader
    result = client(seat).open_exchange(_reader(seat), Reference(**a["reference"])).body["exchange"]
    assert result["cleaned"] and "[credential removed]" in result["reason"]
    assert result["cleaned_at_save"] and not result["cleaned_on_read"]
    assert "fixture-only" not in str(result)
    files = list(tmp_path.rglob("*.json"))
    assert all("fixture-only" not in f.read_text() for f in files)
    assert any(profiles[seat].key_id in f.read_text() for f in files)
    provider.assert_not_called()


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_signed_refusal_is_terminal(runtime, signed, tutor, request):
    call, adapter, folder, item, _ = runtime
    seat = item.origin.partner
    profiles = signed[3]
    profile = profiles[seat]
    profiles[seat] = replace(profile, capabilities=profile.capabilities - {item.language + ".tutor.review"})
    signed[2].replace(list(profiles.values()))
    assert call(adapter())["status"] == "refused"
    path, = folder.glob("*.json")
    outcome = json.loads(path.read_text())
    assert outcome["refused"] and "selection" not in outcome
    profiles[seat] = profile
    signed[2].replace(list(profiles.values()))
    assert call(adapter())["code"] == "save_refused"
    if seat == "mc":
        with closing(request.getfixturevalue("ledger")()) as conn, conn.cursor() as cur:
            cur.execute("SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s", (outcome["operation_id"],))
            assert cur.fetchall() == [("failed",)]
    tutor[2].assert_not_called()


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_cold_restore_requires_the_right_map(runtime, tutor, tmp_path, monkeypatch):
    """Recover after full local file replacement and MC database restore. No second tutor write."""
    if os.environ.get("MM15_TEST_HTTP") != "1":
        pytest.skip("Requires loopback and a separate interpreter")
    call, adapter, folder, item, restart = runtime
    assert call(adapter(lose=True))["status"] == "unknown"
    journal, = folder.glob("*.json")
    pending = json.loads(journal.read_text())
    native = tmp_path / ("sessions" if item.language == "german" else "conversas_sessions")
    # Snapshot with no in-flight requests. Move original stores out of the runtime's paths.
    cold = tmp_path / "unmounted"
    cold.mkdir()
    for path in (folder, native, *([tmp_path / "bindings"] if item.origin.partner == "cos" else [])):
        path.rename(cold / path.name)
        shutil.copytree(cold / path.name, path)
    before = {f.name: f.read_bytes() for f in native.glob("*.json")}
    assert before
    mapping, = (folder / "identities").glob("*.json")
    from unittest.mock import Mock
    from core.domain_operations.partner_tutor import PendingSave
    recovered = adapter()
    recovered.lookup = lambda *key: PendingSave(item.origin.installation, pending["intent"])
    transport = Mock(side_effect=AssertionError("private wording sent"))
    recovered.clients[item.language].client.exchange = transport
    with monkeypatch.context() as stricter:
        stricter.setattr("core.domain_operations.partner_tutor.clean", lambda word: "filtered" if word else word)
        assert call(recovered)["code"] == "privacy_changed"
    transport.assert_not_called()
    assert json.loads(journal.read_text()) == pending
    saved = mapping.rename(cold / "map")
    denied = restart(pending)
    assert denied["status"] == "unknown" and denied["code"] == "identity_restore_required"
    assert json.loads(journal.read_text()) == pending
    saved.rename(mapping)
    result = restart(pending, renew=True, restore_db=True)
    assert result["status"] == "done", result
    assert result["data"]["receipt"]["replayed"]
    assert result["data"]["receipt"]["operation_id"] == pending["operation_id"]
    assert result["data"]["feedback"] is None and result["data"]["review"] == "reviewed"
    assert {f.name: f.read_bytes() for f in native.glob("*.json")} == before
    assert "selection" not in json.loads(journal.read_text())
    tutor[2].assert_called_once()


@pytest.mark.parametrize("runtime", ["mc-read"], indirect=True)
def test_mc_read_without_save(runtime, tutor, signed):
    call, adapter, folder, item, _ = runtime
    assert call(adapter())["status"] == "refused"
    tutor[2].assert_not_called()
    client, selection = signed[:2]
    assert client("cos").submit(selection("cos")).receipt["actor"] == "cos"
    answer = call(adapter(operation="practice"), operation="practice")
    assert answer["data"] == {"question": QUESTIONS[item.language, item.topic]}
    assert not folder.exists()


def test_host_turn_stop_and_replacement():
    """An old HTTP request cannot borrow a later registration for the same native turn."""
    from flask import Flask
    from types import SimpleNamespace
    app = Flask(__name__)
    turns = _ActiveTurns(app)
    host = SimpleNamespace(source=SimpleNamespace(seat="cos"), conversation="first",
                           asking="owner-turn", permits=lambda ctx: True)
    ctx = SimpleNamespace(profile=SimpleNamespace(actor="cos"))
    stopped = threading.Event()
    with app.test_request_context():
        with turns.register(host, stopped):
            assert turns.current(ctx)
            with pytest.raises(ValueError, match="already registered"):
                with turns.register(host, stopped):
                    pytest.fail("duplicate binding")
            stopped.set()
            assert not turns.current(ctx)
        with turns.register(host, threading.Event()):
            assert not turns.current(ctx)
            with app.test_request_context():
                assert turns.current(ctx)
        assert not turns.current(ctx)


def test_host_turn_ambiguous_or_failed():
    """Ambiguous ownership fails closed. Exceptional exit removes only the failed turn."""
    from flask import Flask
    from types import SimpleNamespace
    app = Flask(__name__)
    turns = _ActiveTurns(app)
    def host(key):
        return SimpleNamespace(source=SimpleNamespace(seat="mc"), conversation=key,
                               asking="request", permits=lambda ctx: True)
    ctx = SimpleNamespace(profile=SimpleNamespace(actor="mc"))
    with turns.register(host("one"), threading.Event()):
        with pytest.raises(RuntimeError, match="interrupted"):
            with turns.register(host("two"), threading.Event()), app.test_request_context():
                assert not turns.current(ctx)
                raise RuntimeError("interrupted")
        with app.test_request_context():
            assert turns.current(ctx)
    with app.test_request_context():
        assert not turns.current(ctx)


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
@pytest.mark.parametrize("operation", ["save", "find"])
def test_stop_during_tutor_call(runtime, tutor, request, operation):
    """Stop completes before the blocked answer, which must never be delivered."""
    from concurrent.futures import ThreadPoolExecutor
    call, adapter, folder, item, _ = runtime
    connect = request.getfixturevalue("ledger") if item.origin.partner == "mc" else None
    started, resume = threading.Event(), threading.Event()
    turns = []

    class SlowTutor:
        def serve(self, seat, bound, *args, **kwargs):
            turns.append(bound)
            if operation == "save":
                return adapter().serve(seat, bound, *args, **kwargs)
            return kwargs["dispatch"](None, pause)

    def pause(*args, **kwargs):
        started.set()
        assert resume.wait(18)
        if operation == "save":
            return tutor[2].return_value
        return dict(status="done", code="ok", message="private answer")

    def stop():
        turn, = turns
        if connect is None:
            return BindingStore(folder.parent / "bindings/live.db", TEST_ENV).revoke(turn.turn_id)
        with closing(connect()) as conn, conn:
            return binding.revoke(conn, ledger_id=turn.ledger_id, claim_generation=turn.generation)

    tutor[2].side_effect = pause
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(call, SlowTutor(), operation)
        try:
            assert started.wait(8)
            assert pool.submit(stop).result(timeout=3)
            assert not pending.done()
        finally:
            resume.set()
        answer = pending.result(timeout=8)
    # A save that was made is said to be made. Nothing else of the answer is given.
    assert answer["status"] == ("done" if operation == "save" else "refused") and not answer["data"].get("reference"), answer
    assert "private answer" not in json.dumps(answer) and tutor[4] not in json.dumps(answer)
    if operation == "save":
        tutor[2].assert_called_once()
        journal, = folder.glob("*.json")
        assert "receipt" in json.loads(journal.read_text())
