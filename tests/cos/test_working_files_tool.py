"""Issue 977: Chief of Staff's lookup tool finds and opens the owner's working files. Fabricated files only."""
import hashlib

from core.shared_files import host_working
from core.shared_files.host_inject import FLAG as SEALED_FLAG, JOURNAL_ENV, reset
from domains.cos.binding import BindingStore
from domains.cos.store.writer import StoreWriter
from domains.cos.tool_listener import create_app
from tests.cos.test_cos_binding import PUBLIC
from tests.cos.test_cos_tool_listener import INST, RUN, TOKEN, USER, auth, sealed
from tests.shared_files.test_working_files import DRAFT, FOLDER, Store, registry
from core.shared_files.working_replica import sync

URL = "/internal/cos/v1/tools/cos_shared_lookup"


def setup(tmp_path, monkeypatch, *, on=True, origin="owner", scope="owner", history_reader=lambda cid: {"conversation_id": cid}):
    reset()
    s = Store()
    s.put(DRAFT, "# Overnight work spec v1.2\nAutonomous work is checked every 10 minutes.\n")
    replica = (tmp_path / "replica").resolve()
    replica.mkdir(parents=True)
    assert sync(s, FOLDER, replica, owner="fixture")["ok"]
    monkeypatch.delenv(SEALED_FLAG, raising=False)               # production: the synthetic lookup is off
    if on:
        monkeypatch.setenv(host_working.FLAG, "1")
    else:
        monkeypatch.delenv(host_working.FLAG, raising=False)
    monkeypatch.setenv(host_working.ROOT_ENV, str(replica))
    monkeypatch.setenv(host_working.REGISTRY_ENV, str(registry(tmp_path)))
    monkeypatch.setenv(JOURNAL_ENV, str(tmp_path / "calls.sqlite"))
    bindings = BindingStore(tmp_path / "b" / "bindings.sqlite3", "prod")
    bindings.start_epoch("e1")
    bindings.register_instance(INST, public_key=PUBLIC)
    assert bindings.record("t1", principal="fixture", origin=origin, scope=scope, audience="chat",
                           agent_entry="cos-agent-a", session_user=USER, lifetime_s=60, owner_request_id="request",
                           supersession_key="owner:chat", source_ref={"conversation_id": "chat", "turn_id": "t1"})
    assert bindings.attach_run("t1", RUN.format(1))
    client = create_app(bindings=bindings, history_reader=history_reader, writer=StoreWriter(tmp_path / "store", "prod"),
                        token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(), wait_s=0).test_client()
    client.post("/internal/cos/v1/instance", json={"instance": INST}, headers=auth())
    return client, s, replica


def call(client, arguments, name="c1"):
    return client.post(URL, json={"arguments": arguments}, headers=sealed(run=1, call=name)).get_json()


def test_find_then_open_on_a_production_binding(tmp_path, monkeypatch):
    client, _, _ = setup(tmp_path, monkeypatch)
    found = call(client, {"operation": "lookup", "find": "autonomous work"})
    assert found["status"] == "done", found
    hit, = found["data"]["hits"]
    assert hit["path"] == DRAFT and "last checked the store" in found["data"]["freshness"]["working"]["say"]
    doc = call(client, {"operation": "lookup", "open": hit["reference"]}, "c2")
    assert doc["status"] == "done" and "10 minutes" in doc["data"]["text"]


def test_switched_off_is_unavailable(tmp_path, monkeypatch):
    client, _, _ = setup(tmp_path, monkeypatch, on=False)
    out = call(client, {"find": "overnight"})
    assert (out["status"], out["code"]) == ("refused", "tool_unavailable")


def test_half_formed_call_is_told_what_to_send(tmp_path, monkeypatch):
    client, _, _ = setup(tmp_path, monkeypatch)
    for bad in ({}, {"planning": "x"}, {"find": "a", "open": "b"}):
        out = call(client, bad, "c%d" % len(bad))
        assert (out["status"], out["code"]) == ("refused", "arguments_invalid"), out


def test_refusals_carry_no_file_name(tmp_path, monkeypatch):
    client, _, replica = setup(tmp_path, monkeypatch)
    missing = call(client, {"open": "initiatives/INIT-2026-0099-harbor/NOT_THERE.md"})
    assert (missing["status"], missing["code"]) == ("refused", "not_a_current_file")
    (replica / "index.json").unlink()                              # no verified copy: "could not check"
    gone = call(client, {"find": "overnight"}, "c2")
    assert (gone["status"], gone["code"]) == ("refused", "lookup_unavailable")
    assert "does not mean the file does not exist" in gone["message"]
    for out in (missing, gone):
        assert "OVERNIGHT" not in str(out) and "INIT-" not in str(out) and "NOT_THERE" not in str(out)


def test_a_turn_that_is_not_the_owner_s_own_is_denied(tmp_path, monkeypatch):
    client, _, _ = setup(tmp_path, monkeypatch, origin="service:mc")   # e.g. Master Craftsman writing to her
    out = call(client, {"find": "overnight"})
    assert (out["status"], out["code"]) == ("refused", "lookup_denied") and "OVERNIGHT" not in str(out), out


def test_past_the_limit_for_one_reply_is_a_plain_refusal_not_an_unknown_outcome(tmp_path, monkeypatch, caplog):
    # Production, 29 December: three lookups past the limit were answered "could not confirm, tell Robert", each
    # with an error and a traceback in the log.
    from domains.cos.tool_listener import LIMITS
    client, _, _ = setup(tmp_path, monkeypatch)
    for n in range(LIMITS["cos_shared_lookup"]):
        assert call(client, {"find": "autonomous work"}, "c%d" % n)["status"] == "done"
    with caplog.at_level("ERROR"):
        out = call(client, {"find": "autonomous work"}, "over")
    assert (out["status"], out["code"]) == ("refused", "quota_exceeded"), out
    assert str(LIMITS["cos_shared_lookup"]) in out["message"] and "Nothing was read" in out["message"]
    assert not caplog.records
