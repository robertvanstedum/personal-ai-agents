from hashlib import sha256
from uuid import uuid4

import pytest

from domains.cos.history import History
from domains.cos import work_files as W
from test_confer_files import cos, folders


OWNER = dict(origin="owner", principal="robert")
HEADERS = {"X-Minimoi-Username":"robert", "X-Minimoi-User-Tier":"owner"}


@pytest.fixture
def chat(cos, monkeypatch):
    for k, v in dict(MINIMOI_COS_FLOW="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby",
                     COS_OWNER_PRINCIPAL="robert", BASE_URL="https://dev.minimoi.ai", COS_STORE_ENVIRONMENT="dev").items():
        monkeypatch.setenv(k, v)
    history = History(cos._conversations_dir, "dev")
    monkeypatch.setattr(cos, "_history", history)
    cid = history.ensure_default()["conversation_id"]

    def say(text, uploads=None, request_id=None, binding=OWNER, chat=cid):
        body = dict(conversation_id=chat, request_id=request_id or str(uuid4()), text=text, attachments=uploads or [])
        payload, code = cos._ui_turn(body, binding)
        assert code == 200, payload
        return payload
    return cos, say, cid


def test_archival_upload_long_text_handoff_and_replay(chat):
    app, say, cid = chat
    raw = b"first\r\n"+b"abc "*12000+b"middle\r\n"+b"def "*12000+b"last\r\n"
    uploaded = app._cos_files.save_upload("evidence.txt", raw)["file_id"]
    rid = str(uuid4())
    result = say("Save the attached file as transcript.txt", [uploaded], rid)
    assert result["history"]["reply_saved"]
    replay = say("Save the attached file as transcript.txt", [uploaded], rid)
    assert replay["history"]["replayed"] and replay["files"] == result["files"]
    meta, = result["files"]
    assert meta["sha256"] == sha256(raw).hexdigest()
    assert meta["bytes"] == len(raw) and meta["revision"] == 1
    for page, marker in [(1, "first"), (17,"middle"), (33,"last")]:
        assert marker in say(f"/file read transcript.txt {page}")["reply"]
    assert "Page 17" in say("/file find transcript.txt middle")["reply"]
    doc = say("/file handoff transcript.txt@1")
    assert "No message" in doc["reply"] and doc["files"] == [meta]
    assert say("/file download transcript.txt")["files"] == [meta]
    client = app.app.test_client()
    url = "/ui/"+meta["url"]
    for headers in [{}, dict(HEADERS, **{"X-Minimoi-User-Tier":"guest"}), dict(HEADERS, **{"X-Minimoi-Username":"other"})]:
        assert client.get(url, headers=headers).status_code == 404
    response = client.get(url, headers=HEADERS)
    assert response.status_code == 200 and response.data == raw
    assert response.headers["X-Content-SHA256"] == meta["sha256"]
    assert "no-store" in response.headers["Cache-Control"]
    b = dict(OWNER, history=dict(conversation_id=cid, turn_id=doc["history"]["turn_id"]))
    assert W.read_verified(app._history, b, "transcript.txt@1") == (meta, raw)
    with pytest.raises(W.WorkRefused):
        W.read_verified(app._history, b, "transcript.txt")
    assert app._test_sent == []


def test_revisions_current_owner_only_and_corruption(chat):
    app, say, cid = chat
    one = say("/file write brief.md\nA\n")["files"][0]
    assert "No change" in say("/file write brief.md\nB")["reply"]
    two = say("/file write brief.md@1\nB")["files"][0]
    assert two["revision"] == 2
    assert "No change" in say("/file write brief.md@1\nC")["reply"]
    assert "offset 0" in say("/file compare brief.md@1 brief.md@2")["reply"]
    assert say("/file download brief.md@1")["files"] == [one]
    assert "brief.md@2" in say("/file list")["reply"]
    other = app._history.create("Other")["conversation_id"]
    private = app._history.create("Private", private=True)["conversation_id"]
    assert "files" not in say("/file download brief.md", chat=other)
    assert "files" not in say("/file write brief.md\nC", chat=private)
    for binding in (None, dict(OWNER, origin="service:mc"), dict(OWNER,principal="other")):
        assert "files" not in say("/file download brief.md", binding=binding)
    with W._db(app._history, write=True) as db:
        db.execute("UPDATE work SET content=? WHERE rev=2", (b"C",))
    db.close()
    assert "failed verification" in say("/file download brief.md@2")["reply"]
    assert app.app.test_client().get("/ui/"+two["url"], headers=HEADERS).status_code==404
    assert app._test_sent == []


def test_prior_reply_and_resume(chat):
    app, say, cid = chat
    assert "No completed" in say("/file save one.md")["reply"]
    result = say("Prepare a decision brief")
    meta, = say("Save your last reply as brief.md")["files"]
    assert meta["sha256"] == sha256(result["reply"].encode()).hexdigest()
    say("Resume my assignment")
    prompt = app._test_sent[-1][1]["system_prompt"]
    assert "brief.md@1" in prompt and "accountable lead" in prompt and "CoS delivery history unavailable" in prompt
    assert len(app._test_sent) == 2


def test_an_unreadable_working_file_list_is_an_error_not_an_empty_list(chat):
    app, say, cid = chat
    client, url = app.app.test_client(), "/ui/files?conversation_id=" + cid
    assert client.get(url, headers=HEADERS).json["files"] == []            # nothing saved yet
    say("/file write plan.txt\nFirst")
    assert len(client.get(url, headers=HEADERS).json["files"]) == 1
    (app._history.base / ".cos-work" / "documents.sqlite").write_bytes(b"not a database" * 100)
    assert client.get(url, headers=HEADERS).status_code == 503


def test_the_page_reads_a_failed_list_as_failed_and_the_phone_button_is_a_full_touch_target():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    page = (root / "domains/cos/templates/cos_ui.html").read_text()
    loader = page[page.index("async function loadCosFiles()"):page.index("getElementById('cos-files').addEventListener")]
    assert "if (!r.ok) throw" in loader and "dataset.failed = '1'" in loader
    css = (root / "core/founders_ui/static/founders.css").read_text()
    assert ".phone-tools #files-open{height:44px;min-width:44px;" in css
    assert ".mc-floorbar .fb-rail{display:inline-flex;align-items:center;justify-content:center;height:44px;" in css     # Master Craftsman's, the same
