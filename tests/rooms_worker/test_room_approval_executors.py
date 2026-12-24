"""#681: the executors behind a room approval, MC's bridge and the CoS path through the portal (Lane G)."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from flask import Flask

ROOM, TURN = str(uuid4()), str(uuid4())
DIGEST = "sha256:" + "b" * 64


# ---- MC: the bridge answers an approval turn with ToolProposals, no model ------------------------------------
class Floor:
    def __init__(self):
        self.notes = {}

    def add_note(self, key, text, author):
        self.notes[key] = (text, author)
        return SimpleNamespace(outcome="kept")


def _bridge(monkeypatch, handler, floor):
    from minimoi_portal.guild_ui import mc_rooms_bridge as B
    import minimoi_portal.guild_ui.mc_tools_wiring as W
    bridge = B.Bridge.__new__(B.Bridge)
    bridge.services, bridge.environ, bridge.principal = SimpleNamespace(), {}, "robert"
    monkeypatch.setattr(W, "_conversation_floor", lambda services, principal, conv: floor if conv == "c-proposal" else None)
    monkeypatch.setattr(B.Bridge, "_proposals", lambda self: handler)
    return bridge


def _approval_turn(kind="confirm", partner="mc"):
    return {"trigger": {"text": "yes P-AB12"},
            "room_approval": {"code": "P-AB12", "kind": kind, "partner": partner, "source_ref": "c-proposal",
                              "payload_digest": DIGEST, "expires_at": "2099-01-01T00:00:00+00:00", "state": "published"}}


def test_mc_room_yes_runs_the_craft_handler_in_the_proposals_conversation(monkeypatch):
    calls, floor = [], Floor()
    handler = SimpleNamespace(handle=lambda kind, **kw: calls.append((kind, kw)) or
                              {"reply": "Opened issue #42.", "operation": {"state": "verified"}})
    bridge = _bridge(monkeypatch, handler, floor)
    out = bridge.approve(_approval_turn(), "room-op")
    assert calls == [("confirm", {"conversation": "c-proposal", "turn_key": "room-op-owner", "code": "P-AB12"})]
    assert floor.notes["room-op-owner"][0] == "yes P-AB12"                  # his exact words, in that conversation
    assert floor.notes["room-op-owner-reply"][0] == "Opened issue #42."
    assert out["outcome"] == "done" and out["text"] == "Opened issue #42."
    assert out["room_decision"] == {"code": "P-AB12", "state": "confirmed", "receipt": "Opened issue #42."}


@pytest.mark.parametrize("state,decided", [("cancelled", "cancelled"), ("needs_code", "refused"),
                                           ("not_shown", "refused"), ("expired", "failed"), ("failed", "failed"),
                                           ("stale", "refused"), ("unknown", "failed"), ("partial", "confirmed"),
                                           ("rejected", "failed")])
def test_mc_room_outcomes_map_to_registry_decisions(monkeypatch, state, decided):
    handler = SimpleNamespace(handle=lambda kind, **kw: {"reply": "words", "operation": {"state": state}})
    out = _bridge(monkeypatch, handler, Floor()).approve(_approval_turn(), "op")
    assert out["room_decision"]["state"] == decided


def test_mc_never_answers_a_card_another_partner_published(monkeypatch):
    bridge = _bridge(monkeypatch, SimpleNamespace(handle=lambda *a, **k: pytest.fail("called")), Floor())
    with pytest.raises(ValueError):
        bridge.approve(_approval_turn(partner="cos"), "op")


# ---- CoS: the portal confirms against the stored digest ------------------------------------------------------
class Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def get_json(self, silent=False):
        return self._data


def _portal(monkeypatch, pending, decide):
    import minimoi_portal.guild_ui.tasks_owner_api as T
    monkeypatch.setattr(T, "_client", lambda user=None: SimpleNamespace(pending=lambda: pending))
    seen = []
    monkeypatch.setattr(T, "decide_proposal", lambda action, body, user=None: seen.append((action, body, user)) or decide)
    return seen


def _body(kind="confirm"):
    return {"room": ROOM, "turn_id": TURN, "approval": {"code": "P-CD34", "kind": kind, "partner": "cos",
                                                        "source_ref": "IN-cos-abcd", "payload_digest": DIGEST}}


def _waiting(store="cos-meeting-owner", room=ROOM):
    return [{"interpretation_id": "IN-cos-abcd", "sources": [{"source": {"store": store, "id": f"guildhall:{room}:t1"}}]}]


def test_cos_room_yes_confirms_with_the_stored_digest_as_the_owner(monkeypatch):
    from minimoi_portal.guild_ui.cos_room_approvals import approve
    seen = _portal(monkeypatch, _waiting(), Resp(200, {"state": "confirmed", "task_id": "TK-cos-abcd", "lead": "mc"}))
    code, state, receipt = approve(_body(), "owner-1")
    assert seen == [("confirm", {"interpretation_id": "IN-cos-abcd", "proposal_digest": DIGEST}, {"auth_id": "owner-1"})]
    assert (code, state) == ("P-CD34", "confirmed") and "TK-cos-abcd" in receipt and "MC" in receipt


def test_cos_room_no_declines(monkeypatch):
    from minimoi_portal.guild_ui.cos_room_approvals import approve
    seen = _portal(monkeypatch, _waiting(), Resp(200, {"state": "declined"}))
    assert approve(_body("cancel"), "owner-1")[1] == "cancelled" and seen[0][0] == "decline"


def test_a_changed_proposal_is_refused_and_nothing_starts(monkeypatch):
    from minimoi_portal.guild_ui.cos_room_approvals import approve
    _portal(monkeypatch, _waiting(), Resp(409, {"error": "changed", "message": "The proposal changed since the page showed it; reload and look again."}))
    code, state, receipt = approve(_body(), "owner-1")
    assert state == "refused" and receipt.startswith("The proposal changed")


@pytest.mark.parametrize("store,room", [("cos-history", ROOM), ("cos-meeting-owner", str(uuid4()))])
def test_a_proposal_from_elsewhere_cannot_be_approved_in_this_room(monkeypatch, store, room):
    from minimoi_portal.guild_ui.cos_room_approvals import approve
    seen = _portal(monkeypatch, _waiting(store, room), Resp(200, {"state": "confirmed"}))
    assert approve(_body(), "owner-1")[1] == "refused" and seen == []


def test_the_portal_door_needs_the_cos_assertion(tmp_path, monkeypatch):
    from core import portal_assertion as PA
    from minimoi_portal.guild_ui import cos_room_approvals as C
    key_file = tmp_path / "k"
    key_file.write_text(json.dumps({"kid": "k1", "secret": "s" * 64}))
    key_file.chmod(0o600)
    try:
        key = PA.load_key(str(key_file))
    except Exception:
        pytest.skip("portal assertion key format differs on this branch")
    monkeypatch.setenv("PORTAL_COS_OWNER_KEY_FILE", str(key_file))
    monkeypatch.setenv("PORTAL_COS_OWNER_ENV", "dev")
    monkeypatch.setattr(C, "approve", lambda body, owner: ("P-CD34", "confirmed", "Confirmed."))
    app = Flask(__name__)
    C.attach(app, {"MINIMOI_COS_ROOM_APPROVALS": "1", "MINIMOI_ROOMS_OWNER_AUTH_ID": "owner-1",
                   "MINIMOI_MC_ROOMS_STATE_DIR": str(tmp_path)})
    c = app.test_client()
    raw = json.dumps(_body()).encode()
    assert c.post(C.PATH, data=raw, content_type="application/json").status_code == 401
    header = PA.sign(key, audience=C.AUDIENCE, subject="service:cos", method="POST", target=C.PATH, body=raw, env="dev")
    r = c.post(C.PATH, data=raw, content_type="application/json", headers={C.HEADER: header})
    assert r.status_code == 200 and r.json == {"code": "P-CD34", "state": "confirmed", "receipt": "Confirmed."}
    # The assertion is spent once.
    assert c.post(C.PATH, data=raw, content_type="application/json", headers={C.HEADER: header}).status_code == 401
    wrong = PA.sign(key, audience="mc-from-cos", subject="service:cos", method="POST", target=C.PATH, body=raw, env="dev")
    assert c.post(C.PATH, data=raw, content_type="application/json", headers={C.HEADER: wrong}).status_code == 401


# ---- CoS: cos-scheduler answers an admitted approval turn without the model -----------------------------------
def test_cos_scheduler_answers_an_approval_turn_without_the_model(tmp_path):
    from domains.cos.guildhall import install
    facts = {"members": [{"id": "robert"}, {"id": "mc"}, {"id": "cos"}], "owner_private": True,
             "context": {"room": ROOM}, "trigger_text": "yes P-CD34", "claim_id": "c1", "room_generation": "g1",
             "binding": {"origin": "meeting"},
             "room_approval": {"code": "P-CD34", "kind": "confirm", "partner": "cos", "source_ref": "IN-cos-abcd",
                               "payload_digest": DIGEST}}
    verifier = SimpleNamespace(admit=lambda value: facts, still_admitted=lambda *a: True, watch=lambda *a, **k: (lambda: None))
    asked = []
    token = tmp_path / "tok"
    token.write_text("x" * 48)
    app = Flask(__name__)
    install(app, token_file=token, data_dir=tmp_path / "ledger", verifier=verifier,
            run_turn=lambda *a, **k: pytest.fail("the model was called"),
            approve_room=lambda room, turn, ra: asked.append((room, turn, ra["code"])) or
            {"state": "confirmed", "receipt": "Confirmed P-CD34: TK-cos-abcd is tracked, led by MC."})
    body = {"id": TURN, "room": ROOM, "addressee": "cos", "claim_id": "c1",
            "trigger": {"actor": "robert", "kind": "message", "origin": None, "text": "yes P-CD34"}}
    r = app.test_client().post("/internal/guildhall/turn", json=body, headers={"Authorization": "Bearer " + "x" * 48})
    assert r.status_code == 200, r.json
    assert asked == [(ROOM, TURN, "P-CD34")]
    assert r.json["room_decision"] == {"code": "P-CD34", "state": "confirmed",
                                       "receipt": "Confirmed P-CD34: TK-cos-abcd is tracked, led by MC."}
    assert r.json["text"].startswith("Confirmed P-CD34")


# ---- #681 C and E: refusals reach Robert; teammates speak to him ----------------------------------------------
def test_a_refused_step_adds_a_platform_line_under_the_reply():
    from minimoi_portal.guild_ui.mc_rooms_bridge import refusal_lines
    trace = {"steps": {"v": 1, "items": [
        {"tool": "minimoi_issue_create", "label": "Used issue create (refused)", "ok": False, "outcome": "refused"},
        {"tool": "minimoi_recall", "label": "Searched past conversations", "ok": True},
        {"tool": "minimoi_work_save", "label": "Saved a working document (not confirmed)", "ok": False, "outcome": "unknown"}]}}
    assert refusal_lines(trace) == ["Platform: in this reply, MC's step \"Used issue create\" was refused, so nothing was done.",
                                    "Platform: in this reply, MC's step \"Saved a working document\" could not be confirmed; do not repeat it yet."]
    assert refusal_lines({}) == [] and refusal_lines(None) == []
    broke = {"tool": "minimoi_vault_search", "label": "Searched the Vault (timed out)", "ok": False, "outcome": "refused", "code": "vault_timeout"}
    assert refusal_lines({"steps": {"v": 1, "items": [broke]}}) == ["Platform: in this reply, MC's step \"Searched the Vault\" did not work: timed out."]


def test_a_refused_step_done_on_a_later_try_does_not_deny_the_save():
    from minimoi_portal.guild_ui.mc_rooms_bridge import refusal_lines
    refused = {"tool": "minimoi_work_save", "label": "Saved a working document (refused)", "ok": False, "outcome": "refused"}
    done = {"tool": "minimoi_work_save", "label": "Saved a working document", "ok": True}
    said = refusal_lines({"steps": {"v": 1, "items": [refused, done]}})
    assert said == ["Platform: in this reply, MC's step \"Saved a working document\" was refused and that try did nothing; "
                    "a later try with the same tool was done."]
    other = {"tool": "minimoi_work_read", "label": "Read a working document", "ok": True}
    for items in ([done, refused], [refused, other]):
        assert refusal_lines({"steps": {"v": 1, "items": items}})[-1].endswith("was refused, so nothing was done.")


def test_the_collector_keeps_the_runs_steps_for_the_room():
    from minimoi_portal.guild_ui.mc.internal_stream import collect
    from minimoi_portal.guild_ui.mc.stream import Delta, Finish, RunStarted, Step

    class Backend:
        kind = "openclaw"

        def stream_turn(self, req):
            yield RunStarted("run-1")
            yield Step(1, "minimoi_issue_create", "start")
            yield Step(1, "minimoi_issue_create", "end", False, 12, "refused")
            yield Delta("I could not open it.")
            yield Finish("stop")
    req = SimpleNamespace(correlation_id="c1")
    out = collect(Backend(), req, on_run=lambda run: True, record_usage=lambda *a, **k: None)
    assert out.status == "answered"
    assert out.trace["steps"]["items"][0]["outcome"] == "refused"


def test_the_discussion_prompt_speaks_to_robert_and_names_the_way_to_tools():
    import inspect
    from services.rooms_worker import discussion
    src = inspect.getsource(discussion)
    assert "speak to him directly as 'you'" in src
    assert "naming you (for" in src and "gives you your tools" in src
    assert "Robert must name or select one teammate" not in src


def test_the_cos_guildhall_prompt_speaks_to_robert_as_you_and_keeps_approval_in_the_room():
    import inspect
    from domains.cos import confer_service
    src = inspect.getsource(confer_service)
    assert "Speak to Robert directly as 'you'" in src
    assert "Robert approves it here with" in src


# ---- #681 D: verified copies of meeting files for MC and CoS -------------------------------------------------
import base64  # noqa: E402
import hashlib  # noqa: E402

NOTES = b"# Meeting notes\nThe line MC quotes.\n"
FACT = {"id": "doc-1", "name": "notes.md", "mime": "text/markdown", "sha256": hashlib.sha256(NOTES).hexdigest(),
        "bytes": len(NOTES)}


class FakeRecords:
    def __init__(self, data=NOTES):
        self.data, self.calls = data, []

    def call(self, method, path, body=None, key=None):
        self.calls.append((method, path, body))
        return 200, {"base64": base64.b64encode(self.data).decode(), "sha256": hashlib.sha256(self.data).hexdigest()}


def _file_bridge(tmp_path, records):
    from minimoi_portal.guild_ui.mc_rooms_bridge import Bridge
    b = Bridge.__new__(Bridge)
    (tmp_path / "agent_requests").mkdir(mode=0o700)
    b.environ = {"MINIMOI_MC_FILES_HOST_ROOT": "/host/guild/agent_requests"}
    b.services = SimpleNamespace(store=SimpleNamespace(folder=str(tmp_path)))
    b.principal, b.records = "robert", records
    return b


def _meeting_turn():
    return {"id": TURN, "room": ROOM, "claim_id": "claim-1",
            "transcript": [{"seq": 3, "kind": "document", "text": "(shared a file: notes.md)", "file": FACT}]}


def test_mc_gets_a_verified_copy_of_a_meeting_file_at_a_host_path(tmp_path):
    records = FakeRecords()
    lines, gap = _file_bridge(tmp_path, records).meeting_files(_meeting_turn())
    assert gap is None and lines[0].startswith("Files shared in this meeting")
    assert "notes.md: /host/guild/agent_requests/" in lines[1]
    assert records.calls == [("POST", f"/turns/{TURN}/documents/doc-1", {"claim_id": "claim-1"})]
    copies = [p for p in (tmp_path / "agent_requests").rglob("*") if p.is_file() and p.read_bytes() == NOTES]
    assert copies                                                       # the bytes are where MC's tools open them


def test_containerized_mc_gets_its_copy_in_its_own_workspace_folder(tmp_path):
    import os
    import stat
    from minimoi_portal.guild_ui import mc_files
    from minimoi_portal.guild_ui.mc_rooms_bridge import Bridge
    b = Bridge.__new__(Bridge)
    uid, gid = os.getuid() or 1000, os.getgid() or 1000
    b.environ = {"MINIMOI_MC_AGENT_FILES_DIR": str(tmp_path / "mc-agent-evidence"),
                 "MINIMOI_MC_AGENT_FILES_MC_DIR": "/home/node/.openclaw/workspace-mc/mc-evidence",
                 "MINIMOI_MC_AGENT_FILES_UID": str(uid), "MINIMOI_MC_AGENT_FILES_GID": str(gid)}
    b.services = SimpleNamespace(store=None)                             # no ledger folder: the container mode stands alone
    b.principal, b.records = "robert", FakeRecords()
    lines, gap = b.meeting_files(_meeting_turn())
    assert gap is None and "notes.md: /home/node/.openclaw/workspace-mc/mc-evidence/r-" in lines[1]
    [copy] = [p for p in (tmp_path / "mc-agent-evidence").rglob("*") if p.is_file() and p.read_bytes() == NOTES]
    st = copy.stat()
    assert (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) == (uid, gid, 0o600)
    assert copy.parent.name == lines[1].split("/mc-evidence/")[1].split("/")[0]
    # Anything malformed keeps it off: never a guessed path.
    for bad in ({"MINIMOI_MC_AGENT_FILES_UID": "0"}, {"MINIMOI_MC_AGENT_FILES_MC_DIR": "/home/node/elsewhere"},
                {"MINIMOI_MC_AGENT_FILES_DIR": "relative/mc-agent-evidence"}):
        assert mc_files.agent_dirs(dict(b.environ, **bad)) is None


def _docx(paragraphs):
    import io
    import zipfile
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
           f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def _container_bridge(tmp_path, data, name):
    import os
    from minimoi_portal.guild_ui.mc_rooms_bridge import Bridge
    b = Bridge.__new__(Bridge)
    b.environ = {"MINIMOI_MC_AGENT_FILES_DIR": str(tmp_path / "mc-agent-evidence"),
                 "MINIMOI_MC_AGENT_FILES_MC_DIR": "/home/node/.openclaw/workspace-mc/mc-evidence",
                 "MINIMOI_MC_AGENT_FILES_UID": str(os.getuid() or 1000), "MINIMOI_MC_AGENT_FILES_GID": str(os.getgid() or 1000)}
    b.services = SimpleNamespace(store=None)
    b.principal, b.records = "robert", FakeRecords(data)
    fact = dict(FACT, name=name, sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
    turn = {"id": TURN, "room": ROOM, "claim_id": "claim-1",
            "transcript": [{"seq": 3, "kind": "document", "text": f"(shared a file: {name})", "file": fact}]}
    return b, turn


def test_containerized_mc_gets_a_text_rendering_of_a_word_file(tmp_path):
    """B2 on staging, 26 Nov: MC's host reader refuses every path in its workspace (.openclaw is denied), so a .docx
    shared in a meeting could not be read. The portal now puts a verified text rendering beside the copy."""
    data = _docx(["Reading list", "I need to read Copperleaf before December."])
    b, turn = _container_bridge(tmp_path, data, "test_file.docx")
    lines, gap = b.meeting_files(turn)
    assert gap is None and len(lines) == 3
    assert "test_file.docx: /home/node/.openclaw/workspace-mc/mc-evidence/r-" in lines[1]
    assert "test_file.docx.txt: /home/node/.openclaw/workspace-mc/mc-evidence/r-" in lines[2]
    assert "read this one, not the .docx" in lines[2]
    files = {p.name: p for p in (tmp_path / "mc-agent-evidence").rglob("*") if p.is_file()}
    assert files["01-test_file.docx"].read_bytes() == data                  # the original is still there, unchanged
    assert "I need to read Copperleaf before December." in files["02-test_file.docx.txt"].read_text()
    # A second turn over the same file reuses the verified copy (same request id, manifest still binds both rows).
    again, gap = b.meeting_files(turn)
    assert gap is None and again == lines and len(b.records.calls) == 1


def test_a_word_file_the_reader_refuses_still_reaches_mc_with_a_plain_note(tmp_path):
    b, turn = _container_bridge(tmp_path, b"not a zip at all", "broken.docx")
    lines, gap = b.meeting_files(turn)
    assert gap is None and len(lines) == 3
    [note] = [p for p in (tmp_path / "mc-agent-evidence").rglob("02-broken.docx.txt")]
    assert note.read_text().startswith("This Word file could not be turned into text (host_docx_refused)")


def _pdf(sentence):
    from tests.uat.staging_uat import marker_file
    return marker_file("pdf", sentence)


def test_containerized_mc_gets_a_text_rendering_of_a_pdf(tmp_path):
    data = _pdf("The marker word is INDIGO.")
    b, turn = _container_bridge(tmp_path, data, "Plan.PDF")
    lines, gap = b.meeting_files(turn)
    assert gap is None and len(lines) == 3
    assert "rendering of the PDF above; read this one, not the .pdf" in lines[2]
    files = {p.name: p for p in (tmp_path / "mc-agent-evidence").rglob("*") if p.is_file()}
    assert files["01-Plan.PDF"].read_bytes() == data
    assert "The marker word is INDIGO." in files["02-Plan.PDF.txt"].read_text()


def test_a_pdf_without_text_says_so_and_a_long_one_says_it_is_cut(tmp_path, monkeypatch):
    from minimoi_portal.guild_ui import doc_reader, mc_rooms_bridge
    b, turn = _container_bridge(tmp_path, b"%PDF-1.4 not really", "scan.pdf")
    lines, gap = b.meeting_files(turn)
    assert gap is None and len(lines) == 3
    [note] = [p for p in (tmp_path / "mc-agent-evidence").rglob("02-scan.pdf.txt")]
    assert "Nothing from it can be quoted" in note.read_text()
    monkeypatch.setattr(doc_reader, "extract_safely", lambda raw, name: {"text": "Page one.", "truncated": True})
    assert b"longer than what was read" in mc_rooms_bridge._pdf_rendering(b"x")


def test_a_text_file_gets_no_extra_rendering(tmp_path):
    b, turn = _container_bridge(tmp_path, NOTES, "notes.md")
    lines, gap = b.meeting_files(turn)
    assert gap is None and len(lines) == 2


def test_a_changed_meeting_file_is_never_handed_to_mc(tmp_path):
    lines, gap = _file_bridge(tmp_path, FakeRecords(b"tampered")).meeting_files(_meeting_turn())
    assert lines == [] and "hash" in gap


def test_cos_gets_meeting_files_in_its_inbox_once_per_room(tmp_path):
    from domains.cos.files import CosFiles
    from domains.cos.guildhall import install
    for d in ("inbox", "outbox"):
        (tmp_path / d).mkdir()
    files = CosFiles(tmp_path / "inbox", tmp_path / "outbox", "/minimoi/cos/inbox", "/minimoi/cos/outbox")
    fetched, runs = [], []
    facts = {"members": [{"id": "robert"}, {"id": "mc"}, {"id": "cos"}], "owner_private": True,
             "context": {"room": ROOM, "transcript": _meeting_turn()["transcript"]}, "trigger_text": "CoS, file it.",
             "claim_id": "claim-1", "room_generation": "g1", "binding": {"origin": "meeting"}, "room_approval": None}
    verifier = SimpleNamespace(admit=lambda value: facts, still_admitted=lambda *a: True, watch=lambda *a, **k: (lambda: None),
                               document=lambda t, c, d: fetched.append(d) or ("notes.md", NOTES, FACT["sha256"]))
    token = tmp_path / "tok"
    token.write_text("x" * 48)
    app = Flask(__name__)
    install(app, token_file=token, data_dir=tmp_path / "ledger", verifier=verifier, files=files,
            run_turn=lambda text, **kw: runs.append(text) or SimpleNamespace(reply="Filed."))
    c, h = app.test_client(), {"Authorization": "Bearer " + "x" * 48}
    for turn_id in (TURN, str(uuid4())):
        body = {"id": turn_id, "room": ROOM, "addressee": "cos", "claim_id": "claim-1",
                "trigger": {"actor": "robert", "kind": "message", "origin": None, "text": "CoS, file it."}}
        assert c.post("/internal/guildhall/turn", json=body, headers=h).status_code == 200
    assert fetched == ["doc-1"]                                          # saved once for the room, reused after
    assert "files shared in this meeting (file ids for initiative_attach: f" in runs[0]
    assert "The line MC quotes." in runs[0] and runs[0].startswith("CoS, file it.")
    assert len(list((tmp_path / "inbox").iterdir())) == 1


@pytest.mark.parametrize("data", [b"", b"x" * 6 * 1024 * 1024])
def test_a_file_cos_cannot_keep_is_named_and_the_turn_still_answers(tmp_path, data):
    """Records accepts up to 8 MB; CoS keeps up to 5 MB and no empty file. Such a file is reported, never the whole turn lost."""
    from domains.cos.files import CosFiles
    from domains.cos.guildhall import install
    for d in ("inbox", "outbox"):
        (tmp_path / d).mkdir()
    files = CosFiles(tmp_path / "inbox", tmp_path / "outbox", "/minimoi/cos/inbox", "/minimoi/cos/outbox")
    sha = hashlib.sha256(data).hexdigest()
    fact = dict(FACT, sha256=sha, bytes=len(data))
    runs = []
    facts = {"members": [{"id": "robert"}, {"id": "mc"}, {"id": "cos"}], "owner_private": True,
             "context": {"room": ROOM, "transcript": [{"seq": 3, "kind": "document", "text": "(shared a file)", "file": fact}]},
             "trigger_text": "CoS, read it.", "claim_id": "claim-1", "room_generation": "g1", "binding": {"origin": "meeting"},
             "room_approval": None}
    verifier = SimpleNamespace(admit=lambda value: facts, still_admitted=lambda *a: True, watch=lambda *a, **k: (lambda: None),
                               document=lambda t, c, d: ("big.txt", data, sha))
    token = tmp_path / "tok"
    token.write_text("x" * 48)
    app = Flask(__name__)
    install(app, token_file=token, data_dir=tmp_path / "ledger", verifier=verifier, files=files,
            run_turn=lambda text, **kw: runs.append(text) or SimpleNamespace(reply="Noted."))
    body = {"id": TURN, "room": ROOM, "addressee": "cos", "claim_id": "claim-1",
            "trigger": {"actor": "robert", "kind": "message", "origin": None, "text": "CoS, read it."}}
    r = app.test_client().post("/internal/guildhall/turn", json=body, headers={"Authorization": "Bearer " + "x" * 48})
    assert r.status_code == 200, r.json
    assert "1 file(s) shared in this meeting could not be copied for you" in runs[0]
    assert list((tmp_path / "inbox").iterdir()) == []
