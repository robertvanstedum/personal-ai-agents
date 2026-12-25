"""MC's handoff route on the coordinator: real request ledger, relay and card store. Empty database, test roles installed."""
import json
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from core.agent_requests import ledger
from core.supervision.relay import Relay
from minimoi_portal.guild_ui import agent_ask, handoff_work as work, saved_handoff, send_cards
from native_coordination import grant_route, install, transaction

if not __debug__:
    raise RuntimeError("Run with assertions enabled")
admin = "user=owner"
install(admin)
tmp = Path(tempfile.mkdtemp())
root, fence = str(tmp / "ledger"), tmp / "fence"
fence.touch()
expires = datetime.now(timezone.utc) + timedelta(days=5)
recipients = {}
for name, login, label in (("codex", "worker", "First reviewer"), ("claude-code", "second", "Second reviewer")):
    rid = str(uuid4())
    grant_route(admin, rid, "host", "personal", "approver", "chief", "planner", login, "checker", expires)
    recipients[name] = dict(route=rid, reviewer="user=" + login, label=label)
settings = tmp / "work.json"
settings.write_text(json.dumps(dict(
    seats=dict(approver="user=approver", lead="user=chief", coordinator="user=planner", verifier="user=checker"),
    recipients=recipients)))
os.environ.update(
    MINIMOI_HANDOFF_13="1", MINIMOI_HANDOFF_FENCE=str(fence), MINIMOI_MC_TOOLS_PRINCIPAL="synthetic",
    MINIMOI_CARD_READS="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby", MINIMOI_MC_TOOLS_ENV="dev",
    BASE_URL="https://dev.minimoi.ai", MINIMOI_HANDOFF_WORK_CONFIG=str(settings))
svc = agent_ask.AskService(root)
CID, OWNER = "c-1234567890ab", "synthetic"


def refused(call, contains=""):
    try:
        call()
    except ValueError as exc:
        assert contains in str(exc), str(exc)
        return
    raise AssertionError("expected a refusal")


def propose(turn, words, to, title):
    return work.propose(svc, OWNER, CID, turn, words, [to], title)


def card(code, op, ticket="", session="session"):
    return work.card_action(svc, OWNER, CID, code, op, session, ticket)


def approve(code):
    shown = card(code, "preview")
    refused(lambda: card(code, "approve", shown["ticket"]))           # not before the preview was rendered
    assert card(code, "rendered", shown["ticket"])["state"] == "ready"
    refused(lambda: card(code, "approve", shown["ticket"], "another session"))
    sent = card(code, "approve", shown["ticket"])
    assert sent["state"] == "recorded", sent
    request = ledger.load(root, sent["request_id"])["request"]
    assert request["action"] == shown["binding"]["text"] and request["to"] == shown["binding"]["to"]
    return sent["request_id"], request["action"]


def answer(rid, who, text):
    ledger.receipt(root, rid, who)
    ledger.result(root, rid, who, text)
    return work.project(svc, CID)["items"][-1]


def shown_revision(code):
    """What a freshly loaded page would hold for this assignment."""
    found = [a["revision"] for item in work.project(svc, CID)["items"] for a in item["assignments"] if a["id"] == code]
    return str(found[0]) if found else ""


def panel(op, code, to="", text="", seen=None):
    if seen is None:
        seen = shown_revision(code) if op in ("work_accept", "work_return", "work_withdraw") else ""
    return work.panel_action(svc, OWNER, CID, op, code, to, text, seen)


refused(lambda: propose("t0", "Anything", "codex", "review"))         # the setting is off
os.environ["MINIMOI_HANDOFF_WORK"] = "1"
assert work.enabled() and work.handled(root, CID, "t0", "review retry", "Ask about retries")
assert not work.handled(root, CID, "t0", "read wa-" + "a" * 32, "x")
send_cards.Store(root)._save(CID, {"recent_save": {"turn": "t0"}})
assert not work.handled(root, CID, "t0", "review", "Save it, then ask about it")
assert work.handled(root, CID, "t1", "review", "x")

BRIEF = "Is it safe to retry after a timeout?"
NOTE = "The destination cannot prove or deduplicate the effect."
LATER = "Payments are in scope."

# 1. MC asks a first reviewer; the owner approves; the reviewer answers.
made = propose("t1", BRIEF, "codex", "ask about retries")
assert made["kind"] == "card" and made["text"] == BRIEF
assert propose("t1", BRIEF, "codex", "ask about retries")["card"] == made["card"]   # a retried turn
assert not Relay(root).pull()                                          # nothing leaves before approval
rid1, _ = approve(made["card"])
item = answer(rid1, "codex", "Yes.")
assert item["assignments"][0]["phase"] == "verified" and item["assignments"][0]["answer"] == "Yes."
ref, piece = item["ref"], item["id"]
print("PASS 1 structured proposal, approval bound to the preview, verified answer in the work record")

# 2. The owner's clarification joins the brief.
noted = propose("t2", NOTE, "codex", "note " + ref)
assert noted == dict(kind="note", work=ref, cards=[])
assert propose("t2", NOTE, "codex", "note " + ref)["kind"] == "note"
item = work.project(svc, CID)["items"][-1]
assert item["additions"] == [NOTE] and item["assignments"][0]["missing"] == 1
print("PASS 2 clarification recorded once; the earlier answer is marked as given without it")

# 3. The same work to a second reviewer, clarification included: the case that failed.
refused(lambda: propose("t3", "What does the other one think?", "claude-code", "second opinion"), "Which work?")
second = propose("t3", "What does the other one think?", "claude-code", "work " + ref)
assert BRIEF in second["text"] and NOTE in second["text"] and "What does the other one think" not in second["text"]
rid2, sent_text = approve(second["card"])
assert NOTE in sent_text
assert any(r["request_id"] == rid2 and NOTE in r["action"] for r in Relay(root).pull())
# A further note before pickup: what was sent is cancelled and needs a new approval.
noted = panel("work_note", piece, text=LATER)
assert noted["state"] == "proposed"
assert ledger.load(root, rid2)["closed"] == "cancelled"
assert all(r["request_id"] != rid2 for r in Relay(root).pull())
pending = saved_handoff.pending(svc, CID, OWNER)
assert pending == [noted["code"]]
refused(lambda: card(second["card"], "preview")) if send_cards.Store(root).get(CID, second["card"])["state"] == "preview_pending" else None
rid3, sent_text = approve(noted["code"])
assert sent_text.index(BRIEF) < sent_text.index(NOTE) < sent_text.index(LATER)
item = answer(rid3, "claude-code", "No. A retry can repeat the effect.")
assert [a["phase"] for a in item["assignments"]] == ["verified", "verified"]
print("PASS 3 second reviewer receives the brief with both notes; the unpicked earlier send was cancelled")

# 4. Returned as incomplete, approved again, corrected.
dropped = panel("work_return", piece, text="Never sent.")
assert card(dropped["card"] if "card" in dropped else dropped["code"], "cancel")["state"] == "cancelled"
kept = work.project(svc, CID)["items"][-1]["assignments"][0]
assert kept["phase"] == "verified" and kept["answer"] == "Yes."          # nothing is lost until approval
returned = panel("work_return", piece, text="Says nothing about proof of the effect.")
assert returned["state"] == "proposed"
assert work.project(svc, CID)["items"][-1]["assignments"][0]["answer"] == "Yes."
rid4, sent_text = approve(returned["code"])
assert "Returned for correction: Says nothing" in sent_text and LATER in sent_text and ledger.load(root, rid4)
assert work.project(svc, CID)["items"][-1]["assignments"][0]["phase"] == "queued"   # the old report does not count
CORRECTED = "No. Record the outcome as unknown and do not retry."
item = answer(rid4, "codex", CORRECTED)
assert item["assignments"][0]["answer"] == CORRECTED and item["assignments"][0]["phase"] == "verified"
print("PASS 4 correction with a reason, its own approval, corrected answer")

# 5. One outcome, history beneath.
panel("work_accept", piece)
shown = work.project(svc, CID)
item = shown["items"][-1]
assert item["settled"] and item["outcome"] == "Accepted from First reviewer" and item["answer"] == CORRECTED
assert [h["answer"] for h in item["history"] if h["what"] == "answered"] == ["Yes.", "No. A retry can repeat the effect.", CORRECTED]
assert set(shown["requests"]) >= {rid1, rid2, rid3, rid4}
refused(lambda: propose("t6", "One more", "claude-code", "work " + ref), "outcome")
refused(lambda: panel("work_note", piece, text="late"), "outcome")
print("PASS 5 one current outcome with all three answers kept beneath it")

# Accepting or withdrawing cancels a sent request that nobody picked up.
both = propose("t6a", "Which step needs a check?", "codex", "new check")
rid_unpicked, _ = approve(both["card"])
other = propose("t6b", "And for you?", "claude-code", "work " + both["work"])
rid_done, _ = approve(other["card"])
answer(rid_done, "claude-code", "The second step.")
panel("work_accept", work.project(svc, CID)["items"][-1]["assignments"][1]["id"])
assert ledger.load(root, rid_unpicked)["closed"] == "cancelled"
assert [a["phase"] for a in work.project(svc, CID)["items"][-1]["assignments"]] == ["withdrawn", "accepted"]
lone = propose("t6c", "Name the owner.", "codex", "new owner question")
rid_lone, _ = approve(lone["card"])
panel("work_withdraw", work.project(svc, CID)["items"][-1]["id"])
assert ledger.load(root, rid_lone)["closed"] == "cancelled"
assert card(lone["card"], "preview")["request_id"] == rid_lone          # an old card reports its own request
print("PASS accept and withdraw cancel unpicked sends")

# The web routes themselves: panel operation, card preview, and the sync the page polls.
from types import SimpleNamespace
from flask import Flask

app = Flask("host")
app.secret_key = "synthetic"
floor = SimpleNamespace(add_note=lambda *a: SimpleNamespace(outcome="kept"), get_note=lambda rid: None)
host = SimpleNamespace(cfg=lambda: {"base_url": "https://dev.minimoi.ai"}, _principal=lambda: OWNER,
                       _conversation=lambda cid: ({"id": cid}, None), _conv_floor=lambda conv: floor)
agent_ask._api = lambda: host
agent_ask.check_write = lambda base: None
agent_ask.service = lambda: svc
agent_ask.meeting_follow = None
import minimoi_portal.guild_ui.meeting_action as meeting_action
meeting_action.follow = lambda conv, floor: ([], 0)
agent_ask.with_html = None


def web(function, body, headers={"X-Record-Mode": "on_record"}):
    with app.test_request_context(method="POST", json=body, headers=headers):
        made = function(CID)
        response, status = made if isinstance(made, tuple) else (made, made.status_code)
        return status, response.get_json()


routed = propose("t6d", "Name the test.", "codex", "new test question")
status, shown = web(agent_ask.handoff_action, {"code": routed["card"], "op": "preview"})
assert status == 200 and shown["binding"]["text"] == "Name the test.", shown
work_id = shown["binding"]["work"]
status, noted = web(agent_ask.handoff_action, {"code": work_id, "op": "work_note", "edit": "Only one."})
assert status == 200 and noted["state"] == "proposed", noted
status, refusal = web(agent_ask.handoff_action, {"code": work_id, "op": "work_send", "to": "nobody"})
assert status == 409 and refusal["message"] == "That recipient is not set up for this work.", refusal
status, synced = web(agent_ask.requests_sync, {})
assert status == 200 and synced["work"]["items"][-1]["additions"] == ["Only one."], synced
assert noted["code"] in synced["preview_cards"] and synced["work"]["recipients"]
assert not {r["request_id"] for r in synced.get("custody", [])} & set(synced["work"]["requests"])
os.environ["MINIMOI_HANDOFF_WORK"] = "0"
status, off = web(agent_ask.handoff_action, {"code": noted["code"], "op": "preview"})
assert status == 409 and "switched off" in off["message"], off
os.environ["MINIMOI_HANDOFF_WORK"] = "1"
print("PASS web routes: panel operation, work card preview, sync view, refusal when switched off")

# A picked-up request is not lapsed by an addition; an unconfirmed send is withdrawn and sent again, never retried.
busy = propose("t9a", "Name the owner of the step.", "codex", "new owner")
rid_busy, _ = approve(busy["card"])
ledger.receipt(root, rid_busy, "codex")
panel("work_note", work.project(svc, CID)["items"][-1]["id"], text="One more fact.")
item = work.project(svc, CID)["items"][-1]
assert item["assignments"][0]["phase"] == "claimed" and item["assignments"][0]["missing"] == 1
assert ledger.load(root, rid_busy)["closed"] is None
lost = propose("t9b", "Name the check.", "claude-code", "new check two")
real_ask = svc.ask
def down(*a, **k):
    raise OSError("synthetic")
svc.ask = down
shown = card(lost["card"], "preview")
card(lost["card"], "rendered", shown["ticket"])
assert card(lost["card"], "approve", shown["ticket"])["state"] == "unknown"
svc.ask = real_ask
stuck = work.project(svc, CID)["items"][-1]
assert stuck["assignments"][0]["state"] == "approved, but not confirmed as sent"
assert card(lost["card"], "preview")["state"] == "unknown" and not Relay(root).pull()[1:]
panel("work_withdraw", stuck["id"])
again = panel("work_send", stuck["id"], to="claude-code")
approve(again["code"])
print("PASS picked-up work is not lapsed; an unconfirmed send is withdrawn and approved again")

# A stop part way through preparing a second assignment is finished by asking again.
part = propose("t10a", "Name the gate.", "codex", "new gate")
approve(part["card"])
real_offer = work._to_offer
work._to_offer = lambda *a: (_ for _ in ()).throw(OSError("synthetic stop"))
try:
    propose("t10b", "And you?", "claude-code", "work " + part["work"])
except OSError:
    pass
work._to_offer = real_offer
assert work.project(svc, CID)["items"][-1]["assignments"][1]["phase"] == "requested"
assert propose("t10c", "And you?", "claude-code", "work " + part["work"])["kind"] == "card"
assert work.project(svc, CID)["items"][-1]["assignments"][1]["phase"] == "offered"
# Older open work stays listed with its reports.
for n in range(5):
    propose(f"t11{n}", f"Question number {n}.", "codex", f"new question {n}")
listed = work.project(svc, CID)
assert busy["work"] in [i["ref"] for i in listed["items"]]
assert {a["request_id"] for i in listed["items"] for a in i["assignments"] if a["request_id"]} <= set(listed["requests"])
assert len(listed["items"]) > 5
print("PASS a half-prepared assignment is finished; open work is never dropped from the panel")

# Cancel, separate work, switched off.
fresh = propose("t7", "Name the rollback step.", "claude-code", "new rollback question")
assert card(fresh["card"], "cancel")["state"] == "cancelled"
assert work.project(svc, CID)["items"][-1]["assignments"][0]["phase"] == "withdrawn"
refused(lambda: propose("t8", "Name the recovery step.", "claude-code", "recovery question"), "Which work?")
fresh = propose("t8", "Name the recovery step.", "claude-code", "new recovery question")
os.environ["MINIMOI_HANDOFF_WORK"] = "0"
refused(lambda: card(fresh["card"], "preview"))
assert not work.enabled()
print("PASS cancel withdraws; with the setting off a work card cannot be opened or sent")


# Faults found in review.
os.environ["MINIMOI_HANDOFF_WORK"] = "1"


def latest():
    return work.project(svc, CID)["items"][-1]


def fresh(turn, title):
    made = propose(turn, "Question " + title, "codex", "new " + title)
    rid, _ = approve(made["card"])
    return rid, latest()["id"]


def close_window(assignment):
    with transaction("user=owner") as cur:
        cur.execute("UPDATE coordination.work SET due=now()-interval '61 minutes', deadline=now()-interval '1 minute' "
                    "WHERE id=%s", (assignment,))


# A decision applies to what the page showed.
rid, one = fresh("f1", "stale click")
answer(rid, "codex", "Answer A")
on_screen = str(latest()["assignments"][0]["revision"])
back = panel("work_return", one, text="Incomplete.")
rid_b, _ = approve(back["code"])
answer(rid_b, "codex", "Answer B")
refused(lambda: panel("work_accept", one, seen=on_screen), "changed since")
refused(lambda: panel("work_withdraw", one, seen=on_screen), "changed since")
refused(lambda: work.panel_action(svc, OWNER, CID, "work_accept", one), "Reload")
assert not latest()["settled"]
panel("work_accept", one)
assert latest()["answer"] == "Answer B"
print("PASS faults: a stale or blind click decides nothing")

# A pickup that is not in the record yet blocks a change, and the answer is not lost.
rid, two = fresh("f2", "lost pickup")
ledger.receipt(root, rid, "codex")
real = work.Store.apply


def no_claim(self, seat, wid, key, action, *args, **kwargs):
    if action == "claim":
        raise RuntimeError("claim unavailable")
    return real(self, seat, wid, key, action, *args, **kwargs)


work.Store.apply = no_claim
refused(lambda: panel("work_note", two, text="Late note."), "not recorded yet")
assert latest()["assignments"][0]["state"] == "picked up; not in the record yet" and not latest()["additions"]
work.Store.apply = real
ledger.result(root, rid, "codex", "Answer to the first version")
assert latest()["assignments"][0]["answer"] == "Answer to the first version"
print("PASS faults: an unrecorded pickup holds the change and keeps the answer")

# A refused change leaves the send as it was.
rid, three = fresh("f3", "refused note")
for n in range(100):
    with transaction("user=approver") as cur:
        cur.execute("SELECT coordination.apply_v1(%s,%s,(coordination.read_v1(%s)->>'revision')::bigint,'add',%s)",
                    (three, str(uuid4()), three, json.dumps(dict(text="n"))))
card_code = panel("work_card", three)["code"]
rid_after, _ = approve(card_code)
try:
    panel("work_note", three, text="One too many.")
    raise AssertionError("expected the limit")
except Exception as exc:
    assert "budget" in str(exc), exc
assert latest()["assignments"][0]["phase"] == "queued" and ledger.load(root, rid_after)["closed"] is None
panel("work_withdraw", three)
assert ledger.load(root, rid_after)["closed"] == "cancelled"
print("PASS faults: a refused change cancels nothing")

# An answer that arrived in time is recorded with no page open, after the window has closed.
rid, four = fresh("f4", "late look")
ledger.receipt(root, rid, "codex")
ledger.result(root, rid, "codex", "On time")
with transaction("user=owner") as cur:           # the window ends just after the reply, long before anyone looks
    cur.execute("UPDATE coordination.work SET due=now()-interval '1 hour', deadline=now()+interval '1 second' WHERE id=%s",
                (four,))
time.sleep(2)
thread = work.catch_up_soon(root, every=0)
assert thread is not None
thread.join(30)
store = work.Store(svc, CID)
view = store.read(four)
assert view["phase"] == "verified" and view["assignments"][0]["answer"] == "On time", view["phase"]
assert rid in store.done()
assert [h["what"] for h in latest()["history"] if h["what"] == "answered"] == ["answered"]
print("PASS faults: the sync records a timely answer after the window, with no page open")

# What never arrived in time is said plainly, and can be withdrawn and sent again.
rid, five = fresh("f5", "never picked up")
close_window(five)
assert latest()["assignments"][0]["state"] == "not picked up in time; withdraw it to send again"
panel("work_withdraw", five)
assert ledger.load(root, rid)["closed"] == "cancelled"
print("PASS faults: a missed window is stated and can be withdrawn")

# Finished work stays listed.
shown = work.project(svc, CID)
listed = {i["ref"] for i in shown["items"]} | {e["ref"] for e in shown["earlier"]}
assert shown["earlier"] and len(listed) == len(work.Store(svc, CID).pieces())
print("PASS faults: every piece of work in the conversation is listed")



# A stop still works when catching up records the pickup on the way.
rid, six = fresh("f6", "stop during catch-up")
on_screen = str(latest()["assignments"][0]["revision"])
ledger.receipt(root, rid, "codex")
panel("work_withdraw", six, seen=on_screen)
assert latest()["assignments"][0]["phase"] == "held"
rid, seven = fresh("f7", "stop with an answer waiting")
on_screen = str(latest()["assignments"][0]["revision"])
ledger.receipt(root, rid, "codex")
ledger.result(root, rid, "codex", "Here already")
refused(lambda: panel("work_withdraw", seven, seen=on_screen), "answer has arrived")
assert latest()["assignments"][0]["phase"] == "verified"
rid, eight = fresh("f8", "stop when the pickup cannot be recorded")
on_screen = str(latest()["assignments"][0]["revision"])
ledger.receipt(root, rid, "codex")
work.Store.apply = no_claim
panel("work_withdraw", eight, seen=on_screen)
work.Store.apply = real
assert latest()["assignments"][0]["phase"] == "held"                       # picked up, so never "withdrawn"
assert "not recorded" in work.Store(svc, CID).read(eight)["history"][-1]["reason"]
print("PASS faults: the owner can always stop, and an arrived answer is not stopped unseen")

# A note committed, the portal stopped before cancelling the old send, and the recipient then picked it up.
def interrupted_note(turn, name, pickup):
    rid, assignment = fresh(turn, name)
    with transaction("user=approver") as cur:
        cur.execute("SELECT coordination.apply_v1(%s,%s,(coordination.read_v1(%s)->>'revision')::bigint,'add',%s)",
                    (assignment, str(uuid4()), assignment, json.dumps(dict(text="Changed, then stopped"))))
    assert work.Store(svc, CID).read(assignment)["phase"] == "offered"
    if pickup:
        ledger.receipt(root, rid, "codex")
    return rid, assignment


rid, ten = interrupted_note("f10", "pickup of a lapsed send", pickup=True)
panel("work_withdraw", ten)
assert latest()["assignments"][0]["phase"] == "held"
# Sent again after such a break: the first send is still open, and its pickup is found beneath the newer one.
rid, eleven = interrupted_note("f11", "pickup beneath a newer send", pickup=False)
with work.lock(root):
    store = work.Store(svc, CID)
    state = store.state()
    newer = dict(state["work_sent"][eleven][-1])
newer_rid, _ = approve(panel("work_card", eleven)["code"])
ledger.receipt(root, rid, "codex")                                            # the first send, picked up late
panel("work_withdraw", eleven)
assert latest()["assignments"][0]["phase"] == "held"
assert ledger.load(root, newer_rid)["closed"] == "cancelled"
print("PASS faults: a stop holds work whose pickup the record lacks, from any of its sends")

# Accepting one answer must not call another reviewer's picked-up send "withdrawn".
rid, twelve = fresh("f12", "accept beside an unrecorded pickup")
answer(rid, "codex", "The answer to keep")
asked = propose("f12b", "And you?", "claude-code", "work " + latest()["ref"])
old_rid, _ = approve(asked["card"])
other = [a["id"] for a in latest()["assignments"] if a["id"] != twelve][0]
with transaction("user=approver") as cur:          # the note commits, the portal stops before cancelling the send
    cur.execute("SELECT coordination.apply_v1(%s,%s,(coordination.read_v1(%s)->>'revision')::bigint,'add',%s)",
                (twelve, str(uuid4()), twelve, json.dumps(dict(text="Changed, then stopped"))))
new_rid, _ = approve(panel("work_card", other)["code"])
ledger.receipt(root, old_rid, "claude-code")
refused(lambda: panel("work_accept", twelve), "not recorded")
assert [a["phase"] for a in latest()["assignments"]] == ["verified", "queued"] and not latest()["settled"]
panel("work_withdraw", other)
panel("work_accept", twelve)
assert [a["phase"] for a in latest()["assignments"]] == ["accepted", "held"]
assert ledger.load(root, new_rid)["closed"] == "cancelled"
print("PASS faults: an outcome does not call a picked-up send withdrawn")

# Cancelling an older card does not stop the newer offer.
old = propose("f9", "Question old card", "codex", "new old card")
nine = latest()["id"]
store = work.Store(svc, CID)
with transaction("user=approver") as cur:
    cur.execute("SELECT coordination.apply_v1(%s,%s,(coordination.read_v1(%s)->>'revision')::bigint,'add',%s)",
                (nine, str(uuid4()), nine, json.dumps(dict(text="Changed elsewhere"))))
assert card(old["card"], "cancel")["state"] == "cancelled"
assert latest()["assignments"][0]["phase"] == "offered"
print("PASS faults: an old card cancels only itself")

