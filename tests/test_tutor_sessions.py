"""INIT-2026-0036 Language. Native tutor JSON, both partner seats, synthetic users and provider output."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock
from uuid import uuid4

import pytest

if find_spec("core.platform_ids") is None:
    pytest.skip("Requires the 1.4 names and ID build", allow_module_level=True)

from core import names, platform_ids as ids
from core.domain_operations.return_context import Conversation
from core.domain_operations.tutor_returns import QUESTIONS, Turn
from core.domain_operations.tutor_sessions import Selection, TutorSessions
from domains.portuguese import session_files as pt_files


def _caller(seat):
    return Conversation(names.check_installation_settings(work_threads="staging"),
                        "staging", names.principal(), seat, ids.make("cnv"))


@pytest.fixture(params=["german", "portuguese"])
def tutor(request, tmp_path, monkeypatch):
    monkeypatch.setenv("FLASK_SECRET", "synthetic")
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    with monkeypatch.context() as isolated:
        isolated.setattr("core.get_secret.get_secret", Mock(side_effect=RuntimeError("offline")))
        if request.param == "german":
            from domains.german import html_server as server
            from domains.german.providers import review_router as router
        else:
            from domains.portuguese import html_server as server, review_router as router
    if request.param == "german":
        import german_domain as domain
        monkeypatch.setattr(domain, "_SESSIONS_DIR", tmp_path / "sessions")
        monkeypatch.setattr(domain, "_publish_activity", lambda: None)
        original, corrected = "Ich nehme die Kosten im Kauf.", "Ich nehme die Kosten in Kauf."
        why, topic, target = "Use in Kauf nehmen.", "delivery", "in Kauf nehmen"
    else:
        monkeypatch.setattr(server, "_PT_DATA_DIR", tmp_path)
        monkeypatch.setattr(server, "_db_conn", Mock(side_effect=RuntimeError("offline")))
        monkeypatch.setattr(server, "_publish_activity", lambda: None)
        original, corrected = "Precisamos levar em conta os custo.", "Precisamos levar em conta os custos."
        why, topic, target = "Plural noun after os.", "supplier", "custos"
    raw = json.dumps({"overall_summary": "Clear.", "strengths": ["Good verb."],
                      "errors": [{"original": original, "correction": corrected, "explanation": why, "source": "learner"}]})
    provider = Mock(return_value={"feedback": router._parse_feedback(raw)})
    monkeypatch.setattr(router, "_review_claude", provider)
    caller = _caller("cos")
    store = TutorSessions(tmp_path, request.param, 71, caller.installation, caller.environment,
                          caller.principal, Mock(return_value=True), router.run_review, "claude")
    req = Selection(caller, request.param, "op-" + uuid4().hex,
                  ids.make("trn"), (Turn(ids.make("trn"), "cos", "Your example?"),
                                    Turn(ids.make("trn"), "owner", original)),
                  topic, target, "Draft email", review_requested=True)
    return store, req, provider, server, corrected


def _page_save(store, server):
    if store.language == "german":
        import german_domain
        return german_domain.save_review_session("Learner: Hallo", "Page", "Test", {},
                                                 "fixture", "html", store.user_id)
    key = "page-" + uuid4().hex
    server._pt_save_conversas_session(store.user_id, {"id": key, "user_id": store.user_id,
                                                       "raw_transcript": "Olá", "source": "html"})
    return key


@pytest.mark.parametrize("seat,other", [("cos", "mc"), ("mc", "cos")])
def test_partner_round_trip_in_native_history(tutor, seat, other):
    store, req, provider, server, corrected = tutor
    before = _page_save(store, server)
    caller, later = _caller(seat), _caller(other)
    req = replace(req, origin=caller, turns=(replace(req.turns[0], speaker=seat), req.turns[1]))
    receipt = store.submit(caller, req)
    assert receipt.review.feedback.corrections[0].correction == corrected
    assert receipt.review.exchange.turns == req.turns
    assert provider.call_args.args[0].startswith(seat + ": Your example?")
    after = _page_save(store, server)
    reopened = replace(store)
    assert reopened.submit(caller, req) == receipt
    assert reopened.lookup(later, receipt.reference).feedback == receipt.review.feedback
    assert reopened.invite(later, req.topic) == QUESTIONS[store.language, req.topic]
    assert reopened.invite(caller, req.topic) is None
    provider.assert_called_once()
    headers = {"X-Minimoi-Auth-Id": str(store.user_id), "X-Minimoi-User-Tier": "owner"}
    client = server.app.test_client()
    if store.language == "german":
        summaries = client.get("/api/gesprache-sessions", headers=headers).get_json()
        assert all(not any(key.startswith("partner_") for key in r) for r in summaries)
        assert {r["session_id"] for r in summaries} == {before, receipt.session_id, after}
        url = "/api/gesprache-session/" + receipt.session_id.removeprefix("session_")
        row = client.get(url, headers=headers).get_json()["session"]
        assert client.get(url, headers={"X-Minimoi-Auth-Id": "72"}).status_code == 404
    else:
        rows = client.get("/api/pt/sessions", headers=headers).get_json()
        assert {r["id"] for r in rows} == {before, receipt.session_id, after}
        row = next(r for r in rows if r["id"] == receipt.session_id)
        assert client.get("/api/pt/sessions", headers={"X-Minimoi-Auth-Id": "72"}).get_json() == []
    assert row["reviewer_output"]["errors"][0]["correction"] == corrected
    assert not any(key.startswith("partner_") for key in row)
    assert req.operation_id not in json.dumps(row)


def test_native_race_replay_and_changed_request(tutor):
    store, req, provider, server, _ = tutor
    with ThreadPoolExecutor(max_workers=6) as pool:
        tasks = [pool.submit(store.submit, req.origin, req) for _ in range(6)]
        pages = [pool.submit(_page_save, store, server) for _ in range(3)]
    assert len({f.result().reference for f in tasks}) == 1
    assert len({f.result() for f in pages}) == 3
    provider.assert_called_once()
    with pytest.raises(ValueError, match="conflicts"):
        store.submit(req.origin, replace(req, reason="changed"))
    second = store.submit(req.origin, replace(req, operation_id="op-" + uuid4().hex,
                                               requesting_turn=ids.make("trn"), review_requested=False))
    assert second.review is None and second.session_id != tasks[0].result().session_id
    first = store.lookup(req.origin, tasks[0].result().reference)
    again = store.lookup(req.origin, second.reference)
    assert first.request.item_id == again.request.item_id
    assert first.request.local_id == tasks[0].result().session_id == again.request.local_id
    assert ids.parse(first.request.item_id).kind == "itm"
    provider.assert_called_once()


def test_current_rights_and_numeric_identity(tutor):
    store, req, provider, _, _ = tutor
    for bad in (None, True, "anonymous", 0):
        with pytest.raises(ValueError):
            replace(store, user_id=bad)
    assert store.submit(_caller("mc"), req) is None
    store.authorize.return_value = False
    assert store.submit(req.origin, req) is None
    assert not list(store.root.rglob("*.json"))
    store.authorize.return_value = True
    receipt = store.submit(req.origin, req)
    later = _caller("mc")
    assert replace(store, user_id=72).lookup(later, receipt.reference) is None
    assert store.lookup(replace(later, environment="dev"), receipt.reference) is None
    store.authorize.return_value = False
    assert store.submit(req.origin, req) is None
    assert store.lookup(later, receipt.reference) is None
    assert store.invite(later, req.topic) is None
    provider.assert_called_once()


def test_permission_withdrawn_during_review(tutor):
    store, req, provider, _, _ = tutor
    def revoke(*args, **kwargs):
        store.authorize.return_value = False
        return provider.return_value
    provider.side_effect = revoke
    assert store.submit(req.origin, req) is None
    store.authorize.return_value = True
    assert store.submit(req.origin, req).review == "review pending"
    provider.assert_called_once()


def test_corrupt_history_never_becomes_an_empty_store(tutor):
    store, req, provider, _, _ = tutor
    path = (store.root / "sessions" / "2026-01-01_001.json" if store.language == "german"
            else pt_files.history_path(store.root, store.user_id))
    path.parent.mkdir()
    path.write_text("{")
    with pytest.raises(ValueError):
        store.submit(req.origin, req)
    assert path.read_text() == "{"
    provider.assert_not_called()


def test_conversas_retention_keeps_every_session(tutor):
    store, req, provider, server, _ = tutor
    if store.language == "german":
        # A German save-only record must not enter the legacy automatic review queue.
        result = store.submit(req.origin, replace(req, review_requested=False))
        path = store.root / "sessions" / (result.session_id.removeprefix("session_") + ".json")
        assert json.loads(path.read_text())["reviewer_output"] == {}
        provider.assert_not_called()
        return
    receipt = store.submit(req.origin, req)
    path = pt_files.history_path(store.root, store.user_id)
    first = json.loads(path.read_text())["sessions"][0]
    for _ in range(105):
        _page_save(store, server)
    rows = json.loads(path.read_text())["sessions"]
    assert len(rows) == 106 and rows[0] == first
    assert store.lookup(_caller("mc"), receipt.reference).request.operation_id == req.operation_id
    assert store.submit(req.origin, req).reference == receipt.reference
    assert len(server._pt_get_conversas_sessions(store.user_id, 5)) == 5
    for i in range(25):
        server._pt_save_conversas_session(None, {"id": i})
    assert server._pt_get_conversas_sessions(None, 2) == [{"id": 24}, {"id": 23}]
    assert server._pt_get_conversas_sessions(None, -1) == []
    page = server.app.test_client()
    assert len(page.get("/api/pt/sessions?limit=500").get_json()) == 20
    assert page.get("/api/pt/sessions?limit=-5").get_json() == []
    other = replace(req, origin=_caller("mc"), turns=(req.turns[-1],), review_requested=False)
    assert store.submit(other.origin, other).reference != receipt.reference
    provider.assert_called_once()


def test_native_retry_and_fresh_invitation_in_new_process(tutor):
    store, req, provider, _, _ = tutor
    response = store.submit(req.origin, req)
    # No receipt or exchange ID is passed to the fresh interpreter.
    script = """
from pathlib import Path
import json, sys
from core.domain_operations.tutor_sessions import TutorSessions, Selection, Conversation, Turn
from core.platform_ids import make
def unexpected(*args, **kwargs):
    raise AssertionError("a retry must not call the tutor")
data = json.load(sys.stdin)
data["origin"] = caller = Conversation(**data["origin"])
data["turns"] = tuple(Turn(**t) for t in data["turns"])
req = Selection(**data)
store = TutorSessions(Path(sys.argv[1]), req.language, 71, caller.installation, caller.environment,
                      caller.principal, lambda *_: True, unexpected, "claude")
other = Conversation(caller.installation, caller.environment, caller.principal, "mc", make("cnv"))
question = store.invite(other, req.topic)
receipt = store.submit(caller, req)
print(json.dumps([question, receipt.session_id, receipt.reference.platform_id,
                  receipt.review.feedback.corrections[0].correction]))
"""
    child = subprocess.run([sys.executable, "-B", "-c", script, str(store.root)],
                           input=json.dumps(asdict(req)), capture_output=True, text=True, check=True,
                           cwd=Path(__file__).resolve().parents[1])
    assert json.loads(child.stdout) == [QUESTIONS[store.language, req.topic], response.session_id,
                                        response.reference.platform_id, response.review.feedback.corrections[0].correction]
    provider.assert_called_once()


def test_same_phrase_through_other_partner_and_new_authorship(tutor):
    store, req, provider, _, _ = tutor
    owner = req.turns[-1]
    first = replace(req, turns=(owner,), review_requested=False)
    a = store.submit(first.origin, first)
    # Both partners may independently choose the same operation ID.
    second = replace(first, origin=_caller("mc"),
                     requesting_turn=ids.make("trn"), turns=(replace(owner, turn_id=ids.make("trn")),))
    b = store.submit(second.origin, second)
    assert store.submit(first.origin, first).reference == a.reference
    assert store.submit(second.origin, second).reference == b.reference
    supplied = replace(second, operation_id="op-" + uuid4().hex, requesting_turn=ids.make("trn"),
                       turns=(Turn(ids.make("trn"), "mc", owner.text),))
    c = store.submit(supplied.origin, supplied)
    fresh = _caller("cos")
    assert len({a.reference, b.reference, c.reference}) == 3
    records = [store.lookup(fresh, result.reference) for result in (a, b, c)]
    assert records[0].request.item_id == records[1].request.item_id != records[2].request.item_id
    assert [r.request.turns[0].speaker for r in records] == ["owner", "owner", "mc"]
    provider.assert_not_called()


def test_first_reference_concurrent_identity_and_scope(tmp_path):
    from core.domain_operations.partner_selection import NativeSelection, identify
    install = names.check_installation_settings(work_threads="staging")
    source = ("cos", "dev", names.principal(), "chat", "request")
    native = NativeSelection(install, "german", ("answer",))
    rows = {"ask": Turn("ask", "owner", "Please save"), "answer": Turn("answer", "owner", "A private phrase")}

    def resolve(language):
        return identify(tmp_path, source, "ask", replace(native, language=language), lambda *k: rows[k[-1]])

    with ThreadPoolExecutor(max_workers=6) as pool:
        selections = list(pool.map(resolve, ["german", "portuguese"] * 3))
    assert len({s.origin.conversation_id for s in selections}) == 1
    assert len({s.requesting_turn for s in selections}) == 1
    assert len({s.turns[0].turn_id for s in selections}) == 1
    assert selections[0].turns[0].turn_id != selections[0].requesting_turn
    file, = (tmp_path / "identities").glob("*.json")
    assert "A private phrase" not in file.read_text()
    alternate = identify(tmp_path, (*source[:3], "other", "request"), "ask", native, lambda *k: rows[k[-1]])
    assert alternate.origin != selections[0].origin and alternate.turns != selections[0].turns
    file.write_text("{")
    with pytest.raises(ValueError):
        resolve("german")
    assert file.read_text() == "{"


def test_interrupted_native_publication(tutor, monkeypatch):
    import os
    store, req, provider, server, _ = tutor
    request = replace(req, review_requested=False)
    if store.language == "german":
        # Simulate interruption immediately after publication but before temporary-file cleanup.
        link = os.link
        def after_publish(src, dest):
            link(src, dest)
            raise OSError("interrupted after link")
        with monkeypatch.context() as m:
            m.setattr(os, "link", after_publish)
            with pytest.raises(OSError):
                store.submit(req.origin, request)
        result = store.submit(req.origin, request)
        assert result.replayed and len(list((store.root / "sessions").glob("*.json"))) == 1
    else:
        _page_save(store, server)
        path = pt_files.history_path(store.root, store.user_id)
        before = path.read_bytes()
        def before_publish(src, dest):
            raise OSError("interrupted before replace")
        with monkeypatch.context() as m:
            m.setattr(os, "replace", before_publish)
            with pytest.raises(OSError):
                store.submit(req.origin, request)
        assert path.read_bytes() == before
        assert not store.submit(req.origin, request).replayed
        assert len(pt_files.history(path)["sessions"]) == 2
    provider.assert_not_called()


def test_host_identity_map_without_tutor_types(tmp_path):
    from core.partner_identities import bind_messages, backup_map, restore_map, IdentityUnavailable
    folder = tmp_path / "host"
    scope = (names.check_installation_settings(work_threads="staging"), "dev", names.principal(), "cos", "chat")
    messages = {"native": ("owner", "Unfiltered synthetic message")}
    first = bind_messages(folder, scope, messages)
    backup_map(folder, first["conversation"], tmp_path / "backup")
    assert messages["native"][1] not in (tmp_path / "backup").read_text()
    both = bind_messages(folder, scope, dict(messages, reply=("cos", "Another message")))
    assert both["turns"]["native"] == first["turns"]["native"]
    assert both["turns"]["reply"]["id"] != first["turns"]["native"]["id"]
    with pytest.raises(IdentityUnavailable):
        restore_map(folder, tmp_path / "backup")
    with pytest.raises(ValueError, match="native turn changed"):
        bind_messages(folder, scope, {"native": ("owner", "Changed")})


def test_automatic_identity_recovery_without_manual_snapshot(tmp_path):
    from core.partner_identities import bind_messages, by_conversation, restore_native, IdentityUnavailable
    scope = (names.check_installation_settings(work_threads="staging"), "dev", names.principal(), "mc", "chat")
    messages = {"question": ("owner", "Synthetic native wording")}
    bind_messages(tmp_path, scope, messages)
    messages["answer"] = ("mc", "Synthetic reply")
    saved = bind_messages(tmp_path, scope, messages)
    anchor, = (tmp_path / "identity-records").glob("*.json")
    assert "Synthetic" not in anchor.read_text()
    locator, = (tmp_path / "identity-links").glob("*.json")
    locator.rename(tmp_path / "displaced-link")
    assert bind_messages(tmp_path, scope, messages) == saved
    assert by_conversation(tmp_path, saved["conversation"]) == saved
    path, = (tmp_path / "identities").glob("*.json")
    path.rename(tmp_path / "displaced-map")
    with pytest.raises(IdentityUnavailable):
        bind_messages(tmp_path, scope, messages)
    assert restore_native(tmp_path, scope) == saved
    assert by_conversation(tmp_path, saved["conversation"]) == saved


def test_interrupted_map_publication_and_missing_pair(tmp_path, monkeypatch):
    from core import partner_identities as mapping
    scope = (names.check_installation_settings(work_threads="staging"), "dev", names.principal(), "mc", "chat")
    messages = {"note": ("owner", "Example")}
    publish = mapping.write_document
    def interrupt(path, data):
        if path.parent.name == "identities":
            raise OSError("interrupted map update")
        publish(path, data)
    with monkeypatch.context() as m:
        m.setattr(mapping, "write_document", interrupt)
        with pytest.raises(OSError):
            mapping.bind_messages(tmp_path, scope, messages)
    restored = mapping.bind_messages(tmp_path, scope, messages)
    assert mapping.by_conversation(tmp_path, restored["conversation"]) == restored
    assert mapping.bind_messages(tmp_path, scope, messages) == restored
    mapping.bind_messages(tmp_path, (*scope[:-1], "other"), messages)
    anchor = next(p for p in (tmp_path / "identity-records").glob("*.json")
                  if json.loads(p.read_text())["conversation"] == restored["conversation"])
    (tmp_path / "identities" / anchor.name).rename(tmp_path / "lost-map")
    anchor.rename(tmp_path / "lost-recovery")
    with pytest.raises(mapping.IdentityUnavailable):
        mapping.bind_messages(tmp_path, scope, messages)


def test_interrupted_review_closed_once_at_receiver_start(tutor):
    store, req, provider, _, _ = tutor
    interrupted = replace(store, wait_review=lambda record, run: "review pending")
    saved = interrupted.submit(req.origin, req)
    assert saved.review == "review pending"
    assert store.close_interrupted_reviews() == 1
    assert store.close_interrupted_reviews() == 0
    replay = store.submit(req.origin, req, recover_only=True)
    assert replay.reference == saved.reference and replay.review.status == "review unavailable"
    assert store.lookup(req.origin, saved.reference).review_finished
    provider.assert_not_called()


def test_whoever_could_read_a_session_still_can(tutor, tmp_path):
    """Other MiniMoi services read the tutors' own files. The partners' private records stay private."""
    import os
    from core.domain_operations.session_files import write_document
    store, req, _, server, _ = tutor
    usual = {"german": 0o600, "portuguese": 0o640}[store.language]
    old = os.umask(0o022)
    try:
        _page_save(store, server)
        store.submit(req.origin, req)      # publishes the exchange, then rewrites it with its correction
        made = list(store.root.rglob("*session*/*.json"))
        assert made and {p.stat().st_mode & 0o777 for p in made} == {usual}
        if store.language == "german":
            from domains.german.session_files import append_session
            imported = append_session(tmp_path / "imported", {"date": "2026-12-27"}, prefix="", mode=0o666)
            assert imported.stat().st_mode & 0o777 == 0o644
        private = tmp_path / "private.json"
        write_document(private, {})
        assert private.stat().st_mode & 0o777 == 0o600
        assert not list(tmp_path.rglob(".session-*"))
    finally:
        os.umask(old)


def test_withdrawal_survives_restart_and_preserves_other_saves(tutor):
    """Same words, different exchange. Keep the page and the second save through a restart."""
    store, req, provider, server, _ = tutor
    _page_save(store, server)
    one = store.submit(req.origin, req)
    other = replace(req, operation_id=str(uuid4()), reason="Another reason", review_requested=False)
    two = store.submit(other.origin, other)
    assert store.withdraw(one.reference.platform_id)
    restored = replace(store)
    assert not restored.withdraw(one.reference.platform_id)
    assert restored.lookup(req.origin, one.reference) is None
    assert restored.lookup(req.origin, two.reference).request.reason == other.reason
    active, past = restored.receipts()
    assert len(active) == len(past) == 1 and req.reason not in str(past)
    with restored._history() as (_, rows):
        assert any(row.get("source") == "html" for _, row in rows)
    for recovery in (True, False):
        with pytest.raises(ValueError, match="withdrawn"):
            restored.submit(req.origin, req, recover_only=recovery)
    provider.assert_called_once()


def test_withdrawal_during_correction(tutor):
    """A late correction cannot restore a withdrawn exchange or return its words."""
    store, req, provider, _, _ = tutor

    def undo(*args, **kwargs):
        record, = store.source_candidates()
        assert store.withdraw(record.exchange_id)
        return provider.return_value

    provider.side_effect = undo
    assert store.submit(req.origin, req) is None
    assert not store.source_candidates()
    assert store.invite(_caller("mc"), req.topic) is None
    provider.assert_called_once()
