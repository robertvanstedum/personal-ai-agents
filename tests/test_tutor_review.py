"""INIT-2026-0036 Language. Reproduce independent review cases on isolated partner stores."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event
from unittest.mock import Mock

import pytest

from test_tutor_runtime import ledger, postgres, runtime, signed, tutor
from core.domain_api.client import NotApplied, Verified
from core.domain_operations.partner_tutor import PartnerTutor, PendingSave
from core.domain_operations.tutor_sessions import MissingSave


@pytest.mark.parametrize("seat", ["cos", "mc"])
def test_late_refusal_preserves_concurrent_confirmation(tmp_path, signed, seat):
    """Force a late refusal after a verified read-back. Only one transport can request insertion."""
    item = signed[1](seat)
    source = (seat, "dev", item.origin.principal, "conversation", "ask")
    adapter = PartnerTutor(tmp_path / seat, {}, None)
    entered, release = Event(), Event()
    reply = dict(reference={"platform_id": "synthetic"}, session_id="native")

    def submit(selection, *, recover_only):
        if recover_only:
            return Verified({}, reply)
        entered.set()
        assert release.wait(10)
        return NotApplied(selection.operation_id, "declined")

    client = Mock(submit=Mock(side_effect=submit))
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(adapter._save, source, item, client, None)
        try:
            assert entered.wait(10)
            assert adapter._save(source, item, client, None)["status"] == "done"
            path, = adapter.folder.glob("*.json")
            confirmed = path.read_bytes()
            assert json.loads(confirmed)["receipt"] == reply
        finally:
            release.set()
        assert first.result()["status"] == "refused"
    assert path.read_bytes() == confirmed
    assert [c.kwargs["recover_only"] for c in client.submit.call_args_list] == [False, True]


@pytest.mark.parametrize("runtime", ["cos", "mc"], indirect=True)
def test_revoked_pending_request_never_sent(runtime, tutor):
    """A retained approval cannot bypass a later grant withdrawal or drop the pending record."""
    call, adapter, folder, item, _ = runtime
    assert call(adapter(lose=True))["status"] == "unknown"
    path, = folder.glob("*.json")
    before = path.read_bytes()
    retry = adapter()
    retry.lookup = lambda *key: PendingSave(item.origin.installation, json.loads(before)["intent"])
    retry.authorize_save = Mock(return_value=False)
    transport = retry.clients[item.language].submit = Mock(side_effect=AssertionError("unexpected send"))
    assert call(retry)["code"] == "source_unavailable"
    retry.authorize_save.assert_called_once()
    transport.assert_not_called()
    assert path.read_bytes() == before
    tutor[2].assert_called_once()


def test_owner_changed_during_review_returns_no_receipt(tutor):
    """Withhold confirmation on a mismatched restore. Recover only from the original owner's file."""
    store, req, provider, _, _ = tutor
    saved = {}
    def swap(*args, **kwargs):
        directory = "sessions" if store.language == "german" else "conversas_sessions"
        path, = (store.root / directory).glob("*.json")
        saved[path] = path.read_bytes()
        doc = json.loads(saved[path])
        row = doc if store.language == "german" else doc["sessions"][0]
        row["user_id"] = 72
        path.write_text(json.dumps(doc))
        return provider.return_value

    provider.side_effect = swap
    assert store.submit(req.origin, req) is None
    with pytest.raises(MissingSave):
        store.submit(req.origin, req, recover_only=True)
    path, = saved
    path.write_bytes(saved[path])
    restored = store.submit(req.origin, req, recover_only=True)
    assert restored.replayed and restored.review == "review pending"
    provider.assert_called_once()


@pytest.mark.parametrize("seat", ["cos", "mc"])
@pytest.mark.parametrize("later,stop", [(False, i) for i in range(1, 6)] + [(True, i) for i in range(1, 4)])
def test_resume_each_identity_write(tmp_path, monkeypatch, seat, later, stop):
    """Stop after each durable write. Old exchanges must open with exactly the original IDs."""
    from core import partner_identities as ids, names
    scope = (names.check_installation_settings(work_threads="staging"), "dev", names.principal(), seat, "chat")
    messages = {"ask": ("owner", "fixture")}
    if later:
        old = ids.bind_messages(tmp_path, scope, messages)
        messages["reply"] = (seat, "answer")
    writes = []
    publish = ids.write_document
    def stop_after(path, data):
        publish(path, data)
        writes.append(data)
        if len(writes) == stop:
            raise OSError("power loss")

    with monkeypatch.context() as m:
        m.setattr(ids, "write_document", stop_after)
        with pytest.raises(OSError, match="power loss"):
            ids.bind_messages(tmp_path, scope, messages)
    expected = writes[0]["data"]
    if later:
        assert ids.by_conversation(tmp_path, old["conversation"]) == expected
        assert expected["turns"]["ask"] == old["turns"]["ask"]
    assert ids.bind_messages(tmp_path, scope, messages) == expected
    assert ids.by_conversation(tmp_path, expected["conversation"]) == expected
    path, = (tmp_path / "identities").glob("*.json")
    path.rename(tmp_path / "lost")
    with pytest.raises(ids.IdentityUnavailable):
        ids.bind_messages(tmp_path, scope, messages)


@pytest.mark.parametrize("damage", ["missing", "different", "bad-transition", "wrong-link"])
def test_unrelated_damage_is_not_interruption(tmp_path, monkeypatch, damage):
    """An unfinished later write cannot heal an unrelated loss, mutation or conflicting link."""
    from core import partner_identities as ids, names
    scope = (names.check_installation_settings(work_threads="staging"), "dev", names.principal(), "mc", "chat")
    old = ids.bind_messages(tmp_path, scope, {"ask": ("owner", "fixture")})
    publish = ids.write_document
    def interrupt(path, data):
        publish(path, data)
        raise OSError("stop")
    with monkeypatch.context() as m:
        m.setattr(ids, "write_document", interrupt)
        with pytest.raises(OSError):
            ids.bind_messages(tmp_path, scope, {"next": ("mc", "reply")})
    path, = (tmp_path / "identities").glob("*.json")
    anchor = tmp_path / "identity-records" / path.name
    if damage == "missing":
        path.rename(tmp_path / "lost")
    elif damage == "different":
        publish(path, dict(old, salt="changed"))
    elif damage == "bad-transition":
        publish(anchor, dict(ids.read_document(anchor), transition="bad"))
    else:
        publish(tmp_path / "identity-links" / ("native-" + path.stem), {"conversation": "other"})
    before = anchor.read_bytes()
    with pytest.raises(ids.IdentityUnavailable):
        ids.by_conversation(tmp_path, old["conversation"])
    assert anchor.read_bytes() == before


def test_missing_map_command_preserves_existing_state(tmp_path):
    """Manual recovery must preserve IDs, refuse conflicting links and never overwrite a map."""
    import subprocess
    import sys
    from core import partner_identities as ids, names
    scope = (names.check_installation_settings(work_threads="staging"), "dev", names.principal(), "cos", "chat")
    data = ids.bind_messages(tmp_path, scope, {"ask": ("owner", "sample")})
    cid = data["conversation"]
    def repair():
        return subprocess.run([sys.executable, "-B", "-m", "core.partner_identities",
                               "--root", str(tmp_path), "--restore-missing", cid], capture_output=True)
    path, = (tmp_path / "identities").glob("*.json")
    original = path.read_bytes()
    assert repair().returncode != 0 and path.read_bytes() == original
    path.rename(tmp_path / "lost")
    link = tmp_path / "identity-links" / ("native-" + path.stem)
    prior = link.read_bytes()
    link.write_text("{}")
    assert repair().returncode != 0 and not path.exists()
    link.write_bytes(prior)
    assert repair().returncode == 0
    assert ids.by_conversation(tmp_path, cid) == data and path.read_bytes() == original
