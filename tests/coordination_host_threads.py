"""Spec 60 step 1 end to end in the portal: real thread database, request ledger, relay, ask service and page calls.
The Mac agent is played by the ledger's own receipt and result functions. Empty database, test roles installed."""
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

from flask import Flask

from core.agent_requests import ledger
from core.supervision.relay import Relay
from minimoi_portal.guild_ui import agent_ask, work_threads, work_threads_api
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
os.environ.update(MINIMOI_HANDOFF_WORK_CONFIG=str(settings), MINIMOI_HANDOFF_13="1")
CID = "c-1234567890ab"
svc = agent_ask.AskService(root)
svc.link_base = "/guild-next"
assert not work_threads.enabled()                                       # off until the installation is named
os.environ["MINIMOI_WORK_THREADS"] = "staging"
assert work_threads.enabled()


def mac(rid, who, text):
    ledger.receipt(root, rid, who)
    ledger.result(root, rid, who, text)


def listen(*names):
    for name in names:
        ledger.arm(root, name)


FIRST = "Ask Codex whether the retry is safe."
CLARIFY = "One clarification: the destination cannot deduplicate."
SECOND = "Ask Claude Code what it thinks."

# 1. The owner asks; the thread opens; no approval, and nothing on the ledger until the Mac collects.
made = svc.ask({"id": CID}, {"text": FIRST}, "note-1", ["codex"])
assert made[0]["ok"] is True and made[0]["thread"].startswith("T-"), made
assert svc.ask({"id": CID}, {"text": FIRST}, "note-1", ["codex"])[0]["request_id"] == made[0]["request_id"]
words = svc.words(made)
assert made[0]["thread"] in words and "/guild-next/guild/threads/" + CID in words and "approv" not in words.lower()
assert not Relay(root).pull()
work_threads.tick(root, send=True)
assert not Relay(root).pull(), "no listener yet: the question waits on the thread"
shown = work_threads.view(svc, CID)
assert shown["waiting"][0]["state"] == "waiting to be collected"
assert [p["state"] for p in shown["presence"]] == ["never seen", "never seen"]
print("PASS 1 an ask goes on the thread with no approval and waits while the agent is not seen")

# 2. The connection is seen: the whole thread goes with the request, once.
listen("codex", "claude-code")
work_threads.tick(root, send=True)
work_threads.tick(root, send=True)
pulled = Relay(root).pull()
assert [r["to"] for r in pulled] == ["codex"] and pulled[0]["request_id"] == made[0]["request_id"]
assert "attachment" in pulled[0] and FIRST in ledger.read_attachment(root, pulled[0]["request_id"])
assert work_threads.view(svc, CID)["waiting"][0]["state"] == "on its way"
mac(pulled[0]["request_id"], "codex", "Not without a key.")
work_threads.tick(root, send=False)
work_threads.tick(root, send=False)
shown = work_threads.view(svc, CID)
assert [m["kind"] for m in shown["messages"]] == ["request", "system", "ask", "answer"] and shown["waiting"] == []
assert shown["messages"][-1]["body"] == "Not without a key." and shown["messages"][-1]["author"] == "codex"
print("PASS 2 the report returns as the agent's answer in the thread, once")

# 3. The owner adds a clarification; the second reviewer reads it without anything being copied by hand.
work_threads.mirror(CID, CLARIFY, "note-2", svc.scrub)
work_threads.mirror(CID, CLARIFY, "note-2", svc.scrub)
work_threads.mirror(CID, FIRST, "note-1", svc.scrub)                    # the note that opened it is not added twice
work_threads.mirror(CID, "Keep this here, don't share it.", "note-3", svc.scrub)
made = svc.ask({"id": CID}, {"text": SECOND}, "note-4", ["claude-code"])
work_threads.tick(root, send=True)
(second,) = [r for r in Relay(root).pull() if r["to"] == "claude-code"]
attached = ledger.read_attachment(root, second["request_id"])
assert attached.index(FIRST) < attached.index("Not without a key.") < attached.index(CLARIFY) < attached.index(SECOND)
assert "Keep this here" not in attached and attached.count(CLARIFY) == 1
assert attached.count("(request):\n" + FIRST) == 1 and "(note):\n" + FIRST not in attached
mac(second["request_id"], "claude-code", "Agreed: without deduplication, do not retry.")
work_threads.tick(root, send=False)
print("PASS 3 the clarification reaches the second reviewer through the thread itself")

# 4. One ask at a time per agent; a later one is composed after the first is answered, with what came between.
a = svc.ask({"id": CID}, {"text": "Ask Codex for one test."}, "note-5", ["codex"])
b = svc.ask({"id": CID}, {"text": "Ask Codex for a second test."}, "note-6", ["codex"])
listen("codex")
work_threads.tick(root, send=True)
assert ledger.load(root, a[0]["request_id"]) and not ledger.load(root, b[0]["request_id"])
work_threads.mirror(CID, "Both on staging only.", "note-7", svc.scrub)
mac(a[0]["request_id"], "codex", "Time out the call.")
work_threads.tick(root, send=True)
assert "Both on staging only." in ledger.read_attachment(root, b[0]["request_id"])
ledger.needs_you(root, b[0]["request_id"], "codex", "Which environment?")
work_threads.tick(root, send=False)
work_threads.tick(root, send=False)
shown = work_threads.view(svc, CID)
assert shown["messages"][-1]["kind"] == "note" and shown["messages"][-1]["body"].endswith("Which environment?")
assert [w["state"] for w in shown["waiting"]] == ["asked for something first"], shown["waiting"]
ledger.result(root, b[0]["request_id"], "codex", "Then: replay the call twice. Card 4111 1111 1111 1111.")
work_threads.tick(root, send=False)
last = work_threads.view(svc, CID)["messages"][-1]
assert last["kind"] == "answer" and "replay the call" in last["body"] and "4111 1111" not in last["body"], last["body"]
assert work_threads.view(svc, CID)["waiting"] == []
print("PASS 4 an agent gets one ask at a time, with the thread as it stands when it goes")

# An ask that cannot be handed over never stops another agent's.
c = svc.ask({"id": CID}, {"text": "Ask Codex for a third test."}, "note-10", ["codex"])
d = svc.ask({"id": CID}, {"text": "Ask Claude Code to check it."}, "note-11", ["claude-code"])
listen("codex", "claude-code")
real = work_threads.ar.create_request


def broken(root_, **kw):
    if kw["to"] == "codex":
        raise ledger.Refused("id_reused", "half written earlier")
    return real(root_, **kw)


work_threads.ar.create_request = broken
work_threads.tick(root, send=True)
work_threads.ar.create_request = real
assert ledger.load(root, d[0]["request_id"]) and not ledger.load(root, c[0]["request_id"])
print("PASS 4b a question back keeps the ask open, reports are scrubbed, and one stuck ask blocks no other")

# 5. What is refused says so and records nothing.
before = len(work_threads.view(svc, CID)["messages"])
made = svc.ask({"id": CID}, {"text": "Ask Grok."}, "note-8", ["grok"])
assert made[0]["ok"] is False and "not connected" in made[0]["error"]
assert svc.ask({"id": CID}, {"text": "x" * 16001}, "note-9", ["codex"])[0]["ok"] is False
assert len(work_threads.view(svc, CID)["messages"]) == before
print("PASS 5 an unconnected agent or an oversize message records nothing")

# 6. The page's two calls, owner only.
app = Flask("threads")
app.secret_key = "synthetic"
host = SimpleNamespace(cfg=lambda: {"base_url": "https://dev.minimoi.ai"}, _principal=lambda: "synthetic",
                       _conversation=lambda cid: ({"id": cid}, None))
os.environ["MINIMOI_MC_TOOLS_PRINCIPAL"] = "synthetic"
agent_ask._api = lambda: host
agent_ask.service = lambda: svc
from minimoi_portal.guild_ui import saved_handoff
saved_handoff.owner = lambda: "synthetic"
work_threads_api.check_write = lambda base: None


def call(function, method="GET", body=None, query=""):
    with app.test_request_context(f"/x/{CID}{query}", method=method, json=body):
        from flask import request
        request.view_args = {"cid": CID}
        made = function(CID)
        response, status = made if isinstance(made, tuple) else (made, made.status_code)
        return status, response.get_json()


status, got = call(work_threads_api.read)
assert status == 200 and got["thread"]["ref"].startswith("T-") and got["next"] == got["thread"]["head"]
status, got = call(work_threads_api.read, query=f"?after={got['next']}")
assert status == 200 and got["messages"] == []
status, noted = call(work_threads_api.note, "POST", {"text": "From the page.", "id": "page-note-1"})
assert status == 200
assert call(work_threads_api.note, "POST", {"text": "From the page.", "id": "page-note-1"})[1]["no"] == noted["no"]
assert call(work_threads_api.note, "POST", {"text": " ", "id": "page-note-2"})[0] == 422
agent_ask.check_write = lambda base: None
saved_handoff.enabled = lambda: True
with app.test_request_context("/x", method="POST", json={"code": "abc", "op": "approve"},
                              headers={"X-Record-Mode": "on_record"}):
    made = agent_ask.handoff_action(CID)
    assert made.status_code == 409 and "sends nothing new" in made.get_json()["message"]
print("PASS 7 the earlier route sends nothing new while threads are on")
host._principal = lambda: "someone else"
assert call(work_threads_api.read)[0] == 403
print("PASS 6 the page reads what is new and adds the owner's note once; others are refused")
