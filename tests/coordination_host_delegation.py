"""MiniMoi 1.3 B16 and B17 through the portal: real thread database, request ledger, relay, ask service and one page
call. The Mac agent is played by the ledger's own receipt and result functions. Run by coordination/tests/run.sh."""
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import psycopg2
from flask import Flask

from core.agent_requests import ledger
from core.supervision.relay import Relay
from minimoi_portal.guild_ui import agent_ask, work_delegation, work_threads, work_threads_api
from native_coordination import threads as T

if not __debug__:
    raise RuntimeError("Run with assertions enabled")
admin = "user=owner"
T.install(admin)
T.grant(admin, "staging", "chief", {"owner": "person", "mc": "agent", "claude-code": "agent", "codex": "agent"})
tmp = Path(tempfile.mkdtemp())
root = str(tmp / "ledger")
settings = tmp / "work.json"
settings.write_text(json.dumps(dict(seats=dict(approver="user=approver", lead="user=chief", coordinator="user=planner",
                                               verifier="user=checker"),
                                    recipients=dict(codex=dict(route="x", reviewer="user=worker", label="Codex")))))
os.environ.update(MINIMOI_HANDOFF_WORK_CONFIG=str(settings), MINIMOI_HANDOFF_13="1", MINIMOI_WORK_THREADS="staging")
os.environ.pop("MINIMOI_THREAD_DELEGATION", None)
svc = agent_ask.AskService(root)
svc.link_base = "/guild-next"
CID = "c-0a1b2c3d4e5f"


def sql(statement, *args):
    c = psycopg2.connect(admin)
    try:
        with c, c.cursor() as cur:
            cur.execute(statement, args)
    finally:
        c.close()


def late(no, column):
    sql(f"UPDATE work_threads.ask_track SET {column} = clock_timestamp() - interval '2 hours' WHERE ask_no = %s", no)


def listen(*names):
    for name in names:
        ledger.arm(root, name)


def deaf(*names):
    for name in names:
        ledger.unarm(root, name)


def asks():
    return {a["no"]: a for a in work_threads.view(svc, CID)["asks"]}


def number(made):
    return next(a["no"] for a in work_threads.client().pending("mc")
                if work_threads.request_id(a["work"], a["no"], a["target"]) == made["request_id"])


# Off: the route is as it was. Nothing is followed and the page carries no ask list.
made = svc.ask({"id": CID}, {"text": "Both of you: check the staging build."}, "note-1", ["codex", "claude-code"])
assert all(m["ok"] for m in made), made
codex_rid, claude_rid = made[0]["request_id"], made[1]["request_id"]
codex_no, claude_no = number(made[0]), number(made[1])
listen("codex")
work_threads.tick(root, send=True)
assert "asks" not in work_threads.view(svc, CID)
sql("SELECT 1")
c = psycopg2.connect(admin)
with c, c.cursor() as cur:
    cur.execute("SELECT count(*) FROM work_threads.ask_track")
    assert cur.fetchone()[0] == 0
c.close()
print("PASS 1 with the switch off nothing is followed and the page is unchanged")

# On. Codex's connection is seen and it has the request; Claude Code's is not.
os.environ["MINIMOI_THREAD_DELEGATION"] = "1"
assert [r["request_id"] for r in Relay(root).pull()] == [codex_rid]
work_threads.tick(root, send=True)
assert asks()[codex_no]["state"] == "sent"                              # handed to the relay is not picked up
ledger.receipt(root, codex_rid, "codex")
work_threads.tick(root, send=True)
work_threads.tick(root, send=True)
shown = asks()
assert shown[codex_no]["state"] == "picked_up" and shown[codex_no]["words"] == "picked up"
assert shown[claude_no]["state"] == "sent" and not ledger.load(root, claude_rid)
print("PASS 2 a pickup is recorded from the recipient's own receipt, apart from sending")

# Claude Code never picks up. Master Craftsman follows up on the thread, once per lapse, with no word from the owner.
late(claude_no, "due_at")
work_threads.tick(root, send=True)
work_threads.tick(root, send=True)                                      # the second pass adds nothing: not due yet
lines = [m["body"] for m in work_threads.view(svc, CID)["messages"] if m["kind"] == "system" and "follow-up" in m["body"]]
assert len(lines) == 1 and "claude-code has not picked up" in lines[0] and "follow-up 1 of 3" in lines[0], lines
assert asks()[claude_no]["follow_ups"] == 1 and asks()[claude_no]["words"].startswith("not picked up in time")
for _ in range(2):
    late(claude_no, "next_follow_up")
    work_threads.tick(root, send=True)
assert asks()[claude_no]["needs_owner"] and asks()[claude_no]["follow_ups"] == 3
late(claude_no, "next_follow_up")
work_threads.tick(root, send=True)
assert sum("follow-up" in m["body"] for m in work_threads.view(svc, CID)["messages"]) == 3      # three, then the owner
print("PASS 3 a missed pickup is followed up three times by the lead and then left for the owner")

# The owner corrects the instruction Claude Code never collected. Only the corrected ask is ever handed out.
fixed = work_delegation.correct(svc, CID, "fix-000001", claude_no, "Check the staging build tagged candidate-7 only.")
assert work_delegation.correct(svc, CID, "fix-000001", claude_no, "Check the staging build tagged candidate-7 only.")["no"] == fixed["no"]
listen("claude-code")
work_threads.tick(root, send=True)
new_rid = work_threads.request_id(str(work_threads.find(CID)), fixed["no"], "claude-code")
pulled = [r["request_id"] for r in Relay(root).pull()]
assert new_rid in pulled and claude_rid not in pulled and not ledger.load(root, claude_rid)
assert "candidate-7" in ledger.load(root, new_rid)["request"]["action"]
shown = asks()
assert shown[claude_no]["state"] == "superseded" and shown[fixed["no"]]["supersedes"] == claude_no
print("PASS 4 a corrected ask replaces the old one; the old wording is never sent")

# Codex picked up, then its connection drops and nothing more comes: it is found and offered again, and when it is back
# it has the same request, so there is one answer.
deaf("codex")
os.utime(os.path.join(root, "pending", "codex.armed"), (1, 1)) if os.path.exists(os.path.join(root, "pending", "codex.armed")) else None
late(codex_no, "lease_until")
work_threads.tick(root, send=True)
assert asks()[codex_no]["state"] in ("sent", "not_picked_up") and asks()[codex_no]["attempt"] == 2
assert any("has not been heard from since" in m["body"] for m in work_threads.view(svc, CID)["messages"])
listen("codex")
work_threads.tick(root, send=True)
assert asks()[codex_no]["state"] == "picked_up" and asks()[codex_no]["attempt"] == 2
assert len([r for r in ledger.for_conversation(root, CID) if r["request"]["to"] == "codex"]) == 1     # never a second request
ledger.result(root, codex_rid, "codex", "candidate-7: 174 regressions pass.")
work_threads.tick(root, send=True)
work_threads.tick(root, send=True)
assert asks()[codex_no]["state"] == "answered"
assert sum(m["kind"] == "answer" and m["author"] == "codex" for m in work_threads.view(svc, CID)["messages"]) == 1
print("PASS 5 a recipient that dropped away is offered the ask again and answers it once")

# One ask is called off from the page. Claude Code already has it, so the record says requested, not done.
app = Flask("delegation")
app.secret_key = "synthetic"
host = SimpleNamespace(cfg=lambda: {"base_url": "https://dev.minimoi.ai"}, _principal=lambda: "synthetic",
                       _conversation=lambda cid: ({"id": cid}, None))
agent_ask._api = lambda: host
agent_ask.service = lambda: svc
from minimoi_portal.guild_ui import saved_handoff
saved_handoff.owner = lambda: "synthetic"
work_threads_api.check_write = lambda base: None


def call(body):
    with app.test_request_context(f"/x/{CID}", method="POST", json=body):
        from flask import request
        request.view_args = {"cid": CID}
        made_ = work_delegation.cancel_route(CID)
        response, status = made_ if isinstance(made_, tuple) else (made_, made_.status_code)
        return status, response.get_json()


ledger.receipt(root, new_rid, "claude-code")
work_threads.tick(root, send=True)
assert asks()[fixed["no"]]["state"] == "picked_up"
assert call({"id": "cancel-000001", "no": "x"})[0] == 422
status, done = call({"id": "cancel-000001", "no": fixed["no"], "reason": "No longer needed."})
assert status == 200 and done["state"] == "cancel_requested" and "already been picked up" in done["words"], (status, done)
assert call({"id": "cancel-000001", "no": fixed["no"], "reason": "No longer needed."})[0] == 200     # a repeat is harmless
assert call({"id": "cancel-000002", "no": fixed["no"]})[0] == 409
assert call({"id": "cancel-000003", "no": codex_no})[0] == 409                                        # answered already
work_threads.tick(root, send=True)
assert asks()[fixed["no"]]["state"] in ("cancel_requested", "answered_late")
os.environ.pop("MINIMOI_THREAD_DELEGATION")
assert call({"id": "cancel-000004", "no": fixed["no"]})[0] == 404                                     # off: no such call
print("PASS 6 the owner calls off one ask; one already picked up reads 'cancel requested'")
print("PASS work delegation through the portal")
