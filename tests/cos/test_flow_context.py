from dataclasses import replace
import json
import pytest

from core.mc_tools import staging_receipt
from domains.cos.binding import BindingStore
from domains.cos.confer_service import ConferTurnRequest, ConferTurnService
from domains.cos.flow_context import evidence
from domains.cos.history import History, backend_session
from domains.cos.mc_send import NOTE_PREFIX, ANSWERED_HEAD, NOT_ANSWERED_HEAD


@pytest.fixture
def flow(monkeypatch, tmp_path):
    chat = History(tmp_path / "chats", "dev")
    cid = chat.ensure_default()["conversation_id"]
    store = BindingStore(tmp_path / "binding.sqlite", "dev")
    for key, value in dict(MINIMOI_COS_FLOW="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby",
                           MINIMOI_FLOW_SOURCE="a"*40, BASE_URL="https://dev.minimoi.ai",
                           COS_CONVERSATIONS_DIR=str(chat.base), COS_TOOL_BINDINGS_FILE=str(store.path),
                           COS_STORE_ENVIRONMENT="dev", COS_OWNER_PRINCIPAL="robert").items():
        monkeypatch.setenv(key, value)
    receipt = tmp_path / "receipt"
    monkeypatch.setattr(staging_receipt, "OWNER", tmp_path.stat().st_uid)
    monkeypatch.setattr(staging_receipt, "RECORD", receipt)
    receipt.write_text(json.dumps(dict(commit="a"*40, environment="staging", state="verified",
                                       component="portal", branch=staging_receipt.BRANCH, image="sha256:"+"b"*64,
                                       at="2026-01-01T00:00:00Z")))
    words = "Is Package 43 in staging? Did MC pick up my handoff?"
    turn, _ = chat.begin(dict(schema="minimoi.cos.send/1", text=words, turn_id="t-"+"1"*32,
                              conversation_id=cid, channel="web"))
    request = ConferTurnRequest(words, "html_text", backend_session(cid),
                                binding=dict(origin="owner", principal="robert", history=dict(
                                    conversation_id=cid, turn_id=turn["turn_id"])))
    return chat, cid, store, request


def test_bound_owner_prompt_and_failure_closed(flow, monkeypatch):
    chat, cid, store, request = flow
    seen = []
    service = ConferTurnService(call_backend=lambda text, context, policy: seen.append((text, context, policy)) or "OK",
                                build_context=lambda: {}, increment_chat=lambda: None, backend_metadata=lambda: ("test", "test"))
    service.handle(request)
    text, context, policy = seen[0]
    assert text == request.text and not policy["mutation"]
    assert "a"*40 in context["system_prompt"] and "SPEC.md" in context["system_prompt"]
    assert "No CoS-to-MC delivery" in context["system_prompt"]
    monkeypatch.setenv("MINIMOI_FLOW_SOURCE", "c"*40)
    assert "Deployment unknown" in evidence(request) and "a"*40 not in evidence(request)
    for name, value in [("MINIMOI_ENV","production"), ("MINIMOI_ROLE","production"), ("COS_STORE_ENVIRONMENT","prod"),
                        ("BASE_URL","https://minimoi.ai"), ("MINIMOI_COS_FLOW","0")]:
        with monkeypatch.context() as m:
            m.setenv(name, value)
            assert not evidence(request)
    for b in [None, dict(request.binding, principal="guest"), dict(request.binding, origin="service:mc")]:
        assert not evidence(replace(request, binding=b))
    assert not evidence(replace(request, channel="guildhall"))
    assert not evidence(replace(request, conversation_id="other"))
    private = chat.create("Private", private=True)["conversation_id"]
    assert not evidence(replace(request, conversation_id=private, binding=dict(
        request.binding, history=dict(request.binding["history"], conversation_id=private))))


def test_no_cross_chat_or_false_pickup(flow):
    chat, cid, store, request = flow
    foreign = chat.create("Other")["conversation_id"]
    for n, state in enumerate(("unknown", "sent", "sent", "sent", "refused", "sent"), start=1):
        did = str(n)*40
        store.claim_delivery(did, f"turn-{n}", foreign if n == 6 else cid)
        store.finish_delivery(did, state, {"words":"sensitive refusal"})
        if n in (2, 3):
            chat.add_note(dict(schema="minimoi.cos.stream_note/1", note_id=NOTE_PREFIX+did,
                               conversation_id=cid, kind="consult", created_at="2026-01-02T10:00:00+00:00",
                               text=(ANSWERED_HEAD if n==2 else NOT_ANSWERED_HEAD)+"sensitive note"))
    output = evidence(request)
    assert "sensitive" not in output and "6"*40 not in output
    assert "1"*40+" outcome unknown" in output and "2"*40+" MC answered" in output
    assert "3"*40+" MC reported no answer" in output and "4"*40+" accepted by MC" in output
    assert "5"*40+" refused" in output and store.delivery("1"*40)["state"] == "unknown"
