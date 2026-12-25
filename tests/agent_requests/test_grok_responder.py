"""Staging's Grok connection: it takes only work-thread questions from its own ledger, once, with no tools."""
import importlib.util
import os
from pathlib import Path

from core import agent_requests as ar

SPEC = importlib.util.spec_from_file_location("grok_responder", Path(__file__).resolve().parents[2] / "scripts/mc_host/grok_responder.py")
grok = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(grok)


def _ask(root, key, name="thread-T-0a1b2c3d-to-3.txt"):
    rid = ar.request_id_for(key)
    ar.create_request(root, request_id=rid, frm="mc", to="grok", action="Work thread T-0a1b2c3d. What now?",
                      conversation_id="c-0123456789ab", origin="owner_message_via_mc",
                      attachment={"name": name, "text": "[1] The owner: hello"})
    return rid


def _responder(root, monkeypatch, reply=("Fine.", None)):
    seen = []

    def run(text, keep_alive):
        seen.append(text)
        keep_alive()
        return reply

    responder = grok.Responder(root, run=run)
    monkeypatch.setattr(responder, "ready", lambda: responder.clock() >= responder.rest_until)
    return responder, seen


def test_answers_a_thread_question_once_with_the_thread_in_front_of_it(tmp_path, monkeypatch):
    root = str(tmp_path.resolve())
    rid = _ask(root, "one")
    responder, seen = _responder(root, monkeypatch)
    assert responder.step() == rid and responder.step() is None
    doc = ar.load(root, rid)
    assert doc["closed"] and [e["text"] for e in doc["events"] if e["kind"] == "result"] == ["Fine."]
    assert len(seen) == 1 and "[1] The owner: hello" in seen[0]
    assert ar.armed_age(root, "grok") is not None


def test_leaves_every_other_request_alone(tmp_path, monkeypatch):
    root = str(tmp_path.resolve())
    rid = _ask(root, "other", name="notes.txt")
    responder, seen = _responder(root, monkeypatch)
    assert responder.step() is None and not seen and ar.load(root, rid)["stage"] == "queued"


def test_a_failed_run_is_recorded_as_no_answer_and_it_stops_listening(tmp_path, monkeypatch):
    root = str(tmp_path.resolve())
    first = _ask(root, "a")
    second = _ask(root, "b")
    responder, seen = _responder(root, monkeypatch, reply=(None, "its run took too long"))
    took = responder.step()
    text = [e["text"] for e in ar.load(root, took)["events"] if e["kind"] == "result"][0]
    assert text.startswith("[Grok did not answer: its run took too long.") and "not Grok's words" in text
    assert ar.armed_age(root, "grok") is None
    assert responder.step() is None and len(seen) == 1                       # resting; the other question waits
    other = second if took == first else first
    assert ar.load(root, other)["stage"] == "queued"


def test_an_interrupted_question_is_closed_not_run_again(tmp_path, monkeypatch):
    root = str(tmp_path.resolve())
    rid = _ask(root, "cut")
    ar.receipt(root, rid, "grok")
    grok.close_interrupted(root)
    responder, seen = _responder(root, monkeypatch)
    assert responder.step() is None and not seen
    assert "restarted during the run" in [e["text"] for e in ar.load(root, rid)["events"] if e["kind"] == "result"][0]


def test_a_reply_the_disk_refuses_is_kept_and_recorded_later_without_running_again(tmp_path, monkeypatch):
    root = str(tmp_path.resolve())
    rid = _ask(root, "disk")
    responder, seen = _responder(root, monkeypatch, reply=("Line one.\u2028Line two.", None))
    real, failures = ar.result, [1]

    def flaky(*args, **kwargs):
        if failures:
            failures.pop()
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(grok.ar, "result", flaky)
    assert responder.step() == rid and ar.load(root, rid)["closed"] is None and responder.owed
    assert responder.step() is None and not responder.owed and len(seen) == 1
    assert ar.load(root, rid)["closed"]
    assert "\u2028" not in grok.clean("a\u2028b") and grok.clean("a\u2028b") == "a\nb"


def test_the_command_removes_tools_and_denies_files_and_shell():
    words = grok.command("/tmp/q.txt")
    assert words[words.index("--sandbox") + 1] == "strict" and "--disable-web-search" in words
    off = words[words.index("--disallowed-tools") + 1].split(",")
    assert {"run_terminal_cmd", "read_file", "write", "search_tool", "use_tool"} <= set(off)
    assert {"Bash(*)", "Read(**)", "Edit(**)", "MCPTool(*)"} <= set(words)


def test_a_ledger_that_is_not_marked_for_grok_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("MINIMOI_GROK_LEDGER", str(tmp_path.resolve()))
    try:
        grok.ledger_root()
    except SystemExit:
        pass
    else:
        raise AssertionError("an unmarked folder was accepted")
    (tmp_path / ".dev-grok-only").touch()
    assert grok.ledger_root() == str(tmp_path.resolve()) and os.path.isdir(grok.ledger_root())
