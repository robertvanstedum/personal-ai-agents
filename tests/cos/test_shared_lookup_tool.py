"""CoS Planning lookup tool. Synthetic Harbor snapshots, host-injected."""
import hashlib
import time

from domains.cos.binding import BindingStore
from domains.cos.store.writer import StoreWriter
from domains.cos.tool_listener import create_app
from tests.cos.test_cos_binding import PUBLIC
from tests.cos.test_cos_tool_listener import INST, RUN, TOKEN, USER, auth, sealed
from core.shared_files.host_inject import AGE_ENV, FLAG, JOURNAL_ENV, ROOT_ENV, reset, write_harbor


def _client(tmp_path, bindings):
    client = create_app(
        bindings=bindings, writer=StoreWriter(tmp_path / "store", "dev"),
        token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(), wait_s=0,
    ).test_client()
    client.post("/internal/cos/v1/instance", json={"instance": INST}, headers=auth())
    return client


def _store(tmp_path):
    bindings = BindingStore(tmp_path / "b" / "bindings.sqlite3", "dev")
    bindings.start_epoch("e1")
    bindings.register_instance(INST, public_key=PUBLIC)
    return bindings


def test_flag_off_refuses(tmp_path, monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    client = _client(tmp_path, _store(tmp_path))
    out = client.post(
        "/internal/cos/v1/tools/cos_shared_lookup",
        json={"arguments": {"planning": "harbor-01", "view": "working"}},
        headers=sealed(),
    ).get_json()
    assert out["status"] == "refused"
    assert out["code"] == "tool_unavailable"


def test_harbor_working_hit(tmp_path, monkeypatch):
    reset()
    root = tmp_path / "sealed"
    write_harbor(root, checked=time.time())
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(ROOT_ENV, str(root))
    monkeypatch.setenv(AGE_ENV, "2592000")
    monkeypatch.setenv(JOURNAL_ENV, str(root / "calls.sqlite"))
    store = _store(tmp_path)
    assert store.record(
        "t1", principal="fixture", origin="owner", scope="owner",
        audience="chat", agent_entry="cos-agent-a", session_user=USER, lifetime_s=60,
        owner_request_id="request", supersession_key="owner:chat",
        source_ref={"conversation_id": "chat", "turn_id": "t1"},
    )
    assert store.attach_run("t1", RUN.format(1))
    client = _client(tmp_path, store)
    out = client.post(
        "/internal/cos/v1/tools/cos_shared_lookup",
        json={"arguments": {"planning": "harbor-01", "view": "working"}},
        headers=sealed(run=1, call="find"),
    ).get_json()
    assert out["status"] == "done", out
    hit, = out["data"]["hits"]
    assert hit["source"] == "working"
    assert hit["revision"] == "7"
    assert hit["topic"] == "Harbor initiative pier ledger"
    replay = client.post(
        "/internal/cos/v1/tools/cos_shared_lookup",
        json={"arguments": {"planning": "harbor-01", "view": "working"}},
        headers=sealed(run=1, call="find"),
    ).get_json()
    assert replay["status"] == "refused"
    empty = client.post(
        "/internal/cos/v1/tools/cos_shared_lookup",
        json={"arguments": {"planning": "harbor-01", "view": "published"}},
        headers=sealed(run=1, call="pub"),
    ).get_json()
    assert empty["status"] == "done"
    assert empty["data"]["hits"] == []
