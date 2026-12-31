"""Flag-off isolation of same-named CoS downloads. Synthetic writers only."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4
import os
import sys
from unittest.mock import MagicMock

import pytest

from domains.cos import files as cos_files
from domains.cos import turn_files
from domains.cos.history import History, turn_id_for, push_raise
from test_cos_binding import RUN, USER, clock, store
from turn_outputs import Destination, Outputs


OWNER = {"X-Minimoi-Username": "fixture", "X-Minimoi-User-Tier": "owner"}


@pytest.fixture(autouse=True)
def flag_off(monkeypatch):
    monkeypatch.delenv("COS_TURN_OUTPUTS", raising=False)


@pytest.fixture
def folders(tmp_path):
    inbox, outbox = tmp_path / "inbox", tmp_path / "outbox"
    inbox.mkdir(), outbox.mkdir()
    return inbox, outbox


@pytest.fixture
def files(folders):
    return cos_files.CosFiles(*folders, "/in", "/out")


def _history(tmp_path, monkeypatch):
    monkeypatch.setattr(push_raise, "reply_saved", lambda *args: None)
    return History(tmp_path / "history", "dev")


def _open(history, channel):
    cid = history.create("fixture")["conversation_id"]
    tid = turn_id_for(None)
    history.begin(dict(schema="minimoi.cos.send/1", conversation_id=cid, turn_id=tid,
                       text="create report", channel=channel))
    return cid, tid


def test_same_name_typed_and_voice_stay_distinct(files, folders, tmp_path, monkeypatch):
    hist = _history(tmp_path, monkeypatch)
    outbox = folders[1]
    typed, voice = _open(hist, "web"), _open(hist, "voice")
    batches, receipts = [], []
    for (cid, tid), body, channel in ((typed, b"typed", "web"), (voice, b"voice", "voice")):
        before = files.snapshot()
        (outbox / "report.md").write_bytes(body)
        dest = turn_files.destination("fixture", cid, tid)
        batches.append(turn_files.stage(files, dest, before))
        hist.answer(cid, tid, "saved")
        receipts.append(turn_files.release(batches[-1], dict(reply_saved=True, status="answered")))
    a, b = receipts[0][0], receipts[1][0]
    assert a["url"] != b["url"] and a["path"] != b["path"]
    assert a["name"] == b["name"] == "report.md"
    assert turn_files.get(files, a["path"].split("/")[-1], owner="fixture", chat=typed[0],
                          history=hist) == ("report.md", b"typed")
    assert turn_files.get(files, b["path"].split("/")[-1], owner="fixture", chat=voice[0],
                          history=hist) == ("report.md", b"voice")
    with pytest.raises(PermissionError):
        turn_files.get(files, a["path"].split("/")[-1], owner="fixture", chat=voice[0], history=hist)
    with pytest.raises(PermissionError):
        turn_files.get(files, a["path"].split("/")[-1], owner="other", chat=typed[0], history=hist)
    assert os.getenv("COS_TURN_OUTPUTS") in (None, "", "0")


@pytest.mark.parametrize("outcome", ["stop", "fail"])
def test_stopped_or_failed_turn_cannot_download(files, folders, tmp_path, monkeypatch, outcome):
    hist = _history(tmp_path, monkeypatch)
    cid, tid = _open(hist, "web")
    before = files.snapshot()
    (folders[1] / "report.md").write_bytes(b"secret")
    dest = turn_files.destination("fixture", cid, tid)
    batch = turn_files.stage(files, dest, before)
    if outcome == "stop":
        hist.stop(cid, tid, lambda: None)
    else:
        hist.fail(cid, tid, "upstream_error")
    assert turn_files.release(batch, dict(reply_saved=False, status="failed")) == []
    with files._isolated_outputs._tx() as db:
        assert db.execute("SELECT count(*) FROM files").fetchone() == (0,)
    with pytest.raises(PermissionError):
        files._isolated_outputs.download(
            dest.turn, permitted=lambda _: True, deliver=lambda *a: a)


def test_binding_revoke_denies_download(files, folders, tmp_path, monkeypatch, store):
    hist = _history(tmp_path, monkeypatch)
    cid, tid = _open(hist, "web")
    host = str(UUID(tid[2:]))
    assert store.record(host, principal="fixture", origin="owner", scope="owner", audience=cid,
                        agent_entry="cos-agent-a", session_user=USER, lifetime_s=60,
                        owner_request_id="request-1", supersession_key="owner:" + cid,
                        source_ref={"conversation_id": cid, "turn_id": tid})
    assert store.attach_run(host, RUN.format(1))
    before = files.snapshot()
    (folders[1] / "report.md").write_bytes(b"typed")
    dest = turn_files.destination("fixture", cid, tid)
    rec, = turn_files.release(turn_files.stage(files, dest, before),
                              dict(reply_saved=True, status="answered"))
    hist.answer(cid, tid, "saved")
    store.end(host)
    ref = rec["path"].split("/")[-1]
    assert turn_files.get(files, ref, owner="fixture", chat=cid, history=hist, bindings=store)[1] == b"typed"
    store.revoke(host)
    with pytest.raises(PermissionError):
        turn_files.get(files, ref, owner="fixture", chat=cid, history=hist, bindings=store)


def test_interleaved_synthetic_writers_keep_bytes(tmp_path, monkeypatch):
    monkeypatch.delenv("COS_TURN_OUTPUTS", raising=False)
    outputs = Outputs(tmp_path / "outputs")
    a = Destination("fixture", "typed", "A")
    b = Destination("fixture", "voice", "B")
    barrier = Barrier(2)

    def work(dest, data):
        write = outputs.begin(dest)
        write("report.md", data)
        barrier.wait(timeout=5)
        return outputs.finish(dest, publish=True)[0]

    with ThreadPoolExecutor(2) as pool:
        ra, rb = list(pool.map(lambda p: work(*p), ((a, b"one"), (b, b"two"))))
    assert ra["url"] != rb["url"]
    assert outputs.download(ra["url"].split("/")[-1], permitted=lambda d: d == a,
                            deliver=lambda n, d: d) == b"one"
    assert outputs.download(rb["url"].split("/")[-1], permitted=lambda d: d == b,
                            deliver=lambda n, d: d) == b"two"


@pytest.fixture
def cos(monkeypatch, tmp_path, folders):
    for name in ("apscheduler", "apscheduler.schedulers", "apscheduler.schedulers.background",
                 "apscheduler.triggers", "apscheduler.triggers.cron", "apscheduler.triggers.interval"):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@127.0.0.1:1/none")
    monkeypatch.setenv("DISABLE_TELEGRAM_POLL", "1")
    monkeypatch.setenv("COS_BACKEND_TYPE", "grok")
    monkeypatch.setenv("MINIMOI_LIMITS_DIR", str(tmp_path / "limits"))
    monkeypatch.setenv("COS_REMINDERS_DIR", str(tmp_path / "reminders"))
    monkeypatch.setenv("COS_FILES_INBOX", str(folders[0]))
    monkeypatch.setenv("COS_FILES_OUTBOX", str(folders[1]))
    monkeypatch.setenv("COS_AGENT_INBOX", "/minimoi/cos/inbox")
    monkeypatch.setenv("COS_AGENT_OUTBOX", "/minimoi/cos/outbox")
    (tmp_path / "conversations").mkdir()
    monkeypatch.setenv("COS_CONVERSATIONS_DIR", str(tmp_path / "conversations"))
    monkeypatch.setenv("COS_STORE_ENVIRONMENT", "dev")
    monkeypatch.delenv("MINIMOI_COS_MANAGED_REALTIME", raising=False)
    monkeypatch.delenv("COS_TURN_OUTPUTS", raising=False)
    monkeypatch.setattr(push_raise, "reply_saved", lambda *args: None)
    sys.modules.pop("domains.cos.chief_of_staff", None)
    import domains.cos.chief_of_staff as module

    def no_network(*args, **kwargs):
        raise AssertionError("unexpected network call")
    monkeypatch.setattr(module.requests, "post", no_network)
    monkeypatch.setattr(module.requests, "get", no_network)
    sent = []

    class Backend:
        backend_label, model_label = "fake", "fake-model"
        payload = b"# result\n"

        def call_backend(self, prompt, context, tool_policy):
            sent.append((prompt, context))
            (folders[1] / "report.md").write_bytes(Backend.payload)
            return "Here is the report."
    monkeypatch.setattr(module, "_backend", Backend())
    module._test_sent, module._TestBackend = sent, Backend
    yield module
    sys.modules.pop("domains.cos.chief_of_staff", None)


def test_a_refused_or_unreadable_list_is_an_error_never_an_empty_list(cos, monkeypatch):
    # Issue 971: the page shows an empty list as "no files", so a failure may not look like one.
    client, url = cos.app.test_client(), "/ui/files?conversation_id=" + cos._history.create("fixture")["conversation_id"]
    empty = client.get(url, headers=OWNER)
    assert empty.status_code == 200 and empty.json == {"files": [], "available": True}
    assert client.get("/ui/files?conversation_id=", headers=OWNER).json["files"] == []          # a new chat has no id yet
    for headers in ({}, {"X-Minimoi-User-Tier": "owner"}, {**OWNER, "X-Minimoi-User-Tier": "guest"}):
        refused = client.get(url, headers=headers)
        assert refused.status_code == 403 and refused.json["error"] and "files" not in refused.json
    from pathlib import Path
    Path(turn_files.store_for(cos._cos_files).path).write_bytes(b"not a database" * 100)
    broken = client.get(url, headers=OWNER)
    assert broken.status_code == 503 and broken.json["error"] and "files" not in broken.json


def test_files_whose_turn_record_cannot_be_read_are_an_error(cos, monkeypatch):
    monkeypatch.setattr(cos.model_route, "for_turn", lambda *a, **k: None)
    cid = cos._history.create("fixture")["conversation_id"]
    sent, _code = cos._ui_turn(dict(conversation_id=cid, text="create report", _owner="fixture"), dict(origin="owner", principal="fixture"))
    assert sent["files"]
    with open(cos._history._turns_path(cid), "ab") as record:
        record.write(b"{broken\n")
    assert cos.app.test_client().get("/ui/files?conversation_id=" + cid, headers=OWNER).status_code == 503


def test_typed_and_voice_http_same_name(cos, monkeypatch):
    assert os.getenv("COS_TURN_OUTPUTS") in (None, "", "0")
    assert getattr(cos._cos_files, "turn_delivery", None) is None
    client = cos.app.test_client()
    monkeypatch.setattr(cos.model_route, "for_turn", lambda *a, **k: None)
    hist = cos._history
    web = hist.create("fixture")["conversation_id"]
    voice = hist.create("fixture")["conversation_id"]
    binding = dict(origin="owner", principal="fixture")
    cos._TestBackend.payload = b"typed"
    typed, code = cos._ui_turn(dict(conversation_id=web, text="create report", _owner="fixture"), binding)
    assert code == 200 and typed["files"][0]["name"] == "report.md", typed
    cos._TestBackend.payload = b"voice"
    spoken, code = cos._ui_turn(dict(conversation_id=voice, text="create report", channel="html_voice",
                                     _user_id="fixture", _owner="fixture"), binding)
    assert code == 200 and spoken["files"][0]["name"] == "report.md", spoken
    a, b = typed["files"][0], spoken["files"][0]
    assert a["url"] != b["url"] and a["path"].startswith("turn/")
    assert a["url"] == "files/" + a["path"] + "?conversation_id=" + web
    assert client.get("/ui/" + a["url"], headers=OWNER).data == b"typed"
    assert client.get("/ui/" + b["url"], headers=OWNER).data == b"voice"
    assert "no-store" in client.get("/ui/" + a["url"], headers=OWNER).headers["Cache-Control"]
    assert client.get("/ui/files/report.md", headers=OWNER).status_code == 404
    listed = client.get("/ui/files?conversation_id=" + web, headers=OWNER).json["files"]
    assert listed == [a]
    assert client.get("/ui/" + a["url"].replace(web, voice), headers=OWNER).status_code == 404
    for headers in ({}, {**OWNER, "X-Minimoi-Username": "other"}, {**OWNER, "X-Minimoi-User-Tier": "guest"}):
        assert client.get("/ui/" + a["url"], headers=headers).status_code in (403, 404)
    other = hist.create("fixture")["conversation_id"]
    cos._TestBackend.payload = b"stopped"
    body = dict(conversation_id=other, text="create report", _owner="fixture")
    original_answer = hist.answer

    def stop_first(cid, tid, *args, **kw):
        if cid == other:
            hist.stop(cid, tid, lambda: None)
        return original_answer(cid, tid, *args, **kw)
    monkeypatch.setattr(hist, "answer", stop_first)
    stopped, code = cos._ui_turn(body, binding)
    assert code == 200 and not stopped.get("files"), stopped
    assert client.get("/ui/files?conversation_id=" + other, headers=OWNER).json["files"] == []
    assert client.get("/ui/" + a["url"], headers=OWNER).data == b"typed"
