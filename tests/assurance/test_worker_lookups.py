"""Worker turns may look up files and records. They stay non-owner and cannot write."""
import hashlib

from core.mc_tools import read_only
from domains.cos.binding import BindingStore, TurnBinder
from domains.cos.tool_listener import create_app
from tests.cos.test_cos_binding import PUBLIC
from tests.cos.test_cos_tool_listener import INST, RUN, TOKEN, USER, auth, sealed
from domains.cos.store.writer import StoreWriter


def _bindings(tmp_path):
    store = BindingStore(tmp_path / "b" / "bindings.sqlite3", "dev")
    store.start_epoch("e1")
    store.register_instance(INST, public_key=PUBLIC)
    return store


def test_an_assurance_binding_is_read_only_and_keeps_the_saved_turn(tmp_path):
    store = _bindings(tmp_path)
    turn = TurnBinder(store).begin(
        turn_id="t1", session_user=USER, agent_entry="cos-agent-a", conversation_id="chat",
        meeting_scope=None,
        binding={"origin": "assurance", "principal": "assurance-worker", "owner_request_id": "req",
                 "history": {"conversation_id": "chat", "turn_id": "t1"}},
    )
    assert turn == "t1"
    bound = store.trace("t1")["binding"]
    assert bound["origin"] == "assurance" and bound["read_only"] == 1
    assert "chat" in bound["source_ref"]


def test_a_worker_turn_cannot_write_and_an_owner_lookup_stays_owner_only(tmp_path):
    store = _bindings(tmp_path)
    assert TurnBinder(store).begin(
        turn_id="t1", session_user=USER, agent_entry="cos-agent-a", conversation_id="chat",
        meeting_scope=None,
        binding={"origin": "assurance", "principal": "assurance-worker",
                 "history": {"conversation_id": "cosc-aaaaaaaaaaaa", "turn_id": "t1"}},
    )
    assert store.attach_run("t1", RUN.format(1))
    app = create_app(bindings=store, writer=StoreWriter(tmp_path / "store", "dev"),
                     token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(), wait_s=0,
                     history_reader=lambda cid: {"conversation_id": cid, "uat": True})
    client = app.test_client()
    assert client.post("/internal/cos/v1/instance", json={"instance": INST}, headers=auth()).status_code == 200
    refused = client.post("/internal/cos/v1/tools/cos_actions",
                          json={"arguments": {"operation": "open", "title": "Prepare deck"}},
                          headers=sealed(run=1, call="write")).get_json()
    assert refused["status"] == "refused" and refused["code"] == "read_only"
    from domains.cos.tool_listener import _assurance_chat
    bound = store.resolve(run_id=RUN.format(1), tool_call_id="find", instance_id=INST,
                          agent_id="cos-agent-a", session_user=USER, wait_s=0)
    assert _assurance_chat(bound, lambda cid: {"conversation_id": cid, "uat": True})
    assert not _assurance_chat(bound, lambda cid: {"conversation_id": cid, "uat": False})


def test_an_ordinary_chat_is_not_a_worker_lookup(tmp_path):
    store = _bindings(tmp_path)
    assert TurnBinder(store).begin(
        turn_id="t1", session_user=USER, agent_entry="cos-agent-a", conversation_id="chat",
        meeting_scope=None,
        binding={"origin": "assurance", "principal": "assurance-worker",
                 "history": {"conversation_id": "cosc-bbbbbbbbbbbb", "turn_id": "t1"}},
    )
    assert store.attach_run("t1", RUN.format(1))
    app = create_app(bindings=store, writer=StoreWriter(tmp_path / "store", "dev"),
                     token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(), wait_s=0,
                     history_reader=lambda cid: {"conversation_id": cid, "uat": False})
    client = app.test_client()
    client.post("/internal/cos/v1/instance", json={"instance": INST}, headers=auth())
    from domains.cos.tool_listener import _assurance_chat
    bound = store.resolve(run_id=RUN.format(1), tool_call_id="find", instance_id=INST,
                          agent_id="cos-agent-a", session_user=USER, wait_s=0)
    assert not _assurance_chat(bound, lambda cid: {"conversation_id": cid, "uat": False})
    assert client.post("/internal/cos/v1/tools/cos_shared_lookup",
                       json={"arguments": {"find": "brief"}},
                       headers=sealed(run=1, call="find")).get_json()["status"] == "refused"


def test_worker_reads_stop_at_file_and_record_lookups():
    read_only.mark("assurance-note", read_only.ASSURANCE)
    assert read_only.allowed("assurance-note", "minimoi_shared_lookup")
    assert read_only.allowed("assurance-note", "minimoi_planning_read")
    assert not read_only.allowed("assurance-note", "minimoi_recall")
    assert not read_only.allowed("assurance-note", "minimoi_vault_search")
    assert not read_only.allowed("assurance-note", "minimoi_issue_create")
    assert read_only.allowed("owner-note", "minimoi_issue_create")
