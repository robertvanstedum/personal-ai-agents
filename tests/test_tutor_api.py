"""Signed non-production CoS and MC calls against native tutor stores, INIT-2026-0036 Language."""
from dataclasses import replace
from importlib.util import find_spec
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import threading
from unittest.mock import Mock
from uuid import uuid4

from flask import Flask
import pytest
from werkzeug.serving import make_server

if find_spec("core.platform_ids") is None:
    pytest.skip("Requires the 1.4 names and ID build", allow_module_level=True)

from core import platform_ids
from core.domain_api.auth import KeyRegistry
from core.domain_api.client import DomainClient, Endpoint, NotApplied, Unknown, Verified
from core.domain_api.contract import KeyProfile, TransportUnknown, RequestOrigin
from core.domain_operations.tutor_api import TutorClient, tutor_blueprint
from core.domain_operations.tutor_returns import QUESTIONS
from test_tutor_sessions import tutor, _caller


def _reader(seat):
    caller = _caller(seat)
    return RequestOrigin(caller.installation, caller.conversation_id, platform_ids.make("trn"))


@pytest.fixture(scope="module")
def postgres():
    """Run the project's migrations on a private Unix socket, with no TCP or inherited DSN."""
    if os.environ.get("MM15_TEST_POSTGRES") != "1":
        pytest.skip("Set MM15_TEST_POSTGRES=1 for a disposable PostgreSQL cluster")
    import psycopg2
    bindir = Path(shutil.which("initdb")).parent
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    with tempfile.TemporaryDirectory(prefix="mm15-", dir="/tmp") as tmp:
        data = Path(tmp) / "data"
        def run(command, *args):
            subprocess.run([bindir / command, "-D", data, *args], env=env, check=True,
                           stdout=subprocess.DEVNULL)
        run("initdb", "-U", "fixture", "--no-locale", "--encoding=UTF8", "--no-sync",
            "--auth-local=trust", "--auth-host=reject")
        run("pg_ctl", "-l", str(Path(tmp) / "log"), "-o",
            f"-k {tmp} -c listen_addresses='' -c unix_socket_permissions=0700", "-w", "start")
        try:
            def connect():
                return psycopg2.connect(host=tmp, port=5432, dbname="postgres", user="fixture")
            conn = connect()
            with conn, conn.cursor() as cur:
                cur.execute("CREATE SCHEMA auth; CREATE TABLE auth.users(id integer PRIMARY KEY);"
                            "INSERT INTO auth.users VALUES (71),(72); CREATE SCHEMA portuguese")
                folder = Path(__file__).resolve().parents[1] / "domains/guild/db/migrations"
                for number in ("005", "007", "010"):
                    migration, = folder.glob(number + "_portuguese_vocabulary*.sql")
                    cur.execute(migration.read_text())
            conn.close()
            yield connect
        finally:
            run("pg_ctl", "-m", "fast", "-w", "stop")


@pytest.fixture
def signed(tutor, tmp_path, request):
    store, req, provider, server, corrected = tutor
    language = store.language
    if language == "german":
        import german_domain as native
    else:
        native = server
    env = os.environ.get("MM15_SYNTHETIC_ENV", "dev")
    from core.domain_api.provision import provision_tutor_keys, load_receiver_profiles, load_caller_profile
    from core.domain_api.receiver import SignedReceiver
    from core.domain_api.admission import Admission, RightsStore, Caller
    import time
    private = tempfile.TemporaryDirectory()
    request.addfinalizer(private.cleanup)
    tmp_path = Path(private.name)
    keys = tmp_path / "temporary-keys"
    provision_tutor_keys(keys, environment=env, installation=store.installation,
                         principal=store.principal, numeric_user_id=store.user_id)
    profiles = {seat: load_caller_profile(keys, actor=seat, domain=language, environment=env)
                for seat in ("cos","mc")}
    registry = load_receiver_profiles(keys, domain=language, installation=store.installation,
                                      environment=env, allowed_actors=set(profiles))
    app = Flask(__name__)
    app.config.update(allow_exchange=lambda profile, record: True, live=True, access=True)
    tick = app.extensions["test_tick"] = [0.0]
    receiver = SignedReceiver.open(folder=tmp_path/"locks", domain=language, installation=store.installation,
        environment=env, allowed_actors=set(profiles), lookup=registry.lookup,
        monotonic=lambda:tick[0])
    request.addfinalizer(receiver.close)
    rights = RightsStore(tmp_path/"rights")
    for prof in profiles.values():
        rights.write(Caller("agent",prof.actor,prof.principal,prof.installation,env,language,
                            "signed_request",prof.key_id,prof.capabilities,time.time()+300,False,prof.numeric_user_id))
    from core.domain_operations.tutor_history import Record
    from core.domain_operations.tutor_sessions import Selection
    app.config["record_access"] = True
    admission = app.extensions["admission"] = Admission(rights)
    app.extensions["receiver"] = receiver
    settings = getattr(request, "param", {})
    if "hosts" in settings:
        app.extensions["hosts"] = {seat: Mock(side_effect=lambda reader, batch: [True]*len(batch))
                                   for seat in profiles}
    app.register_blueprint(tutor_blueprint(ask_sources=app.extensions.get("hosts"),
        review_wait=settings.get("wait", 19), language=language, installation=store.installation, environment=env,
        owner_id=store.user_id, registry=registry, root=store.root, router=store.router, model=store.model,
        vocabulary_rows=lambda owner: app.config["word_rows"](owner),
        read_word=native.visible_word, can_open=lambda p, r: app.config["allow_exchange"](p, r),
        confirmed_restart=lambda ctx: app.config.get("restart_operation") == ctx.operation_id,
        same_live_turn=lambda ctx: app.config.get("retry_operation") == ctx.operation_id,
        receiver=receiver, admission=admission, live_turn=lambda ctx: app.config["live"] and app.config.get("bound", lambda c: True)(ctx),
        request_ok=lambda ctx: app.config["access"] and app.config.get("current", lambda c: True)(ctx),
        word_ok=lambda ctx, item: type(item) is str and bool(item),
        selection_ok=lambda ctx, item: isinstance(item, Selection) and app.config.get("chosen", lambda c, i: True)(ctx, item),
        record_ok=lambda ctx, item: isinstance(item, Record) and app.config["record_access"]
            and item.request.operation_id != app.config.get("hidden_operation")))

    tick[0] = 33.0

    def exchange(endpoint, method, route, raw, headers):
        with app.test_client() as client:
            response = client.open(route, method=method, data=raw, headers=headers)
            return response.status_code, response.data, response.headers.get("X-MiniMoi-Receipt", "")

    def client(seat, transport=exchange, port=1):
        endpoint = Endpoint(language, "127.0.0.1", port)
        options = {"exchange": transport} if transport else {}
        return TutorClient(DomainClient(profiles[seat], endpoint, version="2", **options))

    def selection(seat):
        origin = replace(_caller(seat), environment=env)
        return replace(req, origin=origin, operation_id=str(uuid4()),
                       turns=(replace(req.turns[0], speaker=seat), req.turns[1]))

    return client, selection, registry, profiles, app, exchange


@pytest.mark.parametrize("seat,other", [("cos", "mc"), ("mc", "cos")])
def test_signed_native_roundtrip(signed, tutor, seat, other):
    client, selection, _, _, _, _ = signed
    store, _, provider, _, corrected = tutor
    req = selection(seat)
    reply = client(seat).submit(req)
    assert isinstance(reply, Verified) and not reply.receipt["replayed"]
    assert reply.body["feedback"]["corrections"][0]["correction"] == corrected
    assert reply.receipt["actor"] == seat
    replay = client(seat).submit(req)
    assert replay.receipt["replayed"] and replay.body["reference"] == reply.body["reference"]
    conflict = client(seat).submit(replace(req, reason="Different reason"))
    assert isinstance(conflict, NotApplied) and conflict.code == "operation_conflict"
    assert client(other).invite(_reader(other), req.topic).body == {
        "question": QUESTIONS[store.language, req.topic]}
    provider.assert_called_once()


def test_loopback_signed_calls(signed, tutor):
    if os.environ.get("MM15_TEST_HTTP") != "1":
        pytest.skip("Set MM15_TEST_HTTP=1 for real loopback HTTP")
    client, selection, _, _, app, _ = signed
    http = make_server("127.0.0.1", 0, app)
    worker = threading.Thread(target=http.serve_forever, daemon=True)
    worker.start()
    try:
        for seat, other in (("mc", "cos"), ("cos", "mc")):
            req = selection(seat)
            result = client(seat, None, http.server_port).submit(req)
            assert isinstance(result, Verified)
            assert client(other, None, http.server_port).invite(_reader(other), req.topic).body["question"]
    finally:
        http.shutdown()
        worker.join()
        http.server_close()


def test_lost_response_and_revocation(signed, tutor):
    client, selection, registry, profiles, _, exchange = signed
    req = selection("mc")
    def lost(*args):
        assert exchange(*args)[0] == 200
        raise TimeoutError
    assert isinstance(client("mc", lost).submit(req), Unknown)
    assert client("mc").submit(req).receipt["replayed"]
    tutor[2].assert_called_once()
    registry.replace([profiles["mc"]])
    with pytest.raises(TransportUnknown):
        client("cos").invite(_reader("cos"), req.topic)


def test_revocation_during_provider_suppresses_feedback(signed, tutor):
    client, selection, registry, profiles, _, _ = signed
    provider = tutor[2]
    def revoke(*args, **kw):
        registry.replace([profiles["mc"]])
        return provider.return_value
    provider.side_effect = revoke
    req = selection("cos")
    assert isinstance(client("cos").submit(req), Unknown)
    registry.replace(list(profiles.values()))
    assert client("cos").submit(req).body["review"] == "review pending"
    provider.assert_called_once()


def test_missing_review_right_and_wrong_user(signed, tutor):
    client, selection, registry, profiles, _, _ = signed
    key = profiles["mc"]
    req = selection("mc")
    for profile in (replace(key, numeric_user_id=72),
                    replace(key, capabilities=key.capabilities - {key.domain + ".tutor.review"})):
        profiles["mc"] = profile
        registry.replace([profile])
        assert isinstance(client("mc").submit(req), NotApplied)
    assert not list(tutor[0].root.rglob("*.json"))
    tutor[2].assert_not_called()


def test_anonymous_portuguese_save_refused_before_translation(monkeypatch):
    from domains.portuguese import html_server as pt
    translate = Mock(side_effect=AssertionError)
    monkeypatch.setattr(pt, "_translate_phrase", translate)
    for headers in ({}, {"X-Minimoi-Username": "anonymous"}, {"X-Minimoi-Auth-Id": "0"}):
        result = pt.app.test_client().post("/api/pt/save-phrase", headers=headers, json={"portuguese": "teste"})
        assert result.status_code == 401
    translate.assert_not_called()


def test_native_vocabulary(signed, tutor, monkeypatch, request):
    partner, _, _, _, app, _ = signed
    if os.environ.get("MM15_TEST_HTTP") == "1":
        http = make_server("127.0.0.1", 0, app)
        worker = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        def stop():
            http.shutdown()
            worker.join()
            http.server_close()
        request.addfinalizer(stop)
        def client(seat):
            return partner(seat, None, http.server_port)
    else:
        client = partner
    store, _, _, server, _ = tutor
    page = server.app.test_client()
    headers = {"X-Minimoi-Auth-Id": "71", "X-Minimoi-User-Tier": "owner"}
    wrong = {"X-Minimoi-Auth-Id": "72", "X-Minimoi-User-Tier": "owner"}
    if store.language == "german":
        import german_domain as de
        monkeypatch.setattr(de, "_PHRASEBOOK_FILE", store.root / "config/phrasebook.json")
        path = "/api/"
        payload = {"german": "in Kauf nehmen", "english": "accept", "context_sentence": "private"}
        def add(user):
            return page.post(path + "save-phrase", headers=user, json=payload).get_json()["id"]
    else:
        connect = request.getfixturevalue("postgres")
        monkeypatch.setattr(server, "_db_conn", connect)
        path = "/api/pt/"
        payload = {"portuguese": "levar em conta", "english": "consider", "context_sentence": "private"}
        def add(user):
            assert page.post(path + "save-phrase", headers=user, json=payload).get_json()["ok"]
            return server._get_vocabulary(int(user["X-Minimoi-Auth-Id"]))[0]["id"]
    local = add(headers)
    other = add(wrong)
    assert local != other
    again = add(headers)
    if store.language == "german":
        assert again != local
    else:
        assert again == local
    for seat in ("cos", "mc"):
        word = client(seat).word(_reader(seat), local).body["word"]
        assert word[store.language] == payload[store.language] and word["english"] == payload["english"]
        assert "private" not in str(word)
        assert client(seat).word(_reader(seat), other).body["word"] is None
    change = {"id": local, "english": "updated translation"}
    assert not page.post(path + "phrase-update-translation", headers=wrong, json=change).get_json()["ok"]
    assert page.post(path + "phrase-update-translation", headers=headers, json=change).get_json()["ok"]
    assert client("mc").word(_reader("mc"), local).body["word"]["english"] == change["english"]
    assert page.post(path + "phrase-hide", headers=headers, json={"id": local}).get_json()["ok"]
    for seat in ("cos", "mc"):
        assert client(seat).word(_reader(seat), local).body["word"] is None

def test_signed_save_only_and_read_without_review_right(signed, tutor):
    client, selection, registry, profiles, _, _ = signed
    old = profiles["cos"]
    profiles["cos"] = replace(old, capabilities=old.capabilities - {old.domain + ".tutor.review"})
    registry.replace(list(profiles.values()))
    req = replace(selection("cos"), review_requested=False)
    result = client("cos").submit(req)
    assert isinstance(result, Verified)
    assert result.body["review"] is None and result.body["feedback"] is None
    tutor[2].assert_not_called()
    assert client("mc").invite(_reader("mc"), req.topic).body["question"]


def test_unrelated_seat_cannot_return_a_question(signed, tutor):
    client, selection, registry, profiles, _, _ = signed
    req = selection("cos")
    assert isinstance(client("cos").submit(req), Verified)
    profiles["mc"] = replace(profiles["mc"], actor="helper")
    registry.replace(list(profiles.values()))
    # The receiver refuses an unrelated seat before signing any reply.
    with pytest.raises(TransportUnknown):
        client("mc").invite(_reader("mc"), req.topic)


def test_signed_search_no_review_and_rights(signed, tutor):
    from core import platform_ids
    from core.domain_operations.return_context import Reference
    client, selection, registry, profiles, app, exchange = signed
    item = replace(selection("mc"), review_requested=False, reason=None)
    saved = client("mc").submit(item)
    ref = Reference(**saved.body["reference"])
    cid = _reader("cos")
    other = client("cos")
    result = other.open_exchange(cid, ref).body["exchange"]
    assert result["reason"] is None and result["review"] == "not requested" and result["feedback"] is None
    assert other.find(cid, item.topic).body["matches"][0]["reference"] == saved.body["reference"]
    assert other.find(cid, "").body == {"message": "Please give a phrase or a date."}
    unavailable = {"message": "Not found, or not available to you."}
    assert other.open_exchange(cid, replace(ref, environment="other")).body == unavailable
    app.config["allow_exchange"] = lambda p, r: False
    assert other.open_exchange(cid, ref).body == other.find(cid, item.topic).body == unavailable
    registry.replace([profiles["mc"]])
    with pytest.raises(TransportUnknown):
        other.find(cid, item.topic)
    tutor[2].assert_not_called()


def test_private_query_shape_checked_before_signing(signed):
    from core.domain_api.contract import DomainError
    transport = Mock()
    client = signed[0]("cos", transport)
    for value in ({"conversation_id": "local", "owner": "forged"},
                  {"conversation_id": "local", "reference": {"id": "not enough"}},
                  {"conversation_id": "local", "query": "x" * 301, "which": "latest"}):
        with pytest.raises(DomainError):
            client._query(_reader("cos"), value)
    transport.assert_not_called()


def test_restart_delay(signed, tutor):
    client, selection, _, _, app, _ = signed
    req = selection("mc")
    tick = app.extensions["test_tick"]
    tick[0] = 32.99
    assert isinstance(client("mc").submit(req), Unknown)
    tutor[2].assert_not_called()
    tick[0] = 33
    assert isinstance(client("mc").submit(req), Verified)


@pytest.mark.parametrize("writer,reader", [("cos", "mc"), ("mc", "cos")])
def test_v2_reader_turn_is_independent_of_saved_turn(signed, writer, reader):
    """Verify the wire origin on a real save and later lookup, in both partner directions."""
    client, selection, _, _, _, exchange = signed
    observed = []

    def record(endpoint, method, route, raw, headers):
        assert headers["X-MiniMoi-Domain-Version"] == "2"
        observed.append((headers["Idempotency-Key"], json.loads(headers["X-MiniMoi-Origin"])))
        return exchange(endpoint, method, route, raw, headers)

    req = replace(selection(writer), work_id="thr-" + uuid4().hex)
    saved = client(writer, record).submit(req)
    assert isinstance(saved, Verified)
    later = _reader(reader)
    reply = client(reader, record).find(later, req.topic)
    assert reply.body["matches"][0]["reference"] == saved.body["reference"]
    assert observed == [
        (req.operation_id, RequestOrigin(req.origin.installation, req.origin.conversation_id,
                                         req.requesting_turn, tuple(t.turn_id for t in req.turns),
                                         req.work_id).wire()),
        ("", later.wire()),
    ]


def test_host_separates_tutor_environments(tmp_path, signed):
    """A setup mismatch must stop before reading private history or contacting a tutor."""
    from core.domain_operations.tutor_sources import TutorSource, CosTurns
    from types import SimpleNamespace
    profile = signed[3]["cos"]
    env = profile.environment
    other = "staging" if env == "dev" else "dev"
    history = CosTurns(SimpleNamespace(environment=other))
    with pytest.raises(ValueError, match="wrong conversation environment"):
        TutorSource(tmp_path, profile.installation, "cos", history, Mock(), environment=env)
    with pytest.raises(ValueError, match="invalid tutor environment"):
        TutorSource(tmp_path, profile.installation, "cos", Mock(), Mock(), environment="production")
    source = TutorSource(tmp_path, profile.installation, "cos", Mock(), Mock(), environment=env)
    lookup = Mock()
    with pytest.raises(ValueError, match="wrong host credential"):
        source.bind({profile.domain: replace(profile, environment=other)}, {profile.domain: 1},
                    profile.numeric_user_id, lookup)
    lookup.assert_not_called()


@pytest.mark.parametrize("seat", ["cos", "mc"])
@pytest.mark.parametrize("event", ["stopped", "withdrawn", "replaced", "lost_lock", "changed_owner"])
def test_current_admission(signed, tutor, seat, event):
    """An invalidated request cannot reach the tutor or write a session."""
    client, select, _, profiles, app, _ = signed
    admission = app.extensions["admission"]
    key = profiles[seat].key_id
    if event == "stopped":
        app.config["live"] = False
    elif event == "withdrawn":
        admission.withdraw(key)
    elif event == "replaced":
        app.config["access"] = False
    elif event == "lost_lock":
        app.extensions["receiver"].lock.path.unlink()
    else:
        admission.store.write(replace(admission.store.load(key), numeric_user_id=72))
    assert isinstance(client(seat).submit(select(seat)), (Unknown, NotApplied))
    assert not list(tutor[0].root.rglob("*.json"))
    tutor[2].assert_not_called()


@pytest.mark.parametrize("seat", ["cos", "mc"])
@pytest.mark.parametrize("event", ["withdrawn", "lost_lock", "record", "stopped"])
def test_no_disclosure_during_review(signed, tutor, seat, event):
    """A current denial suppresses feedback and recovery even after a successful insert."""
    client, select, _, profiles, app, _ = signed
    provider = tutor[2]
    def revoke(*args, **kwargs):
        if event == "withdrawn":
            app.extensions["admission"].withdraw(profiles[seat].key_id)
        elif event == "lost_lock":
            app.extensions["receiver"].lock.path.unlink()
        elif event == "record":
            app.config["record_access"] = False
        else:
            app.config["live"] = False
        return provider.return_value
    provider.side_effect = revoke
    req = select(seat)
    assert isinstance(client(seat).submit(req), Unknown)
    assert isinstance(client(seat).submit(req, recover_only=True), (Unknown, NotApplied))
    provider.assert_called_once()


@pytest.mark.parametrize("seat", ["cos", "mc"])
def test_expiry_allows_attachment_but_no_late_words(signed, tutor, seat):
    """A slow review never extends the signed window or schedules another model call."""
    import time
    client, select, _, _, app, _ = signed
    receiver = app.extensions["receiver"]
    provider = tutor[2]
    def expire(*args, **kwargs):
        receiver.auth.clock = lambda: time.time() + 45
        return provider.return_value
    provider.side_effect = expire
    req = select(seat)
    late = client(seat).submit(req)
    assert isinstance(late, Verified) and late.body["review"] == "review pending"
    assert late.body["feedback"] is None
    # A fresh signed request can recover the state after the clock settles.
    receiver.auth.clock = time.time
    tick = app.extensions["test_tick"]
    assert isinstance(client(seat).submit(req, recover_only=True), Unknown)
    tick[0] += 34
    receiver.auth.clock = lambda: time.time() + 34
    new_client = client(seat)
    new_client.client.clock = receiver.auth.clock
    recovered = new_client.submit(req, recover_only=True)
    assert isinstance(recovered, Verified)
    assert late.body["reference"] == recovered.body["reference"]
    assert recovered.receipt["replayed"] and recovered.body["review"] == "reviewed"
    assert recovered.body["feedback"] is None
    from core.domain_operations.return_context import Reference
    opened = new_client.open_exchange(_reader(seat), Reference(**recovered.body["reference"]))
    assert opened.body["exchange"]["feedback"]["corrections"][0]["correction"] == tutor[4]
    provider.assert_called_once()


@pytest.mark.parametrize("writer,reader", [("cos", "mc"), ("mc", "cos")])
def test_hidden_exchange_does_not_mask_visible_history(signed, tutor, writer, reader):
    """A private item neither appears nor prevents return of a different allowed item."""
    from core.domain_operations.return_context import Reference
    client, select, _, _, app, _ = signed
    first = replace(select(writer), review_requested=False, reason="Hidden occasion")
    second = replace(select(writer), review_requested=False, reason="Visible occasion")
    hidden = client(writer).submit(first).body["reference"]
    visible = client(writer).submit(second).body["reference"]
    app.config["hidden_operation"] = first.operation_id
    later = _reader(reader)
    partner = client(reader)
    matches = partner.find(later, first.topic).body["matches"]
    assert [m["reference"] for m in matches] == [visible]
    unavailable = {"message": "Not found, or not available to you."}
    assert partner.find(later, "Hidden occasion").body == unavailable
    assert partner.open_exchange(later, Reference(**hidden)).body == unavailable
    assert partner.open_exchange(later, Reference(**visible)).body["exchange"]["reason"] == second.reason
    assert partner.invite(later, first.topic).body["question"]
    tutor[2].assert_not_called()


@pytest.mark.parametrize("writer,reader", [("cos", "mc"), ("mc", "cos")])
def test_immersion_return_in_new_conversation(signed, tutor, writer, reader):
    """Retrieve an owner's attempt separately from feedback, then offer unprompted reuse."""
    from core.domain_operations.return_context import Reference
    client, select, _, _, _, _ = signed
    store, _, provider, _, corrected = tutor
    req = replace(select(writer), reason="Prepare a supplier email")
    original = req.turns[-1].text
    saved = client(writer).submit(req)
    later = _reader(reader)
    partner = client(reader)
    found = partner.find(later, "supplier email").body["matches"]
    assert [row["reference"] for row in found] == [saved.body["reference"]]
    opened = partner.open_exchange(later, Reference(**found[0]["reference"])).body["exchange"]
    assert opened["partner"] == writer
    assert opened["conversation_id"] == req.origin.conversation_id
    assert opened["requesting_turn"] == req.requesting_turn
    assert [(t["speaker"], t["text"]) for t in opened["turns"]] == [(t.speaker, t.text) for t in req.turns]
    feedback = opened["feedback"]["corrections"][0]
    assert (feedback["original"], feedback["correction"]) == (original, corrected)
    prompt = partner.invite(later, req.topic).body["question"]
    assert prompt == QUESTIONS[store.language, req.topic]
    assert all(text.casefold() not in prompt.casefold() for text in (original, corrected, req.target))
    provider.assert_called_once()


@pytest.mark.parametrize("seat", ["cos", "mc"])
def test_recovery_feedback_requires_same_live_turn(signed, tutor, seat):
    client, select, _, _, app, _ = signed
    req = select(seat)
    first = client(seat).submit(req)
    app.config["retry_operation"] = req.operation_id
    retry = client(seat).submit(req, recover_only=True)
    assert retry.body["feedback"] == first.body["feedback"] and retry.body["feedback"]
    app.config.pop("retry_operation")
    recovered = client(seat).submit(req, recover_only=True)
    assert recovered.body["reference"] == first.body["reference"]
    assert recovered.body["review"] == "reviewed" and recovered.body["feedback"] is None
    tutor[2].assert_called_once()


@pytest.mark.parametrize("signed", [{"hosts": True}], indirect=True)
@pytest.mark.parametrize("seat,other", [("cos","mc"), ("mc","cos")])
def test_batched_source_outage(signed, tutor, seat, other):
    from core.domain_operations.return_context import Reference
    client, select, _, _, app, _ = signed
    hosts = app.extensions["hosts"]
    req = select(seat)
    own = client(seat).submit(req)
    hidden = client(other).submit(select(other))
    hosts[other].side_effect = lambda reader, batch: None
    origin = _reader(seat)
    found = client(seat).find(origin, req.reason).body
    assert [r["reference"] for r in found["matches"]] == [own.body["reference"]]
    assert "cannot be checked right now" in found["message"]
    for host in hosts.values():
        host.assert_called_once()
        reader, batch = host.call_args.args
        assert reader == seat and len(batch) == 1
        assert set(batch[0]) == {"conversation_id", "requesting_turn", "turns"}
        assert req.reason not in str(batch)
    ref = Reference(**hidden.body["reference"])
    missing = replace(ref, platform_id=platform_ids.make("exc"))
    denied = client(seat).open_exchange(origin, ref).body
    assert denied == client(seat).open_exchange(origin, missing).body
    assert "cannot be checked right now" in denied["message"]
    hosts[other].side_effect = lambda reader, batch: [1]
    assert client(seat).open_exchange(origin, ref).body == denied
    hosts[other].side_effect = lambda reader, batch: [True]
    assert "exchange" in client(seat).open_exchange(origin, ref).body


@pytest.mark.parametrize("signed", [{"wait": 0.15}], indirect=True)
@pytest.mark.parametrize("seat", ["cos", "mc"])
@pytest.mark.parametrize("stop", [False, True])
def test_pending_then_open_or_stop(signed, tutor, seat, stop):
    from core.domain_operations.return_context import Reference
    from core.domain_api.contract import RouteRule
    import time
    client, select, _, _, app, _ = signed
    req = select(seat)
    partner = client(seat)
    entered, resume = threading.Event(), threading.Event()
    running = []
    def slow(*args, **kwargs):
        running.append(threading.current_thread())
        entered.set()
        assert resume.wait(6)
        return tutor[2].return_value
    tutor[2].side_effect = slow
    try:
        saved = partner.submit(req)
        assert entered.is_set() and isinstance(saved, Verified)
        assert saved.body["review"] == "review pending" and saved.body["feedback"] is None
        ref = Reference(**saved.body["reference"])
        reader = _reader(seat)
        assert partner.open_exchange(reader, ref).body["exchange"]["review"] == "review pending"
        if stop:
            # Stand-in for the new 1.4 route entry only. Use real signatures, nonces and grants.
            route = partner.base + "/stops"
            table = app.extensions["receiver"].auth.routes
            table.exact.setdefault(route, RouteRule("question", frozenset({"2"}), frozenset({"POST"}), conversation=True))
            origin = RequestOrigin(req.origin.installation, req.origin.conversation_id, req.requesting_turn)
            body = dict(conversation_id=origin.conversation_id, requesting_turn=origin.turn_id)
            send = partner.client.tell if table.rule(route).kind == "change" else partner.client.ask
            for _ in range(2):
                assert send(route, body, origin=origin, capability=req.language+".tutor.save").body == {"stopped": True}
            assert isinstance(partner.submit(req, recover_only=True), (Unknown, NotApplied))
    finally:
        resume.set()
        for thread in running:
            thread.join(4)
            assert not thread.is_alive()
    opened = partner.open_exchange(reader, ref).body["exchange"]
    assert bool(opened["feedback"]) is not stop
    assert opened["review"] == ("stopped" if stop else "reviewed")
    tutor[2].assert_called_once()


def test_trial_startup(tutor, tmp_path, monkeypatch):
    from core.domain_api import protocol
    from core.domain_api.contract import RouteRule
    from core.domain_api.provision import provision_tutor_keys, provision_tutor_rights
    from core.domain_operations.tutor_startup import install_tutor
    import time
    store, _, provider, server, _ = tutor
    assert not server.install_partner_tutor()
    assert not server.install_partner_tutor({"enabled": True, "environment": "production"})
    key_root = tmp_path / "private-keys"
    scope = dict(environment=store.environment, installation=store.installation)
    provision_tutor_keys(key_root, principal=store.principal, numeric_user_id=store.user_id, **scope)
    provision_tutor_rights(key_root, expires_at=time.time()+300, **scope)
    settings = dict(scope, key_root=key_root, owner_id=store.user_id, enabled=True, model="fixture",
                    router=provider, ask_sources={s: Mock() for s in ("cos", "mc")},
                    **{k: Mock(return_value=False) for k in
                       ("live_turn", "request_ok", "selection_ok", "word_ok", "record_ok")})
    trial = Flask("isolated_tutor")
    trial.add_url_rule("/page", "page", lambda: "ready")
    def install(app, options):
        return install_tutor(app, language=store.language, root=tmp_path/"history", read_word=Mock(), settings=options)
    (tmp_path/"history").mkdir()
    assert not install(trial, dict(settings, owner_id=72))
    base = protocol.tutor_signed_routes
    def routes(domain):
        table = base(domain)
        table.exact.setdefault(f"/internal/domain-api/v1/{domain}/tutor/stops",
                               RouteRule("question", frozenset({"2"}), frozenset({"POST"}), conversation=True))
        return table
    monkeypatch.setattr(protocol, "tutor_signed_routes", routes)
    assert install(trial, settings)
    try:
        assert not install(Flask("duplicate"), settings)
        assert trial.test_client().get("/page").data == b"ready"
        prefix = f"/internal/domain-api/v1/{store.language}/tutor"
        assert trial.test_client().post(prefix+"/stops", json={}).status_code == 401
        assert trial.test_client().post(prefix+"/exchanges", json={}).status_code != 200
        provider.assert_not_called()
    finally:
        trial.extensions["partner_tutor"].close()


def test_stop_lifetime_and_restart(tmp_path):
    from types import SimpleNamespace
    from core.domain_operations.tutor_permissions import StopNotes
    now = [10]
    notes = StopNotes(tmp_path, lambda: now[0])
    profile = SimpleNamespace(installation="one", environment="dev", domain="german", principal="owner",
                              numeric_user_id=71, actor="cos")
    ctx = SimpleNamespace(profile=profile, origin=_reader("cos"))
    notes.start(ctx)
    notes.stop(ctx)
    assert not StopNotes(tmp_path, lambda: now[0]).live(ctx)
    profile.actor = "mc"
    assert notes.live(ctx)
    profile.actor = "cos"
    now[0] += 61
    assert not notes.live(ctx)
    notes.finish(ctx)
    assert notes.live(ctx)


@pytest.mark.parametrize("seat", ["cos", "mc"])
def test_restart_does_not_need_a_new_turn_or_create_an_exchange(signed, tutor, seat):
    client, select, _, _, app, _ = signed
    partner, req = client(seat), select(seat)
    first = partner.submit(req)
    app.config.update(live=False, restart_operation=req.operation_id, retry_operation=req.operation_id)
    receipt = partner.submit(req, recover_only=True)
    assert receipt.body["reference"] == first.body["reference"]
    assert receipt.body["feedback"] is None and receipt.body["review"] == "reviewed"
    missing = select(seat)
    app.config["restart_operation"] = missing.operation_id
    assert not isinstance(partner.submit(missing), Verified)
    absent = partner.submit(missing, recover_only=True)
    assert isinstance(absent, NotApplied) and absent.code == "not_saved"
    tutor[2].assert_called_once()


def test_full_worker_pool_keeps_save_without_a_pending_review(tutor, request, monkeypatch):
    import core.domain_operations.tutor_api as api
    class Busy:
        def acquire(self, blocking):
            assert blocking is False
            return False
    from types import SimpleNamespace
    with monkeypatch.context() as m:
        m.setattr(api, "threading", SimpleNamespace(BoundedSemaphore=lambda size: Busy()))
        client, select, *_ = request.getfixturevalue("signed")
    partner = client("cos")
    req = select("cos")
    saved = partner.submit(req)
    assert saved.body["review"] == "review unavailable"
    replay = partner.submit(req, recover_only=True)
    assert replay.body["review"] == "review unavailable" and replay.body["feedback"] is None
    assert saved.body["reference"] == replay.body["reference"]
    tutor[2].assert_not_called()


def test_concurrent_outage_probe_and_freshness(tutor):
    from core.domain_operations.tutor_permissions import SourceAnswers
    from core.domain_operations.tutor_search import candidates
    store, req, *_ = tutor
    result = store.submit(req.origin, req)
    records = store.source_candidates()
    assert not candidates(records, dict(conversation_id="unused", query="absent phrase", which="all"))
    barrier = threading.Barrier(2, timeout=3)
    clock = [10]
    def host(reader, queries):
        barrier.wait()
        clock[0] = 12
        assert reader == "mc" and len(queries) == 1
        if queries[0]["conversation_id"] == req.origin.conversation_id:
            return [True]
        return None
    answers = SourceAnswers(dict(cos=host, mc=host), "mc", lambda: clock[0])
    answers.refresh(records)
    clock[0] = 16.9
    assert result.reference == records[0].reference and answers.permits(records[0])
    assert answers.down == {"mc"}
    clock[0] = 17
    assert not answers.permits(records[0])
    answers.refresh([])
    assert answers.down == {"cos", "mc"}


@pytest.mark.parametrize("signed", [{"hosts": True}], indirect=True)
def test_broad_find_does_not_send_matching_ids(signed, tutor):
    """The same 600 saves support a broad query and a precise follow-up in each tutor."""
    from core.domain_operations.tutor_sessions import Request, _session, tutor_record

    client, select, _, _, app, _ = signed
    store = tutor[0]
    rows, conversations = [], set()
    root = store.root
    if store.language == "german":
        (root / "sessions").mkdir(exist_ok=True)
    for index in range(600):
        req = replace(select("cos" if index % 2 else "mc"), review_requested=False,
                      reason="draft for supplier" if index == 521 else "draft")
        conversations.add(req.origin.conversation_id)
        item = Request(**vars(req), local_id=str(uuid4()), item_id=platform_ids.make("itm"))
        record = tutor_record(item, None, saved_at="2026-01-01T01:00:00+00:00")
        stem = f"2026-01-01_{index+1:03d}"
        row = _session(record, store.user_id, "fixture", "session_" + stem)
        row["partner_order"] = index + 1
        if store.language == "german":
            row["session_id"] = "session_" + stem
            (root / "sessions" / (stem + ".json")).write_text(json.dumps(row))
        else:
            rows.append(row)
    if rows:
        path = store._native.history_path(root, store.user_id)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(dict(sessions=rows)))

    hosts = app.extensions["hosts"]
    for seat, which in (("cos", "all"), ("mc", "latest"), ("cos", "first")):
        found = client(seat).find(_reader(seat), "draft", which).body
        assert found == {"message": "Please narrow the search with a phrase or a date."}
        for host in hosts.values():
            host.assert_called_once()
            reader, batch = host.call_args.args
            assert reader == seat and len(batch) == 1
            assert batch[0]["conversation_id"] not in conversations
            host.reset_mock()
    precise = client("mc").find(_reader("mc"), "draft for supplier").body
    assert [row["reason"] for row in precise["matches"]] == ["draft for supplier"]
    hosts["cos"].side_effect = lambda *_: None
    silent = client("mc").find(_reader("mc"), "draft").body
    assert silent == {"message": "Please narrow the search with a phrase or a date. "
                                "Chief of Staff's saves cannot be checked right now."}
    tutor[2].assert_not_called()
