"""What the partners' hosts do with a meeting's files, refusals and words (#681)."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from flask import Flask

ROOM, TURN = str(uuid4()), str(uuid4())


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
    assert "naming you (for" in src and "gives you your read tools" in src and "a meeting is talk only" in src
    assert "Robert must name or select one teammate" not in src


def test_the_cos_guildhall_prompt_speaks_to_robert_as_you_and_points_to_the_private_chat():
    import inspect
    from domains.cos import confer_service
    src = inspect.getsource(confer_service)
    assert "Speak to Robert directly as 'you'" in src
    assert "Robert approves it here" not in src
    for scope in ("owner_private", "workshop"):
        assert "actions are confirmed in his private chat with you" in confer_service.MEETING_SCOPE_LINES[scope]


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
    (tmp_path / "agent_requests").mkdir(mode=0o700, parents=True)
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


def test_files_past_the_limit_are_named_for_mc_with_the_reason(tmp_path):
    # Issue 791: the older ones were cut from the list without a word.
    turn = _meeting_turn()
    turn["transcript"] = [{"seq": n, "kind": "document", "file": dict(FACT, id=f"doc-{n}", name=f"part-{n}]\n.md", sha256=f"{n}" * 64)}
                          for n in range(2)] + [{"seq": 9, "kind": "document", "file": dict(FACT, id=f"doc-{n}", name=f"part-{n}.md",
                          sha256=hashlib.sha256(b"%d" % n).hexdigest())} for n in range(2, 7)]
    records = FakeRecords()
    records.call = lambda method, path, body=None, key=None: (200, {"base64": base64.b64encode(path[-1:].encode()).decode(),
                                                                    "sha256": hashlib.sha256(path[-1:].encode()).hexdigest()})
    lines, gap = _file_bridge(tmp_path, records).meeting_files(turn)
    assert gap is None and len(lines) == 7 and "part-6.md" in lines[5]
    assert "2 file(s) shared in this meeting were not passed to you, because one turn carries only the 5 most recent" in lines[6]
    assert "part-0__.md; part-1__.md." in lines[6]                       # a file name cannot close the platform's line
    lines, gap = _file_bridge(tmp_path / "b", FakeRecords(b"tampered")).meeting_files(_meeting_turn())
    assert not lines and gap.endswith(": notes.md")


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
