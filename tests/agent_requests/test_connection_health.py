"""#784 Part A: truthful connection health and alerts. A connection that cannot do work (signed out, failing its turns, refused by its pin, restarting in a
loop) says ``failing`` with its reason, never ``idle``; each change to or from failing is recorded once and sent once. Test doubles only: no real Claude or
Codex process, no network, no model, no Telegram."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading

import pytest

from core import agent_requests as ar
from core.agent_requests import connection as C
from core.agent_requests.claude_stream import ClaudeStreamProvider
from core.agent_requests.codex_app_server import CodexAppServerProvider
from core.agent_requests.connection import ConnectionManager, Delivery, Probe, Provider, run_forever
from core.mc_delegation_runner.launch import LaunchRefused

SID = "11111111-2222-3333-4444-555555555555"
CONV = "c-132bc60f078e"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Fake(Provider):
    name = "fake"

    def __init__(self):
        self.state, self.attention, self.turn, self.signin, self.delivered, self.checks = "idle", "", None, (True, ""), [], 0

    def probe(self):
        return Probe(self.state, SID, self.attention)

    def deliver(self, notice, correlation):
        self.delivered.append(correlation)
        self.state, self.attention = "busy", ""
        return Delivery("accepted", "native-1")

    def finish(self, ok=True, reason=""):
        n = (self.turn or {}).get("n", 0) + 1
        self.turn, self.state = {"n": n, "ok": ok, "reason": reason}, "idle"
        self.attention = "" if ok else reason

    def last_turn(self):
        return self.turn

    def sign_in_check(self):
        self.checks += 1
        return self.signin


class Alerts:
    def __init__(self, answer="sent"):
        self.sent, self.answer = [], answer

    def __call__(self, text):
        self.sent.append(text)
        return self.answer


@pytest.fixture
def root(tmp_path):
    return str(tmp_path / "ledger")


def ask(root, seed="a"):
    return ar.create_request(root, request_id=ar.request_id_for(seed), frm="mc", to="claude-code", action="Do the thing.", conversation_id=CONV)[0]["request_id"]


def mgr(root, provider, clock=None, alert=None):
    return ConnectionManager(root, "claude-code", provider, session_id=SID, clock=clock or Clock(), alert=alert)


def status(root):
    with open(os.path.join(root, "connection", "claude-code", "status.json")) as fh:
        return json.load(fh)


def alerts(root):
    path = os.path.join(root, "connection", "claude-code", "alerts.jsonl")
    if not os.path.exists(path):
        return []
    with open(path) as fh:
        return [json.loads(x) for x in fh if x.strip()]


def armed(root):
    return os.path.exists(os.path.join(root, "pending", "claude-code.armed"))


def test_a_healthy_idle_connection_is_ok_and_says_nothing(root):
    p, a = Fake(), Alerts()
    m = mgr(root, p, alert=a)
    out = m.step()
    st = status(root)
    assert out["health"] == "ok" and st["state"] == "idle" and st["probe_state"] == "idle" and st["health"]["status"] == "ok"
    assert st["health"]["sign_in"]["ok"] is True and p.checks == 1                     # the sign-in is checked at the first pass
    assert a.sent == [] and alerts(root) == [] and armed(root)


def ack(root, rec):
    C.acknowledge_alert(root, "claude-code", rec["alert_id"], by="mc")


def test_a_lost_sign_in_seen_on_a_turn_is_failing_never_idle_and_goes_to_telegram_only_after_mc_had_five_minutes(root):
    """4 Dec 2026: the session's sign-in expired; every turn failed with "Failed to authenticate", and status.json said idle. Now it says failing,
    Master Craftsman is told first, and Telegram is the backstop after 5 minutes."""
    p, a, clock = Fake(), Alerts(), Clock()
    m = mgr(root, p, clock, alert=a)
    rid = ask(root, "one")
    m.step()                                                                            # delivered
    p.finish(ok=False, reason="signed_out:sign_in_expired")
    for _ in range(5):                                                                  # many passes, one record
        clock.advance(1)
        out = m.step()
    st = status(root)
    assert out["health"] == "failing" and out["state"] == "idle"                        # the loop still sees the live process (no restart for this)
    assert st["state"] == "failing" and st["probe_state"] == "idle"
    assert st["health"]["reason"] == "signed_out:sign_in_expired" and st["health"]["failed_turns"] == 1 and st["health"]["since"]
    assert not armed(root)                                                              # a failing connection never advertises a listener
    recs = alerts(root)
    assert [(r["status"], r["sent"]) for r in recs] == [("failing", "awaiting_mc")] and a.sent == []     # Master Craftsman first: nothing on Telegram yet
    assert "Claude Code connection is failing (signed_out:sign_in_expired)" in recs[0]["text"]
    ev = [e for e in ar.load(root, rid)["events"] if e.get("kind") == "delivery"]
    assert any(e.get("state") == "needs_attention" for e in ev)                        # the request it failed is flagged on the ledger, as before
    clock.advance(C.MC_GRACE_S)                                                         # five minutes, and Master Craftsman did not acknowledge it
    m.step()
    assert len(a.sent) == 1 and "has not acknowledged it after 5 min" in a.sent[0]
    assert [(r["status"], r["sent"]) for r in alerts(root)][-1] == ("telegram", "sent") and alerts(root)[-1]["alert_id"] == recs[0]["alert_id"]
    clock.advance(C.MC_GRACE_S)
    m.step()
    assert len(a.sent) == 1                                                             # once
    # The next notice clears the probe's attention, but not the failure: only a turn that works does.
    ask(root, "two")
    clock.advance(1)
    m.step()
    assert status(root)["state"] == "failing"
    p.finish(ok=True)
    clock.advance(1)
    out = m.step()
    st = status(root)
    assert out["health"] == "ok" and st["state"] == "idle" and "failed_turns" not in st["health"] and armed(root)
    assert len(a.sent) == 2 and "recovered" in a.sent[1]                               # the failure went to Telegram, so the recovery does too
    assert [r["status"] for r in alerts(root)] == ["failing", "telegram", "recovered"]


def test_a_failure_master_craftsman_acknowledges_never_goes_to_telegram(root):
    p, a, clock = Fake(), Alerts(), Clock()
    p.signin = (False, "not_signed_in")
    m = mgr(root, p, clock, alert=a)
    m.step()
    ack(root, alerts(root)[0])                                                          # Master Craftsman took it and tells the owner itself
    clock.advance(C.MC_GRACE_S + 1)
    m.step()
    p.signin = (True, "")
    clock.advance(C.SIGNIN_RECHECK_S)
    m.step()
    assert a.sent == [] and [(r["status"], r["sent"]) for r in alerts(root)] == [("failing", "awaiting_mc"), ("recovered", "mc_only")]


def test_a_failure_that_recovers_inside_the_five_minutes_never_goes_to_telegram(root):
    p, a, clock = Fake(), Alerts(), Clock()
    m = mgr(root, p, clock, alert=a)
    ask(root)
    m.step()
    p.finish(ok=False, reason="turn_failed:error")
    clock.advance(1)
    m.step()
    ask(root, "b")
    m.step()
    p.finish(ok=True)
    clock.advance(1)
    m.step()
    clock.advance(C.MC_GRACE_S + 1)
    m.step()
    assert a.sent == [] and [r["status"] for r in alerts(root)] == ["failing", "recovered"]


def test_acknowledge_alert_refuses_what_is_not_an_alert_id(root):
    with pytest.raises(ValueError):
        C.acknowledge_alert(root, "claude-code", "../../x", by="mc")
    with pytest.raises(ValueError):
        C.acknowledge_alert(root, "grok", "0123456789ab", by="mc")


def test_failed_turns_are_counted_in_a_row(root):
    p, clock = Fake(), Clock()
    m = mgr(root, p, clock)
    for i in range(3):
        ask(root, f"r{i}")
        m.step()
        p.finish(ok=False, reason="turn_failed:error_during_execution")
        clock.advance(1)
        m.step()
    st = status(root)
    assert st["health"]["failed_turns"] == 3 and st["health"]["reason"] == "turn_failed:error_during_execution (3 turns in a row)"
    assert [(r["status"], r["sent"]) for r in alerts(root)] == [("failing", "mc_only")]   # recorded for Master Craftsman with no backstop channel; never re-announced


def test_a_missing_sign_in_holds_new_work_until_the_check_passes_again(root):
    p, a, clock = Fake(), Alerts(), Clock()
    p.signin = (False, "not_signed_in")
    m = mgr(root, p, clock, alert=a)
    rid = ask(root)
    out = m.step()
    st = status(root)
    assert p.delivered == [] and out["held"] == {rid: "signed_out"}                     # nothing is handed to a session that cannot sign in; the request waits
    assert st["state"] == "failing" and st["health"]["reason"] == "signed_out:not_signed_in" and not armed(root)
    assert [r["status"] for r in alerts(root)] == ["failing"]
    clock.advance(C.SIGNIN_RECHECK_S - 1)
    m.step()
    assert p.checks == 1                                                                # not re-checked every pass
    p.signin = (True, "")
    clock.advance(2)
    out = m.step()
    assert p.checks == 2 and p.delivered == [rid] and out["delivered"]["status"] == "accepted"
    clock.advance(1)
    m.step()
    assert status(root)["state"] == "busy" and alerts(root)[-1]["status"] == "recovered"


def test_a_sign_in_check_that_cannot_run_invents_nothing(root):
    p, clock = Fake(), Clock()
    p.signin = None
    m = mgr(root, p, clock)
    ask(root)
    m.step()
    assert p.delivered and "sign_in" not in status(root)["health"]                      # unknown is not "signed out": work goes on


def test_the_sign_in_is_rechecked_on_the_schedule(root):
    p, clock = Fake(), Clock()
    m = mgr(root, p, clock)
    m.step()
    clock.advance(C.SIGNIN_CHECK_S - 5)
    m.step()
    assert p.checks == 1
    p.signin = (False, "not_signed_in")
    clock.advance(10)
    m.step()
    assert p.checks == 2 and status(root)["state"] == "failing"


def test_a_flapping_failure_is_recorded_each_time_but_not_backstopped_again_within_the_quiet_window(root):
    p, a, clock = Fake(), Alerts(), Clock()
    m = mgr(root, p, clock, alert=a)
    for i in range(2):
        ask(root, f"f{i}")
        m.step()
        p.finish(ok=False, reason="turn_failed:error")
        clock.advance(1)
        m.step()
        clock.advance(C.MC_GRACE_S)                                                     # unacknowledged for five minutes
        m.step()
        ask(root, f"g{i}")
        m.step()
        p.finish(ok=True)
        clock.advance(1)
        m.step()
    assert [(r["status"], r["sent"]) for r in alerts(root)] == [("failing", "awaiting_mc"), ("telegram", "sent"), ("recovered", "sent"),
                                                                ("failing", "repeat_not_sent"), ("recovered", "mc_only")]
    assert len(a.sent) == 2
    clock.advance(C.REALERT_S + 1)                                                      # after the quiet window the same failure is backstopped again
    ask(root, "late")
    m.step()
    p.finish(ok=False, reason="turn_failed:error")
    clock.advance(1)
    m.step()
    clock.advance(C.MC_GRACE_S)
    m.step()
    assert alerts(root)[-1]["status"] == "telegram" and len(a.sent) == 3


def test_a_restarted_manager_keeps_the_five_minute_clock_and_does_not_announce_the_same_failure_again(root):
    p, a, clock = Fake(), Alerts(), Clock()
    p.signin = (False, "not_signed_in")
    m = mgr(root, p, clock, alert=a)
    m.step()
    m.close()
    clock.advance(C.MC_GRACE_S - 10)
    m2 = mgr(root, p, clock, alert=a)
    m2.step()
    assert a.sent == [] and [r["status"] for r in alerts(root)] == ["failing"]          # same failure: not recorded twice, and its clock did not restart
    clock.advance(11)
    m2.step()
    assert len(a.sent) == 1
    p.signin = (True, "")
    m2.close()
    clock.advance(C.SIGNIN_CHECK_S)
    m3 = mgr(root, p, clock, alert=a)
    m3.step()
    assert len(a.sent) == 2 and "recovered" in a.sent[1]                                # it went to Telegram before the restart, so the recovery does too


def test_an_alert_channel_that_fails_never_stops_the_manager(root):
    p, clock = Fake(), Clock()
    p.signin = (False, "not_signed_in")

    def broken(text):
        raise OSError("no network")
    m = mgr(root, p, clock, alert=broken)
    m.step()
    clock.advance(C.MC_GRACE_S)
    out = m.step()
    assert out["error"] == "" and alerts(root)[-1]["sent"] == "not_sent"


class Dying(Fake):
    """A session that is killed: offline until restarted. ``refuse`` makes each restart fail as the launch contract would."""

    def __init__(self, refuse=None):
        super().__init__()
        self.state, self.refuse, self.starts = "offline", refuse, 0

    def start(self):
        self.starts += 1
        if self.refuse:
            raise self.refuse
        self.state = "idle"


def _loop(m, p, clock, passes):
    stop = threading.Event()
    n = [0]

    def on_pass(out):
        n[0] += 1
        clock.advance(20)                                                               # twenty seconds a pass: thirty passes run past the five minutes
        if n[0] >= passes:
            stop.set()
    run_forever(m, stop, interval=0, sleep=lambda s: None, on_pass=on_pass, restart=p.start)


def test_a_wrong_pin_refusing_every_restart_is_failing_with_its_reason_and_announced_once(root):
    p, a, clock = Dying(refuse=LaunchRefused("binary_unpinned", reason="digest_mismatch")), Alerts(), Clock()
    m = mgr(root, p, clock, alert=a)
    _loop(m, p, clock, 30)
    st = status(root)
    assert p.starts >= 3 and st["state"] == "failing" and st["probe_state"] == "offline"
    assert st["health"]["reason"].startswith("restart_failing:") and "binary_unpinned" in st["health"]["reason"]
    assert len(a.sent) == 1 and "binary_unpinned" in a.sent[0]                          # after Master Craftsman's five minutes, once


def test_a_killed_process_that_comes_back_is_not_failing(root):
    p, a, clock = Dying(), Alerts(), Clock()
    m = mgr(root, p, clock, alert=a)
    _loop(m, p, clock, 3)
    assert p.starts == 1 and status(root)["state"] == "idle" and a.sent == []           # one restart that held: a recovery, not a failure


def test_a_killed_process_that_keeps_dying_is_failing(root):
    p, a, clock = Dying(), Alerts(), Clock()

    def start_and_die():
        p.starts += 1                                                                   # spawned, and gone before the next pass
    m = mgr(root, p, clock, alert=a)
    stop, n = threading.Event(), [0]

    def on_pass(out):
        n[0] += 1
        clock.advance(20)
        if n[0] >= 30:
            stop.set()
    run_forever(m, stop, interval=0, sleep=lambda s: None, on_pass=on_pass, restart=start_and_die)
    st = status(root)
    assert p.starts >= 3 and st["state"] == "failing" and "exited right after it was started" in st["health"]["reason"]
    assert len(a.sent) == 1


def test_a_blocked_manager_is_failing_and_announced(root):
    p, a, clock = Fake(), Alerts(), Clock()
    m = mgr(root, p, clock, alert=a)
    with open(os.path.join(root, "connection", "claude-code", "attempts.jsonl"), "w") as fh:
        fh.write("not json\n{}\n")
    out = m.step()
    st = status(root)
    assert out["health"] == "failing" and st["state"] == "failing" and st["health"]["reason"].startswith("blocked:")
    assert [r["status"] for r in alerts(root)] == ["failing"] and a.sent == []
    clock.advance(C.MC_GRACE_S)
    m.step()
    assert len(a.sent) == 1                                                             # the backstop runs even while the manager is blocked


# ── the providers: a lost sign-in named from the session's own events; the sign-in check ──

def _claude(tmp_path, run=None):
    p = ClaudeStreamProvider(claude_bin=sys.executable, session_id=SID, cwd=str(tmp_path), allowed_tools=["Read"], ledger_root=str(tmp_path / "ledger"),
                             run=run or (lambda *a, **k: None))
    p._proc = object()
    return p


def test_claude_names_a_failed_sign_in_without_copying_its_words(tmp_path):
    p = _claude(tmp_path)
    p._handle(p._proc, {"type": "result", "subtype": "success", "is_error": True, "total_cost_usd": 0.0,
                        "result": "Failed to authenticate: OAuth session expired and could not be refreshed"})
    assert p._attention == "signed_out:sign_in_expired" and p.last_turn() == {"n": 1, "ok": False, "reason": "signed_out:sign_in_expired"}
    p._handle(p._proc, {"type": "result", "subtype": "error_during_execution", "is_error": True, "total_cost_usd": 0.0, "result": "something else"})
    assert p.last_turn() == {"n": 2, "ok": False, "reason": "turn_failed:error_during_execution"}
    p._handle(p._proc, {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.0, "result": "done"})
    assert p.last_turn() == {"n": 3, "ok": True, "reason": ""}
    p._handle(p._proc, {"type": "result", "subtype": "success", "is_error": True, "total_cost_usd": 0.0, "result": "Credit balance is too low"})
    assert p.last_turn()["reason"] == "turn_failed:out_of_credit"                    # issue 807: named, its words never copied


def test_claude_sign_in_check_reads_auth_status_and_never_runs_a_binary_off_its_pin(tmp_path):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"loggedIn": answer[0]}), stderr="")
    answer = [True]
    p = _claude(tmp_path, run)
    p.launch_record = lambda env: {}
    assert p.sign_in_check() == (True, "") and calls[-1][1:] == ["auth", "status", "--json"]
    answer[0] = False
    assert p.sign_in_check() == (False, "not_signed_in")
    p.launch_record = lambda env: (_ for _ in ()).throw(LaunchRefused("binary_unpinned", reason="digest_mismatch"))
    n = len(calls)
    assert p.sign_in_check() is None and len(calls) == n                                 # refused by the pin: never run, and no guess
    p.launch_record = lambda env: (_ for _ in ()).throw(LaunchRefused("signin_missing", tool="claude-code", login="claude /login"))
    assert p.sign_in_check() == (False, "not_signed_in") and len(calls) == n


def test_codex_sign_in_check_and_a_refused_turn(tmp_path):
    out = {"rc": 0, "text": "Logged in using ChatGPT"}

    def run(argv, **kw):
        return subprocess.CompletedProcess(argv, out["rc"], stdout=out["text"], stderr="")
    p = CodexAppServerProvider(codex_bin=sys.executable, cwd=str(tmp_path), ledger_root=str(tmp_path / "ledger"), run=run)
    p.launch_record = lambda env: {}
    assert p.sign_in_check() == (True, "")
    out.update(rc=1, text="Not logged in")
    assert p.sign_in_check() == (False, "not_signed_in")
    out.update(rc=1, text="some other trouble")
    assert p.sign_in_check() is None
    p._proc = object()
    p._handle(p._proc, {"method": "turn/completed", "params": {"turn": {"status": "failed", "error": {"message": "401 Unauthorized"}}}})
    assert p.last_turn() == {"n": 1, "ok": False, "reason": "signed_out:sign_in_refused"}
    p._handle(p._proc, {"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
    assert p.last_turn() == {"n": 2, "ok": True, "reason": ""}
    p._handle(p._proc, {"method": "turn/completed", "params": {"turn": {"status": "failed", "error": {"codexErrorInfo": "usageLimitExceeded"}}}})
    assert p.last_turn()["reason"] == "turn_failed:usage_limit"


def test_pin_failure_stops_launching_and_ack_does_not_suppress_a_new_alarm(root):
    p, a, clock = Dying(refuse=LaunchRefused("binary_unpinned", reason="digest_mismatch")), Alerts(), Clock()
    m = mgr(root, p, clock, alert=a)
    _loop(m, p, clock, 6)
    ack(root, alerts(root)[0])
    clock.advance(C.REALERT_S)
    m.step()
    assert p.starts == 3
    assert alerts(root)[-1]["reminder"] and len(alerts(root)) == 2
    clock.advance(1800)
    m.step()
    assert len(a.sent) == 1
    clock.advance(21600)
    m.step()
    assert len([r for r in alerts(root) if r.get("reminder")]) == 2


def test_separate_relay_only_admits_approved_new_work(root, tmp_path):
    p = Fake()
    manifest = tmp_path/"confirmed.json"
    def new(seed):
        return ar.create_request(root, request_id=ar.request_id_for(seed), frm="mc", to="claude-code",
                                 action="Check deployment", conversation_id=CONV, origin="owner_message_via_mc")[0]["request_id"]
    old, outside, selected = new("old"), new("dev"), new("selected")
    manifest.write_text(json.dumps([old, selected]))
    m = ConnectionManager(root, "claude-code", p, session_id=SID, relay_manifest=manifest, held_ids=[old])
    out = m.step()
    assert p.delivered == [selected]
    assert out["held"][old] == "operator_hold" and out["held"][outside] == "outside_relay"
    p.finish()
    manifest.write_text("invalid")
    assert m.step()["error"] and p.delivered == [selected]


def test_unavailable_saved_session_waits_for_operator_and_keeps_reporting(root):
    p, a, clock = Dying(refuse=LaunchRefused("session_unavailable", reason="operator_adoption_required")), Alerts(), Clock()
    m = mgr(root, p, clock, alert=a)
    _loop(m, p, clock, 80)
    assert p.starts == 3 and status(root)["restart_held"] == "operator_session_review"
    assert status(root)["state"] == "failing"
    assert any(r.get("reminder") for r in alerts(root))
