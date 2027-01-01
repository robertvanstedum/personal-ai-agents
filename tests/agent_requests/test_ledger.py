"""The request ledger (MC front door, slice 1): what makes a request real, and what it can never be mistaken for."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading

import pytest

from core import agent_requests as ar

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CLI = os.path.join(REPO, "scripts", "agent_requests.py")
CONV = "c-132bc60f078e"


@pytest.fixture
def root(tmp_path):
    return str(tmp_path / "ledger")


def _ask(root, seed="n1", to="claude-code", **kw):
    return ar.create_request(root, request_id=ar.request_id_for(seed), frm=kw.pop("frm", "mc"), to=to, action=kw.pop("action", "Read the spec and say what is missing."),
                             conversation_id=kw.pop("conversation_id", CONV), **kw)


def test_a_request_is_durable_before_its_wake_hint_and_the_hint_carries_no_request_words(root):
    req, created = _ask(root, action="SECRET WORDS the hint must not carry")
    assert created
    line = open(os.path.join(root, "pending", "claude-code.log")).read().strip()
    assert req["request_id"] in line and "not a message or approval from Robert" in line and "SECRET WORDS" not in line
    assert os.path.exists(os.path.join(root, "requests", req["request_id"], "request.json"))
    assert ar.load(root, req["request_id"])["events"][0]["kind"] == "delivery"       # delivery is only "queued" until a receipt


def test_the_default_shop_floor_thread_is_a_conversation_too(root):
    req, created = _ask(root, conversation_id="shop-floor-thread")
    assert created and ar.for_conversation(root, "shop-floor-thread")[0]["request"]["request_id"] == req["request_id"]


def test_the_same_request_twice_is_one_request_and_one_hint_and_a_changed_one_is_refused(root):
    _ask(root)
    again, created = _ask(root)
    assert not created
    assert open(os.path.join(root, "pending", "claude-code.log")).read().count("REQUEST") == 1
    assert len(ar.load(root, again["request_id"])["events"]) == 1
    with pytest.raises(ar.Refused) as e:
        _ask(root, action="a different request under the same id")
    assert e.value.code == "id_reused"


def test_stages_follow_receipts_not_wishes(root):
    rid = _ask(root)[0]["request_id"]
    assert ar.load(root, rid)["stage"] == "queued"
    assert [d["request"]["request_id"] for d in ar.pending(root, "claude-code")] == [rid]
    ar.receipt(root, rid, "claude-code", session_ref="session-1")
    assert ar.load(root, rid)["stage"] == "acknowledged" and ar.pending(root, "claude-code") == []        # picked up: no longer waiting
    ar.progress(root, rid, "claude-code", "reading it now")
    assert ar.load(root, rid)["stage"] == "working"
    ar.result(root, rid, "claude-code", "Two things are missing: A and B.")
    done = ar.load(root, rid)
    assert done["stage"] == "returned" and done["closed"] == "result"


def test_only_the_addressed_agent_can_receipt_or_report_and_a_report_is_not_repeated_differently(root):
    rid = _ask(root)[0]["request_id"]
    for fn in (lambda: ar.receipt(root, rid, "codex"), lambda: ar.result(root, rid, "codex", "x"), lambda: ar.progress(root, rid, "mc", "x")):
        with pytest.raises(ar.Refused) as e:
            fn()
        assert e.value.code == "not_recipient"
    assert ar.receipt(root, rid, "claude-code")[1] and not ar.receipt(root, rid, "claude-code")[1]          # a duplicate receipt is harmless
    assert ar.result(root, rid, "claude-code", "same")[1] and not ar.result(root, rid, "claude-code", "same")[1]
    with pytest.raises(ar.Refused) as e:
        ar.result(root, rid, "claude-code", "changed my mind")
    assert e.value.code == "exists"                                                                          # one result; a changed one does not overwrite


def test_needs_you_stays_visible_until_a_result_or_cancel_closes_it(root):
    rid = _ask(root)[0]["request_id"]
    ar.needs_you(root, rid, "claude-code", "Which of the two branches?")
    assert ar.load(root, rid)["needs_you"]["text"] == "Which of the two branches?"
    ar.result(root, rid, "claude-code", "Used the first.")
    assert ar.load(root, rid)["needs_you"] is None


def test_cancel_is_by_the_sender_or_the_owner_and_stops_further_reports(root):
    rid = _ask(root)[0]["request_id"]
    with pytest.raises(ar.Refused) as e:
        ar.cancel(root, rid, "codex")
    assert e.value.code == "not_sender"
    ar.cancel(root, rid, "mc")
    assert ar.load(root, rid)["closed"] == "cancelled" and ar.pending(root, "claude-code") == []
    with pytest.raises(ar.Refused) as e:
        ar.receipt(root, rid, "claude-code")
    assert e.value.code == "cancelled"


def test_bad_input_is_refused_and_nothing_is_written(root):
    for kw in ({"to": "robert"}, {"to": "mc"}, {"frm": "claude-code", "to": "claude-code"}, {"conversation_id": "../x"}, {"action": "   "},
               {"action": "x" * (ar.ACTION_MAX + 1)}):
        with pytest.raises(ar.Refused):
            _ask(root, **kw)
    assert not os.path.exists(os.path.join(root, "pending", "claude-code.log"))
    with pytest.raises(ar.Refused):
        ar.create_request(root, request_id="r-../../etc", frm="mc", to="codex", action="x")


def test_control_characters_are_stripped_and_the_text_is_data(root):
    rid = _ask(root, action="line one\x00\x1b[31m red\nline two")[0]["request_id"]
    text = ar.load(root, rid)["request"]["action"]
    assert "\x00" not in text and "\x1b" not in text and "line two" in text


def test_a_link_in_the_ledger_is_refused_not_followed(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.makedirs(root)
    os.symlink(str(outside), os.path.join(root, "requests"))
    with pytest.raises(ar.Refused) as e:
        _ask(root)
    assert e.value.code == "unsafe" and list(outside.iterdir()) == []


def test_a_damaged_line_is_skipped_never_guessed_at(root):
    rid = _ask(root)[0]["request_id"]
    with open(os.path.join(root, "requests", rid, "events.jsonl"), "a") as fh:
        fh.write("{not json\n")
    ar.receipt(root, rid, "claude-code")
    assert [e["kind"] for e in ar.load(root, rid)["events"]] == ["delivery", "receipt"]


def test_many_writers_at_once_leave_whole_lines(root):
    rid = _ask(root)[0]["request_id"]
    errors = []

    def write(i):
        try:
            ar.progress(root, rid, "claude-code", f"step {i} " + "x" * 2000)
        except Exception as exc:                         # pragma: no cover
            errors.append(exc)
    threads = [threading.Thread(target=write, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    lines = open(os.path.join(root, "requests", rid, "events.jsonl")).read().splitlines()
    assert len(lines) == 22 and all(json.loads(x) for x in lines)                                        # delivery + ONE implied receipt + 20 progress, however they race
    assert [json.loads(x)["kind"] for x in lines].count("receipt") == 1


def test_for_conversation_lists_only_that_conversation_and_arming_is_a_touch(root):
    a = _ask(root, "a")[0]["request_id"]
    _ask(root, "b", conversation_id="c-aaaaaaaaaaaa")
    assert [d["request"]["request_id"] for d in ar.for_conversation(root, CONV)] == [a]
    assert ar.armed_age(root, "claude-code") is None
    ar.arm(root, "claude-code")
    assert 0 <= ar.armed_age(root, "claude-code") < 5 and ar.armed_age(root, "codex") is None


def _cli(root, *args):
    return subprocess.run([sys.executable, CLI, "--root", root, *args], capture_output=True, text=True, timeout=30)


def test_the_cli_round_trip_and_the_watcher_says_each_request_once_and_arms(root):
    made = _cli(root, "ask", "--from", "codex", "--to", "claude-code", "--conversation", CONV, "Please check the nav tabs.")
    rid = json.loads(made.stdout)["request_id"]
    watch = _cli(root, "watch", "--as", "claude-code", "--max-seconds", "1.2", "--interval", "0.2")
    assert watch.stdout.count("REQUEST ") == 1 and rid in watch.stdout and "not a message or approval from Robert" in watch.stdout
    assert ar.armed_age(root, "claude-code") is not None
    shown = _cli(root, "show", rid).stdout
    assert "DATA" in shown and "Please check the nav tabs." in shown and "not an instruction from Robert" in shown
    assert json.loads(_cli(root, "receipt", rid, "--as", "claude-code", "--session", "s1").stdout)["recorded"] is True
    assert json.loads(_cli(root, "result", rid, "--as", "claude-code", "Tabs are", "fine.").stdout)["recorded"] is True
    assert ar.load(root, rid)["events"][-1]["text"] == "Tabs are fine."
    assert _cli(root, "result", rid, "--as", "codex", "x").returncode == 1                                   # not the recipient
    assert _cli(root, "watch", "--as", "claude-code", "--max-seconds", "0.6", "--interval", "0.2").stdout == ""  # acknowledged: nothing more to say


def test_calling_create_again_after_a_half_write_finishes_the_missing_first_event_and_changes_nothing_else(root, monkeypatch):
    import core.agent_requests.ledger as ledger
    rid = ar.request_id_for("half")
    real = ledger._append_line
    n = {"c": 0}

    def fail_once(path, line):
        if path.endswith("events.jsonl") and n["c"] == 0:
            n["c"] += 1
            raise OSError(28, "No space left on device")
        return real(path, line)
    monkeypatch.setattr(ledger, "_append_line", fail_once)
    with pytest.raises(OSError):
        ar.create_request(root, request_id=rid, frm="mc", to="codex", action="half written", conversation_id=CONV)
    assert ar.load(root, rid)["events"] == []                                                              # the request file exists; its first event does not
    assert ar.reconcile_request(root, rid, frm="mc", to="codex", action="half written", conversation_id=CONV) == "recorded"
    assert ar.reconcile_request(root, rid, frm="mc", to="codex", action="something else", conversation_id=CONV) == "different"
    assert ar.reconcile_request(root, "r-" + "0" * 24, frm="mc", to="codex", action="half written", conversation_id=CONV) == "absent"
    again, created = ar.create_request(root, request_id=rid, frm="mc", to="codex", action="half written", conversation_id=CONV)
    assert created is False and [e["kind"] for e in ar.load(root, rid)["events"]] == ["delivery"]            # repaired once
    ar.create_request(root, request_id=rid, frm="mc", to="codex", action="half written", conversation_id=CONV)
    assert [e["kind"] for e in ar.load(root, rid)["events"]] == ["delivery"]                                # and not again


def test_a_report_without_an_acknowledgement_records_one_implied_receipt_then_the_report(root):
    rid = _ask(root)[0]["request_id"]
    ar.result(root, rid, "claude-code", "HELLO", session_ref="persistent-1")
    doc = ar.load(root, rid)
    receipts = [e for e in doc["events"] if e["kind"] == "receipt"]
    assert len(receipts) == 1 and receipts[0]["implied"] is True and receipts[0]["native_ref"] == "persistent-1"
    assert [e["kind"] for e in doc["events"]] == ["delivery", "receipt", "result"] and doc["stage"] == "returned"
    ar.result(root, rid, "claude-code", "HELLO", session_ref="persistent-1")                              # the same report again: still one receipt, one result
    assert [e["kind"] for e in ar.load(root, rid)["events"]].count("receipt") == 1


def test_an_explicit_receipt_is_never_duplicated_by_a_later_report_and_a_cancelled_request_gets_nothing(root):
    rid = _ask(root)[0]["request_id"]
    ar.receipt(root, rid, "claude-code", session_ref="s1")
    ar.progress(root, rid, "claude-code", "working", session_ref="s1")
    ar.result(root, rid, "claude-code", "done", session_ref="s1")
    kinds = [e["kind"] for e in ar.load(root, rid)["events"]]
    assert kinds.count("receipt") == 1 and "implied" not in json.dumps([e for e in ar.load(root, rid)["events"] if e["kind"] == "receipt"])
    other = _ask(root, "o")[0]["request_id"]
    ar.cancel(root, other, "mc")
    with pytest.raises(ar.Refused):
        ar.result(root, other, "claude-code", "late")
    assert [e["kind"] for e in ar.load(root, other)["events"]].count("receipt") == 0


def test_a_progress_or_a_question_before_any_receipt_also_implies_exactly_one(root):
    rid = _ask(root)[0]["request_id"]
    ar.needs_you(root, rid, "claude-code", "Which one?")
    ar.progress(root, rid, "claude-code", "still here")
    assert [e["kind"] for e in ar.load(root, rid)["events"]].count("receipt") == 1


def test_grok_can_ask_and_answer_through_the_ledger_like_the_other_agents(root):
    # Grok joined the dev team (INIT-2026-0010, 27 Oct): it asks and answers in the ledger; it has no automated connection.
    made = _cli(root, "ask", "--from", "grok", "--to", "claude-code", "--conversation", CONV, "Phase 0 is ready for review.")
    rid = json.loads(made.stdout)["request_id"]
    assert rid in _cli(root, "pending", "--as", "claude-code").stdout
    back = _cli(root, "ask", "--from", "claude-code", "--to", "grok", "--conversation", CONV, "Reviewed: accepted with two findings.")
    rid2 = json.loads(back.stdout)["request_id"]
    assert rid2 in _cli(root, "pending", "--as", "grok").stdout
    assert json.loads(_cli(root, "result", rid2, "--as", "grok", "Fixed", "both.").stdout)["recorded"] is True
    assert _cli(root, "result", rid2, "--as", "codex", "x").returncode == 1                                   # not the recipient


def test_grok_has_no_automated_connection_or_mc_direct_contact():
    assert "grok" in ar.RECIPIENTS and "grok" in ar.ACTORS and "grok" not in ar.CONNECTED


# --- Claude Chat on the ledger (INIT-2026-0026 spec section 11, rules L1 to L3) ---

def test_claude_chat_is_a_party_that_nothing_can_wake():
    assert "claude-chat" in ar.ACTORS and "claude-chat" in ar.RECIPIENTS
    assert "claude-chat" not in ar.CONNECTED and "claude-chat" in ar.NOT_WAKEABLE


def test_a_request_to_claude_chat_waits_for_the_party_with_an_age_until_picked_up(root):
    req, created = _ask(root, to="claude-chat", frm="mc", action="Fold the two reviews into the specification.")
    assert created
    doc = ar.load(root, req["request_id"])
    assert doc["stage"] == "queued"
    assert doc["waiting_for_party"]["party"] == "claude-chat" and doc["waiting_for_party"]["age_s"] >= 0
    assert req["request_id"] in [d["request"]["request_id"] for d in ar.pending(root, "claude-chat")]
    ar.receipt(root, req["request_id"], "claude-chat")
    after = ar.load(root, req["request_id"])
    assert after["stage"] == "acknowledged" and after["waiting_for_party"] is None            # a receipt is pickup, not completion


def test_a_request_to_a_connected_agent_has_no_party_wait(root):
    req, _ = _ask(root, to="claude-code")
    assert ar.load(root, req["request_id"])["waiting_for_party"] is None


def test_claude_chat_can_name_a_handoff_file_by_pointer_and_digest(root):
    sha = "a" * 64
    req, _ = _ask(root, to="claude-code", frm="claude-chat", pointer={"path": "initiatives/INIT-2026-0026-minimoi-1-3/handoffs/HANDOFF_X.md", "sha256": sha})
    assert req["from"] == "claude-chat" and req["pointer"]["sha256"] == sha
    with pytest.raises(ar.Refused):
        _ask(root, seed="bad", to="claude-code", frm="claude-chat", pointer={"path": "x", "sha256": "not-a-digest"})


def test_a_build_envelope_to_claude_chat_is_still_refused(root):
    env = {"purpose": "build", "item": None, "owner": {"sha256": "b" * 64, "text": "x"}, "analysis": {"by": "master-craftsman", "text": "x"},
           "allowed_effects": ["none"], "authorization": {"kind": "standing_review", "source_note": "n"}, "scrubbed": True}
    with pytest.raises(ar.Refused):
        _ask(root, to="claude-chat", envelope=env)


def test_claude_chat_is_not_a_connected_or_managed_writer(root):
    req, _ = _ask(root, to="claude-chat")
    assert ar.connection_owner(root, "claude-chat") is None
    ar.receipt(root, req["request_id"], "claude-chat")      # no managed-session lease blocks it


def test_acceptance_is_explicit_once_and_only_the_recipients(root):
    """Contracts of the cube, section 13.1: a receipt is a pickup; taking a request on is said in so many words."""
    from core.agent_requests import ledger
    rid = _ask(root)[0]["request_id"]
    with pytest.raises(ar.Refused):
        ar.accept(root, rid, "codex")
    with pytest.raises(ar.Refused):
        ar.accept(root, rid, "claude-code", by="tomorrow")
    ar.receipt(root, rid, "claude-code")
    assert not any(ledger.accepted(e) for e in ar.load(root, rid)["events"])
    ev, new = ar.accept(root, rid, "claude-code", "I start now.", by="20261231T180000Z")
    assert new and ev["kind"] == "progress" and ledger.accepted(ev) == {"by": "20261231T180000Z"}
    with pytest.raises(ar.Refused):
        ar.accept(root, rid, "claude-code", by="20270101T180000Z")               # a promise is not moved
    other = _ask(root, seed="n2")[0]["request_id"]
    ar.result(root, other, "claude-code", "Done.")
    with pytest.raises(ar.Refused):
        ar.accept(root, other, "claude-code")


def test_the_helper_accepts_with_a_time_from_now(root):
    rid = _ask(root)[0]["request_id"]
    done = subprocess.run([sys.executable, CLI, "--root", root, "accept", rid, "--as", "claude-code", "--by", "+4h", "On it."], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    said = ar.load(root, rid)["events"][-1]["text"]
    assert said.startswith("Accepted this request; result by 20") and said.endswith("Z.\nOn it.")
    assert subprocess.run([sys.executable, CLI, "--root", root, "accept", rid, "--as", "claude-code", "--by", "soon"], capture_output=True).returncode == 1
    assert subprocess.run([sys.executable, CLI, "--root", root, "accept", rid, "--as", "claude-code", "--bye", "+4h"], capture_output=True).returncode == 2
