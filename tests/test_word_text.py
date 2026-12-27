"""Partner permission v0.2 step 9. Synthetic native vocabulary, no owner data or remote calls."""
import json

import pytest

from core.domain_operations.tutor_words import matches, portuguese_rows
from test_tutor_api import postgres, tutor, signed, _reader


def _seed(tutor, monkeypatch, request):
    store, _, _, server, _ = tutor
    lang = store.language
    term = "Öffnung" if lang == "german" else "órgão"
    if lang == "german":
        import german_domain as native
        path = store.root / "phrasebook.json"
        monkeypatch.setattr(native, "_PHRASEBOOK_FILE", path)
        def insert(owner, word, english, hidden=False):
            data = json.loads(path.read_text()) if path.exists() else {"phrases": []}
            data["phrases"].append(dict(id=str(len(data["phrases"])+1), german=word,
                user=str(owner), english=english, status="library", hidden=hidden, context="private"))
            path.write_text(json.dumps(data))
        def read():
            return native.get_phrasebook_entries(user_id=71)
        def snapshot():
            return path.read_bytes()
    else:
        from contextlib import closing
        connect = request.getfixturevalue("postgres")
        monkeypatch.setattr(server, "_db_conn", connect)
        with closing(connect()) as db, db, db.cursor() as cur:
            cur.execute("DELETE FROM portuguese.vocabulary")
        def insert(owner, word, english, hidden=False):
            with closing(connect()) as db, db, db.cursor() as cur:
                cur.execute("INSERT INTO portuguese.vocabulary "
                            "(user_id,portuguese,english,status,source_sentence) VALUES (%s,%s,%s,%s,'private')",
                            (owner, word, english, "oculto" if hidden else "biblioteca"))
        def read():
            return portuguese_rows(connect, 71)
        def snapshot():
            with closing(connect()) as db, db, db.cursor() as cur:
                cur.execute("SELECT * FROM portuguese.vocabulary ORDER BY id")
                return cur.fetchall()
    insert(71, term, "first")
    insert(72, term, "other owner")
    insert(71, term.lower() if term != term.lower() else term.title(), "hidden", True)
    if lang == "portuguese":
        with closing(connect()) as db, db, db.cursor() as cur:
            cur.execute("INSERT INTO portuguese.vocabulary (user_id,portuguese) "
                        "SELECT 71, 'other' || n FROM generate_series(1,101) AS n")
    return lang, term, read, insert, snapshot


def test_exact_native_match(tutor, request, monkeypatch):
    lang, term, read, insert, snapshot = _seed(tutor, monkeypatch, request)
    before = snapshot()
    found = list(matches(lang, term.upper(), read()))
    assert found == [{lang: term, "english": "first",
                      "status": "library" if lang == "german" else "biblioteca"}]
    for query in (term[1:], term + "s", "Offnung", "orgao"):
        assert not list(matches(lang, query, read()))
    assert snapshot() == before
    insert(71, term.upper(), "second")
    assert sorted(i["english"] for i in matches(lang, term, read())) == ["first", "second"]


@pytest.mark.parametrize("seat", ["mc", "cos"])
def test_signed_word(signed, tutor, request, monkeypatch, seat):
    from core.domain_api.contract import RouteRule
    from unittest.mock import Mock
    lang, term, read, insert, snapshot = _seed(tutor, monkeypatch, request)
    client, _, _, profiles, app, exchange = signed
    transport = Mock(wraps=exchange)
    partner = client(seat, transport)
    route = partner.base + "/words/by-text/query"
    # The shared 1.4 route table is a separate deliverable. Only the new
    # declaration is simulated when testing on the earlier base.
    table = app.extensions["receiver"].auth.routes
    table.exact.setdefault(route, RouteRule("question", frozenset({"2"}), frozenset({"POST"}), conversation=True))
    origin = _reader(seat)
    reader = app.config["word_rows"] = Mock(side_effect=lambda owner: read())
    def ask(text):
        return partner.word_by_text(origin, text).body
    from core.domain_api.contract import DomainError, TransportUnknown
    for invalid in ("", "   ", "word\n", "a" * 301, None):
        with pytest.raises(DomainError):
            ask(invalid)
    transport.assert_not_called()
    with pytest.raises(TransportUnknown):
        partner.client.ask(route, {"text": term, "conversation_id": "wrong"},
                           origin=origin, capability=lang + ".tutor.word")
    bad = {"text": term, "conversation_id": origin.conversation_id, "id": "1"}
    assert partner.client.ask(route, bad, origin=origin, capability=lang + ".tutor.word").status >= 400
    reader.assert_not_called()
    before = snapshot()
    one = ask(term.upper())
    assert one == {"matches": [{lang: term, "english": "first",
                            "status": "library" if lang == "german" else "biblioteca"}], "more": False}
    reader.assert_called_once_with(71)
    _, method, path, raw, _ = transport.call_args.args
    assert method == "POST" and path == route
    assert json.loads(raw) == {"conversation_id": origin.conversation_id, "text": term.upper()}
    assert ask("  " + term + " ") == one
    absent = ask("unknown")
    assert absent == {"matches": [], "more": False}
    assert snapshot() == before
    insert(71, term.upper(), "second")
    before = snapshot()
    many = ask(term)["matches"]
    assert sorted(many, key=lambda x:x["english"]) == [
        {lang: term, "english": "first"}, {lang: term.upper(), "english": "second"}]
    app.config["live"] = False
    assert ask(term) == absent
    app.config["live"] = True
    def revoke(owner):
        app.extensions["admission"].withdraw(profiles[seat].key_id)
        return read()
    reader.side_effect = revoke
    assert ask(term) == absent
    reader.reset_mock()
    assert ask(term) == absent
    reader.assert_not_called()
    assert snapshot() == before


def test_host_before_step_9(tmp_path):
    """Run against a checkout with 1.4 choices. Neither refusal may reach the tutor."""
    from unittest.mock import Mock
    from core.domain_operations.tutor_returns import Turn
    host = pytest.importorskip("core.domain_operations.owner_choice")
    if "word" in host._FIELDS:
        pytest.skip("Historical pre-step-9 check requires the pre-activation host")
    turn = Turn("asking", "owner", "Ist Rechnung in meiner Liste?")
    choices = host.OwnerChoices(tmp_path, "production", lambda *args: turn, lambda *args: ())
    sent = Mock()
    source = ("cos", "staging", "owner", "conv", "request")
    # Check the real host quote guard separately while the operation is disabled.
    with pytest.raises(host.ChoiceRefused) as denial:
        sent(choices._quote(turn, "anderes"))
    assert denial.value.code == "not_his_words"
    with pytest.raises(host.ChoiceRefused) as disabled:
        sent(choices.choose(source, "asking", "word", {"language": "german", "word_quote": "Rechnung"}))
    assert disabled.value.code == "operation_unknown"
    sent.assert_not_called()


def test_ambiguous_exposes_only_distinguishing_fields():
    from core.domain_operations.tutor_words import answer
    shared = {"german": "Bank", "status": "library", "private": "context"}
    rows = [dict(shared, english=value) for value in ("bank", "bench")]
    assert answer("german", "BANK", rows) == {"matches": [{"english": "bank"}, {"english": "bench"}], "more": False}


@pytest.mark.parametrize("seat", ["cos", "mc"])
def test_private_http(signed, tutor, seat, request, monkeypatch, caplog):
    """Exercise the actual signed HTTP client, including the access log boundary."""
    import os
    import threading
    from werkzeug.serving import make_server
    from core.domain_api.contract import RouteRule
    if os.getenv("MM15_TEST_HTTP") != "1":
        pytest.skip("Set MM15_TEST_HTTP=1 for loopback")
    lang, term, read, _, snapshot = _seed(tutor, monkeypatch, request)
    client, _, _, _, app, _ = signed
    app.config["word_rows"] = lambda owner: read()
    table = app.extensions["receiver"].auth.routes
    route = client(seat).base + "/words/by-text/query"
    table.exact.setdefault(route, RouteRule("question", frozenset({"2"}), frozenset({"POST"}), conversation=True))
    before = snapshot()
    caplog.set_level("INFO", logger="werkzeug")
    with make_server("127.0.0.1", 0, app) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            response = client(seat, None, server.server_port).word_by_text(_reader(seat), term)
            assert response.body["matches"][0][lang] == term
        finally:
            server.shutdown()
            thread.join()
    assert route in caplog.text and term not in caplog.text
    assert snapshot() == before


def test_native_startup_and_word_right_only(tutor, request, tmp_path, monkeypatch):
    """Install on a disposable app, then remove just the word right and keep other rights."""
    from dataclasses import replace
    import time
    from flask import Flask
    from core.domain_api import protocol
    from core.domain_api.admission import RightsStore
    from core.domain_api.contract import RouteRule
    from core.domain_api.client import DomainClient, Endpoint
    from core.domain_api.provision import (provision_tutor_keys, provision_tutor_rights,
                                          load_caller_profile, rights_path)
    from core.domain_operations.tutor_api import TutorClient
    store, _, provider, server, _ = tutor
    lang, term, _, _, snapshot = _seed(tutor, monkeypatch, request)
    app = Flask("private_vocabulary")
    monkeypatch.setattr(server, "app", app)
    import tempfile
    temp = tempfile.TemporaryDirectory()
    request.addfinalizer(temp.cleanup)
    from pathlib import Path
    root = Path(temp.name) / "keys"
    scope = dict(environment=store.environment, installation=store.installation)
    provision_tutor_keys(root, principal=store.principal, numeric_user_id=71, **scope)
    provision_tutor_rights(root, expires_at=time.time() + 300, **scope)
    original = protocol.tutor_signed_routes
    def routes(domain):
        table = original(domain)
        for suffix in ("stops", "words/by-text/query"):
            table.exact.setdefault(f"/internal/domain-api/v1/{domain}/tutor/{suffix}",
                                   RouteRule("question", frozenset({"2"}), frozenset({"POST"}), conversation=True))
        return table
    monkeypatch.setattr(protocol, "tutor_signed_routes", routes)
    def allow(*args):
        return True
    settings = dict(scope, enabled=True, key_root=root, owner_id=71, router=provider, model="fixture",
                    ask_sources=dict(cos=allow, mc=allow), live_turn=allow, request_ok=allow,
                    word_ok=allow, record_ok=allow, selection_ok=allow)
    assert server.install_partner_tutor(settings)
    receiver = app.extensions["partner_tutor"]
    try:
        receiver.lock.monotonic = lambda: receiver.lock.ready_at
        def exchange(endpoint, method, route, raw, headers):
            response = app.test_client().open(route, method=method, data=raw, headers=headers)
            return response.status_code, response.data, response.headers.get("X-MiniMoi-Receipt", "")
        profile = load_caller_profile(root, actor="cos", domain=lang, environment=store.environment)
        client = TutorClient(DomainClient(profile, Endpoint(lang, "127.0.0.1", 1), version="2", exchange=exchange))
        before = snapshot()
        assert client.word_by_text(_reader("cos"), term).body["matches"][0][lang] == term
        if lang == "german":
            import german_domain as native
            path = native._PHRASEBOOK_FILE
            path.write_text("{")
        else:
            from unittest.mock import Mock
            connect = server._db_conn
            monkeypatch.setattr(server, "_db_conn", Mock(side_effect=RuntimeError("secret")))
        failure = client.word_by_text(_reader("cos"), term)
        assert failure.status == 503 and failure.body == {"error": "vocabulary_unavailable", "state": "not_applied"}
        if lang == "german":
            path.write_bytes(before)
        else:
            monkeypatch.setattr(server, "_db_conn", connect)
        rights = RightsStore(rights_path(root, domain=lang, **scope))
        grant = rights.load(profile.key_id)
        rights.write(replace(grant, rights=grant.rights - {lang + ".tutor.word"}))
        assert client.word_by_text(_reader("cos"), term).body == {"matches": [], "more": False}
        assert snapshot() == before
        provider.assert_not_called()
    finally:
        receiver.close()


def test_duplicates_and_more():
    from core.domain_operations.tutor_words import answer
    shared = {"portuguese": "ação", "english": "action", "status": "biblioteca"}
    assert answer("portuguese", "AÇÃO", [shared] * 7) == {"matches": [shared], "more": False}
    rows = [dict(shared, english=str(i)) for i in range(6)]
    assert answer("portuguese", "AÇÃO", rows) == {
        "matches": [{"english": str(i)} for i in range(5)], "more": True}
