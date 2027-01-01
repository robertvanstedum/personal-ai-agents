"""Spec 60 step 1 end to end in the portal: real thread database, request ledger, relay, ask service and page calls.
The Mac agent is played by the ledger's own receipt and result functions. Empty database, test roles installed."""
import hashlib
import json
import os
import tempfile
import urllib.error
from pathlib import Path
from types import SimpleNamespace

from flask import Flask

from core.agent_requests import ledger
from native_coordination.threads import Refused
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
assert [p["state"] for p in shown["presence"]] == ["not connected, never seen"] * 4      # Grok Build is the fourth since 31 December 2026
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
reached = {c["participant"]: c["through"] for c in shown["cursors"]}
assert reached["codex"] == 3 and reached["owner"] is None, reached          # it was served the thread up to its ask
print("PASS 2 the report returns as the agent's answer in the thread, once")

# 2b. The agent's session closes later and leaves a handoff on the finished request: the agent's own note on the thread, once, asking for nothing.
ledger.progress(root, pulled[0]["request_id"], "codex", ledger.HANDOFF_HEAD + " · session closed\n\nWhat is next: a key.")
work_threads.tick(root, send=False)
work_threads.tick(root, send=False)
notes = [m for m in work_threads.view(svc, CID)["messages"] if m["body"].startswith(ledger.HANDOFF_HEAD)]
assert [(m["author"], m["kind"], m["reply_no"]) for m in notes] == [("codex", "note", None)] and work_threads.view(svc, CID)["waiting"] == []
assert not [w for w in work_threads.listing() if w["needs_owner"]]
print("PASS 2b a closing handoff goes on the thread once and asks nobody anything")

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
made = svc.ask({"id": CID}, {"text": "Ask Gemini."}, "note-8", ["gemini"])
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


def call(function, method="GET", body=None, query="", cid=None):
    cid = cid or CID
    with app.test_request_context(f"/x/{cid}{query}", method=method, json=body):
        from flask import request
        request.view_args = {"cid": cid}
        made = function(cid)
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
work_threads_api.check_write = lambda base: None
head = call(work_threads_api.read)[1]["thread"]["head"]
assert call(work_threads_api.seen, "POST", {"through": head}) == (200, {"ok": True})
assert call(work_threads_api.seen, "POST", {"through": head + 5})[0] == 503
assert call(work_threads_api.seen, "POST", {"through": "1"})[0] == 422
host._conversation = lambda cid: ({"id": cid, "record_mode": "off_record"}, None)
assert call(work_threads_api.seen, "POST", {"through": 1})[0] == 409
host._conversation = lambda cid: ({"id": cid}, None)
assert {c["participant"]: c["through"] for c in call(work_threads_api.read)[1]["cursors"]}["owner"] == head

# An agent that drops away shows as absent before it is asked, keeps its question, and gets everything on return.
os.utime(os.path.join(root, "pending", "claude-code.armed"), (1, 1))
shown = work_threads.view(svc, CID)
assert [p["state"] for p in shown["presence"] if p["participant"] == "claude-code"][0].startswith("not connected since ")
made = svc.ask({"id": CID}, {"text": "Ask Claude Code to sum up."}, "note-12", ["claude-code"])
assert "has not been seen" in svc.words(made)
work_threads.tick(root, send=True)
assert not ledger.load(root, made[0]["request_id"])
work_threads.mirror(CID, "Added while it was away.", "note-13", svc.scrub)
listen("claude-code")
work_threads.ar.create_request = real
for ask_ in work_threads.client().pending("mc"):                             # anything still open for it is answered first
    rid = work_threads.request_id(ask_["work"], ask_["no"], ask_["target"])
    if ask_["target"] == "claude-code" and ledger.load(root, rid):
        ledger.result(root, rid, "claude-code", "Done.")
work_threads.tick(root, send=True)
assert "Added while it was away." in ledger.read_attachment(root, made[0]["request_id"])
print("PASS 8 an absent agent shows as absent, keeps its question and catches up from the whole thread")

# Master Craftsman's own tool puts his words on the thread and proposes no card.
from unittest import mock
from core.mc_tools import effects
from core.mc_tools.service import Caller, ToolService
from core.mc_tools import catalogue
from minimoi_portal.guild_ui.mc_tools_wiring import agent_asker
from tests.mc_tools.test_agent_ask_tool import _Conn, _Receipts

os.environ["MINIMOI_CARD_READS"] = "1"
receipts = _Receipts()
patches = [mock.patch.object(effects, name, fn) for name, fn in (
    ("receipt_exists", receipts.exists), ("begin_standing_effect", receipts.begin), ("reconcile_effect", receipts.reconcile),
    ("record_evidence", lambda *a, **k: "ev-1"), ("RECEIPTS", SimpleNamespace(finish=receipts.finish, read=receipts.read)))]
for p in patches:
    p.start()
OTHER, WORDS_ = "c-abcdefabcdef", "Ask Codex to check the phone path."
tool = ToolService(lambda: _Conn(), principal="robert", environment="prod", read_owner_note=lambda c, n: {"text": WORDS_},
                   agent_ask=agent_asker(svc))
bound = SimpleNamespace(conversation_id=OTHER, note_request_id="note-tool-1", policy_version="p", context=lambda *a: None)
tool._bind = lambda conn, caller: bound
tool._bind_again = lambda conn, caller, b: bound
caller = Caller("guild:robert:" + OTHER, "mc-chat", "run-1", "call-1", None, "minimoi_agent_ask",
                SimpleNamespace(tier=2, max_operations_per_turn=1))
made = tool._agent_ask(catalogue.validate("minimoi_agent_ask", {"to": ["codex"], "title": "phone path"}), caller, None)
assert made["code"] == "asked", made
seen_ = work_threads.view(svc, OTHER)
assert [m["kind"] for m in seen_["messages"]] == ["request", "system", "ask"] and seen_["messages"][0]["body"] == WORDS_
for p in patches:
    p.stop()
print("PASS 9 Master Craftsman's tool puts the owner's words on the thread and proposes no card")

# Stop: the question the Mac has not taken is withdrawn; the one an agent has cannot be recalled.
from core.supervision.relay import Relay
work_threads_api.check_write = lambda base: None
HALT = "c-0123456789ab"
listen("codex"), listen("claude-code")
for _ in range(2):                                                           # finish what earlier checks left open
    for ask_ in work_threads.client().pending("mc"):
        rid = work_threads.request_id(ask_["work"], ask_["no"], ask_["target"])
        doc_ = ledger.load(root, rid)
        if doc_ and doc_["closed"] is None:
            ledger.result(root, rid, ask_["target"], "Done.")
    work_threads.tick(root, send=True)
for ask_ in work_threads.client().pending("mc"):
    rid = work_threads.request_id(ask_["work"], ask_["no"], ask_["target"])
    if ledger.load(root, rid):
        ledger.result(root, rid, ask_["target"], "Done.")
work_threads.tick(root, send=False)
made = svc.ask({"id": HALT}, {"text": "Both of you: check the stop."}, "note-20", ["codex", "claude-code"])
work_threads.tick(root, send=True)
taken, waiting_ = made[0]["request_id"], made[1]["request_id"]
assert ledger.load(root, taken) and ledger.load(root, waiting_)
assert Relay(root).ack([taken]) == [taken]
stopped = call(work_threads_api.stop, "POST", {"id": "press-000001"}, cid=HALT)
assert stopped == (200, {"ok": True, "state": "stopped", "running": ["Codex"], "held": ["Claude Code"], "unknown": []}), stopped
relay = Relay(root, held=work_threads.held_back)
assert ledger.load(root, waiting_)["closed"] is None and waiting_ not in [r["request_id"] for r in relay.pull()]
assert call(work_threads_api.stop, "POST", {"id": "press-000001"}, cid=HALT)[0] == 200
ledger.result(root, taken, "codex", "Report after the stop.")
work_threads.tick(root, send=True)
shown = work_threads.view(svc, HALT)
assert shown["thread"]["state"] == "stopped" and "answer" not in [m["kind"] for m in shown["messages"]]
assert sorted(w["state"] for w in shown["waiting"]) == ["answered; the answer is held until you resume",
                                                         "not collected yet; held until you resume"], shown["waiting"]
again = svc.ask({"id": HALT}, {"text": "Ask again while stopped."}, "note-21", ["codex"])
assert again[0]["ok"] is False and "stopped" in again[0]["error"]
assert call(work_threads_api.resume, "POST", {"id": "press-000002"}, cid=HALT) == (200, {"ok": True, "state": "open"})
assert waiting_ in [r["request_id"] for r in relay.pull()]                   # released, not lost
ledger.result(root, waiting_, "claude-code", "Report after resuming.")
work_threads.tick(root, send=True)
shown = work_threads.view(svc, HALT)
answers = {m["author"]: m["body"] for m in shown["messages"] if m["kind"] == "answer"}
assert answers == {"codex": "Report after the stop.", "claude-code": "Report after resuming."}, answers
assert shown["thread"]["state"] == "open" and not shown["waiting"]
print("PASS 10 Stop keeps back what is not collected, keeps late answers, and resume releases both")

# 11. The guard: an agent's report proposes, only the owner's page approves, the runner claims and reports at the door.
from minimoi_portal.guild_ui import supervision
from scripts.mc_host import merge_runner

T.grant(admin, "staging", "chief", {"merger": "program"})
MERGE, SHA = "c-0000000000b1", "d" * 40
TOKEN = "t" * 48
os.environ.setdefault("DATABASE_URL", "postgresql://unused")   # the door asks only that one is named
door_app = Flask("door")
assert supervision.attach(door_app, {"MINIMOI_SUPERVISION": "1", "MINIMOI_SUPERVISION_WORKER_TOKEN_SHA256":
                                     hashlib.sha256(TOKEN.encode()).hexdigest()},
                          ledger_root=root, per_minute=1000)


def post(body, token=TOKEN):
    answer = door_app.test_client().post("/internal/supervision/v1/worker", json=body,
                                         headers={"Authorization": f"Bearer {token}"})
    if answer.status_code != 200:
        raise urllib.error.HTTPError("door", answer.status_code, "refused", {}, None)
    return answer.get_json()


class Hub:
    merged = []
    head = SHA

    def __call__(self, args):
        if args[:2] == ["repo", "view"]:
            return 0, json.dumps({"defaultBranchRef": {"name": "main"}}), ""
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps({"state": "OPEN", "isDraft": False,
                                  "baseRefName": "feature-base", "headRefOid": self.head}), ""
        self.merged.append(args)
        return 0, "HTTP/2.0 201 Created\n\n{}", ""


listen("codex")
asked = svc.ask({"id": MERGE}, {"text": "Ask Codex to get the change merged."}, "note-30", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
assert "PROPOSE MERGE" in ledger.load(root, asked)["request"]["action"]
mac(asked, "codex", "Checks pass.\nPROPOSE MERGE robertvanstedum/personal-ai-agents#12 at " + SHA + " into feature-base")
work_threads.tick(root, send=False)
shown = call(work_threads_api.read, cid=MERGE)[1]
(effect,) = shown["effects"]
assert [m["kind"] for m in shown["messages"]][-2:] == ["proposal", "answer"]
assert effect["state"] == "proposed" and effect["by"] == "Codex" and effect["commit"] == SHA and not shown["runner"]
yes = {"id": "decide-000001", "no": effect["no"], "digest": effect["digest"], "yes": True}
status, got = call(work_threads_api.decide, "POST", yes, cid=MERGE)
assert status == 409 and "not connected" in got["message"], got                  # nothing to carry it out
try:
    post({"phase": "effect_claim"}, token="x" * 48)
    raise AssertionError("claimed without the token")
except urllib.error.HTTPError as exc:
    assert exc.code == 401
runner = merge_runner.Runner(str(tmp / "runner"), post, Hub())
assert runner.step() is None and call(work_threads_api.read, cid=MERGE)[1]["runner"]
assert not Hub.merged
assert call(work_threads_api.decide, "POST", {**yes, "digest": "0" * 64, "id": "decide-000002"}, cid=MERGE)[0] == 409
assert call(work_threads_api.decide, "POST", yes, cid=MERGE) == (200, {"ok": True})
assert runner.step() == "done" and runner.step() is None and len(Hub.merged) == 1
shown = call(work_threads_api.read, cid=MERGE)[1]
assert shown["effects"][0]["state"] == "done" and shown["messages"][-1]["body"].startswith("Done: Merge ")
assert work_threads.proposal_in("PROPOSE MERGE a/b#1 at " + SHA + " into x\nbut not really") is None
print("PASS 11 a merge is proposed by an agent, approved on the page, done once by the runner, and reported")

# An agent that cannot read GitHub names only the number; the runner reads the commit; the owner sees it before approving.
BARE = "c-0000000000b2"
Hub.head = "e" * 40                                    # the same commit into the same branch is already done
listen("codex")
asked = svc.ask({"id": BARE}, {"text": "Ask Codex to propose merging 13."}, "note-31", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
mac(asked, "codex", "I cannot read GitHub.\nPROPOSE MERGE robertvanstedum/personal-ai-agents#13")
work_threads.tick(root, send=False)
shown = call(work_threads_api.read, cid=BARE)[1]
assert not shown["effects"] and [(x["number"], x["failed"]) for x in shown["lookups"]] == [(13, "")]
assert runner.step() is None and len(Hub.merged) == 1                            # reading changes nothing
shown = call(work_threads_api.read, cid=BARE)[1]
(effect,) = shown["effects"]
assert effect["state"] == "proposed" and effect["commit"] == "e" * 40 and effect["branch"] == "feature-base"
assert effect["by"] == "Codex" and not shown["lookups"]
listen("codex")
asked = svc.ask({"id": BARE}, {"text": "And 14, into the release branch."}, "note-32", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
mac(asked, "codex", "PROPOSE MERGE robertvanstedum/personal-ai-agents#14 into release")
work_threads.tick(root, send=False)
assert runner.step() is None
shown = call(work_threads_api.read, cid=BARE)[1]
assert len(shown["effects"]) == 1 and "not release" in shown["lookups"][0]["failed"], shown["lookups"]
assert work_threads.lookup_next(root) is None
assert call(work_threads_api.read, cid=BARE)[1]["messages"][-1]["kind"] == "answer"
assert [(x["name"], x["state"]) for x in call(work_threads_api.read, cid=BARE)[1]["programs"]] == [
    ("Mac sync", "not connected, never seen"), ("Merge runner", "connected")]
work_threads.heard_from_sync(root)
assert call(work_threads_api.read, cid=BARE)[1]["programs"][0]["state"] == "connected"
print("PASS 12 a proposal naming only the pull request gets its commit from the runner, and a mismatch is shown")

# Step 4: Master Craftsman's last line proposes a conclusion; only the owner settles it; finished work is listed.
assert work_threads.lead_concludes(BARE, "I would not conclude yet.", "turn-1") is None
assert work_threads.lead_concludes("c-0000000000ff", "PROPOSE CONCLUSION: no thread here.", "turn-2") is None
LINE = "Both say so.\n\nPROPOSE CONCLUSION: Merge it after the checks, both agree."
work_threads.lead_concludes(BARE, LINE, "turn-3")
work_threads.lead_concludes(BARE, LINE, "turn-3")
shown = call(work_threads_api.read, cid=BARE)[1]
offered = shown["outcome"]["proposed"]
assert offered["by"] == "mc" and offered["body"] == "Proposed conclusion: Merge it after the checks, both agree."
assert sum(m["body"] == offered["body"] for m in shown["messages"]) == 1
assert "PROPOSE CONCLUSION" in work_threads.guide(BARE)
assert call(work_threads_api.conclude, "POST", {"id": "conclude-000001", "no": offered["no"] + 9, "yes": True},
            cid=BARE)[0] == 409
assert call(work_threads_api.conclude, "POST", {"id": "conclude-000002", "no": offered["no"], "yes": True},
            cid=BARE) == (200, {"ok": True})
shown = call(work_threads_api.read, cid=BARE)[1]
assert shown["thread"]["state"] == "concluded" and shown["outcome"]["decision"]["body"].startswith("Concluded: Merge it")
(said,) = svc.ask({"id": BARE}, {"text": "One more."}, "note-33", ["codex"])
assert not said["ok"] and "concluded" in said["error"], said
row = next(w for w in work_threads.listing() if w["conversation"] == BARE)
assert row["state"] == "concluded" and row["decision"].startswith("Concluded:") and not row["needs_owner"]
assert call(work_threads_api.reopen, "POST", {"id": "reopen-0000001", "reason": " "}, cid=BARE)[0] == 409
assert call(work_threads_api.reopen, "POST", {"id": "reopen-0000002", "reason": "checks failed"}, cid=BARE)[0] == 200
assert call(work_threads_api.read, cid=BARE)[1]["thread"]["state"] == "open"
# Spending and publishing: an agent can only write down what it would take; the owner does it, or not.
listen("codex")
asked = svc.ask({"id": BARE}, {"text": "Ask Codex whether to buy it."}, "note-34", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
assert "PROPOSE SPEND" in ledger.load(root, asked)["request"]["action"]
mac(asked, "codex", "Worth it.\nPROPOSE SPEND: 12 EUR to Example GmbH for one month of the service")
work_threads.tick(root, send=False)
spend = [e for e in call(work_threads_api.read, cid=BARE)[1]["effects"] if e["kind"] == "spend"][0]
assert spend["state"] == "proposed" and spend["what"].startswith("12 EUR") and runner.step() is None
work = work_threads.find(BARE)
for attempt_ in (lambda: work_threads.client().decide(work, "owner", work_threads.key("x1"), spend["no"], spend["digest"], True),
                 lambda: work_threads.client().done_by_owner(work, "mc", work_threads.key("x2"), spend["no"], spend["digest"]),
                 lambda: work_threads.client().done_by_owner(work, "codex", work_threads.key("x3"), spend["no"], spend["digest"])):
    try:
        attempt_()
        raise AssertionError("something other than the owner's own record settled it")
    except Refused:
        pass
assert call(work_threads_api.decide, "POST", {"id": "decide-000010", "no": spend["no"], "digest": spend["digest"], "yes": True},
            cid=BARE) == (200, {"ok": True})
shown = call(work_threads_api.read, cid=BARE)[1]
assert [e["state"] for e in shown["effects"] if e["kind"] == "spend"] == ["done"]
assert shown["messages"][-1]["body"].startswith("Done by the owner: Spend money: 12 EUR") and len(Hub.merged) == 1
assert work_threads.manual_in("PROPOSE PUBLISH: the public site: the release note\nthen more") is None
assert work_threads.manual_in("PROPOSE PUBLISH: the public site: the release note") == ("publish", "the public site: the release note")
print("PASS 14 spending and publishing are only written down; the owner does them and says so")

# An agent that drops mid-answer is not shown as still working.
listen("codex")
asked = svc.ask({"id": BARE}, {"text": "A long one."}, "note-35", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
ledger.receipt(root, asked, "codex")


def waiting_state():
    return call(work_threads_api.read, cid=BARE)[1]["waiting"][-1]["state"]


assert waiting_state() == "working on it"
os.utime(Path(root) / "pending" / "codex.armed", (1, 1))
assert waiting_state() == "it had this when its connection dropped, and no answer has come", waiting_state()
listen("codex")
ledger.result(root, asked, "codex", "Done after all.")
work_threads.tick(root, send=False)
assert call(work_threads_api.read, cid=BARE)[1]["messages"][-1]["body"] == "Done after all."
print("PASS 15 a dropped agent shows as dropped, and its late answer still lands once")

# What the second review found, each shown not to happen.
from minimoi_portal.guild_ui import api as guild_api, saved_handoff
os.environ.setdefault("MINIMOI_MC_TOOLS_PRINCIPAL", "owner")
RECORDED = []
real, work_threads.lead_concludes = work_threads.lead_concludes, lambda *a: RECORDED.append(a)
see, record = guild_api._lead_hook(saved_handoff.owner(), {"id": BARE}, "turn-k", {"text": "Keep this here: the price."})
assert see("PROPOSE CONCLUSION: the price is 9.") and record() is None and not RECORDED      # a keep-here note
see, record = guild_api._lead_hook(saved_handoff.owner(), {"id": BARE}, "turn-l", {"text": "Sum up."})
record()
assert not RECORDED                                                          # nothing was kept, so nothing to record
see("PROPOSE CONCLUSION: fine.")
assert not RECORDED                                                          # seeing a reply records nothing
record()
assert len(RECORDED) == 1
work_threads.lead_concludes = real

listen("codex")
asked = svc.ask({"id": BARE}, {"text": "Why? " + "x" * 3900}, "note-36", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
action = ledger.load(root, asked)["request"]["action"]
assert len(action) <= ledger.ACTION_MAX and "[cut here: the whole question is message" in action and "PROPOSE SPEND" in action
mac(asked, "codex", "Noted.")
work_threads.tick(root, send=False)

listen("codex")
asked = svc.ask({"id": BARE}, {"text": "Propose 15."}, "note-37", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
mac(asked, "codex", "PROPOSE MERGE robertvanstedum/personal-ai-agents#15")
work_threads.tick(root, send=False)
assert work_threads.lookup_next(root)["number"] == 15
assert call(work_threads_api.stop, "POST", {"id": "press-000010"}, cid=BARE)[0] == 200
assert work_threads.lookup_next(root) is None                                # not read while stopped
assert work_threads.lookup_result(root, asked, "e" * 40, "feature-base", "")  # read just before the stop: kept, not spent
assert [x["failed"] for x in call(work_threads_api.read, cid=BARE)[1]["lookups"] if x["number"] == 15] == [""]
assert call(work_threads_api.resume, "POST", {"id": "press-000011"}, cid=BARE)[0] == 200
assert runner.step() is None
assert 15 in [e.get("number") for e in call(work_threads_api.read, cid=BARE)[1]["effects"]]

work = str(work_threads.find(BARE))
for n in range(work_threads.LOOKUPS_PER_WORK + 1):
    work_threads._save_lookup(root, {"key": f"r-failed{n}", "work": work, "who": "codex", "repo": "a/b", "number": n,
                                     "branch": "", "at": work_threads.time.time(), "failed": "no"})
work_threads._ask_lookup(root, work, "codex", "r-next", ("a/b", 99, ""), 10 ** 6)
assert work_threads.lookup_next(root)["number"] == 99                        # failures use up nothing
for name in os.listdir(os.path.join(root, "merge-lookups")):
    os.unlink(os.path.join(root, "merge-lookups", name))
assert work_threads.manual_in("PROPOSE PUBLISH: notes: run `make test`")[1] == "notes: run `make test`"
assert work_threads.manual_in("`PROPOSE SPEND: 1 EUR`") == ("spend", "1 EUR")

# Asked before the conclusion: not sent, and not handed to the Mac, after the reopening.
listen("codex")
taken = svc.ask({"id": BARE}, {"text": "Composed, not collected."}, "note-38", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
queued = svc.ask({"id": BARE}, {"text": "Never composed."}, "note-39", ["claude-code"])[0]["request_id"]
assert ledger.load(root, taken) and not ledger.load(root, queued)
assert call(work_threads_api.conclude, "POST", {"id": "conclude-000010", "no": None, "yes": True, "words": "Enough."},
            cid=BARE)[0] == 200
assert call(work_threads_api.reopen, "POST", {"id": "reopen-0000010", "reason": "one more point"}, cid=BARE)[0] == 200
listen("codex", "claude-code")
work_threads.tick(root, send=True)
assert not ledger.load(root, queued) and work_threads.held_back(ledger.load(root, taken))
assert not [a for a in work_threads.client().pending("mc") if a["work"] == work]
assert not call(work_threads_api.read, cid=BARE)[1]["waiting"]
listen("codex")
fresh = svc.ask({"id": BARE}, {"text": "The new point."}, "note-40", ["codex"])[0]["request_id"]
work_threads.tick(root, send=True)
assert not work_threads.held_back(ledger.load(root, fresh))
print("PASS 16 the second review's findings stay fixed")

assert work_threads.manual_in("* PROPOSE PUBLISH: Release notes: *important*") is None
assert work_threads.manual_in("**PROPOSE PUBLISH: notes: *all* of them**") == ("publish", "notes: *all* of them")
listen("codex")
asked = svc.ask({"id": BARE}, {"text": "Read before the reopening."}, "note-41", ["claude-code"])[0]["request_id"]
store = work_threads.client()
(held,) = [a for a in store.pending("mc") if a["work"] == work and a["target"] == "claude-code"]
work_threads._save_lookup(root, {"key": "r-old", "work": work, "who": "codex", "repo": "a/b", "number": 5, "branch": "",
                                 "at": 1.0, "failed": ""})
assert work_threads.lookup_next(root)["number"] == 5                           # waiting is not timed out
assert call(work_threads_api.conclude, "POST", {"id": "conclude-000011", "no": None, "yes": True, "words": "Again."},
            cid=BARE)[0] == 200
assert call(work_threads_api.reopen, "POST", {"id": "reopen-0000011", "reason": "more"}, cid=BARE)[0] == 200
assert work_threads.lookup_next(root) is None                                  # it belonged to the finished task
assert work_threads._hand_over(root, store, held) is None and not ledger.load(root, asked)
work_threads._save_lookup(root, {"key": "r-slow", "work": work, "who": "codex", "repo": "a/b", "number": 6, "branch": "",
                                 "at": 1.0, "failed": ""})
assert work_threads.lookup_result(root, "r-slow", "", "", "GitHub did not answer")
assert [x["number"] for x in work_threads._lookups(root)] == [6]               # the failure is there to be seen
os.unlink(os.path.join(root, "merge-lookups", "r-slow.json"))
# Already read by the runner while the work was concluded and reopened: the database refuses it.
listen("codex")
svc.ask({"id": BARE}, {"text": "Propose 16."}, "note-42", ["codex"])
no = max(a["no"] for a in store.pending("mc") if a["work"] == work)
entry = {"key": "r-crossed", "work": work, "asked": no, "who": "codex", "repo": "robertvanstedum/personal-ai-agents",
         "number": 16, "branch": "", "at": work_threads.time.time(), "failed": ""}
assert call(work_threads_api.conclude, "POST", {"id": "conclude-000012", "no": None, "yes": True, "words": "Done."},
            cid=BARE)[0] == 200
assert call(work_threads_api.reopen, "POST", {"id": "reopen-0000012", "reason": "again"}, cid=BARE)[0] == 200
work_threads._save_lookup(root, entry)                                          # as the runner still holds it
before = len(call(work_threads_api.read, cid=BARE)[1]["effects"])
assert work_threads.lookup_result(root, "r-crossed", "d" * 40, "feature-base", "")
assert len(call(work_threads_api.read, cid=BARE)[1]["effects"]) == before and not work_threads._lookups(root)
print("PASS 17 nothing from before a reopening is sent or proposed, and a late failure is still shown")

from jinja2 import Environment, FileSystemLoader
pages = Environment(loader=FileSystemLoader(str(Path(work_threads.__file__).parent / "templates")), autoescape=True)
everything = work_threads.listing()
shown = work_threads.browse(everything)
html = pages.get_template("guild_floor/_work_list_body.html").render(
    result=shown, filters={"q": "", "state": "", "since": "", "until": "", "agent": "", "waiting": ""}, qs={},
    url_for=lambda name, **kw: f"/x/{name}/{kw.get('cid', '')}")
assert BARE in html and "Everything else" in html and f"All · {len(everything)}" in html
assert work_threads.browse(everything, q="no-such-thing-anywhere")["rows"] == []
assert [w["ref"] for w in work_threads.browse(everything, q="no-such-thing-anywhere")["waiting"]] == [w["ref"] for w in everything if w["needs_owner"]]
print("PASS 13 the lead proposes a conclusion, the owner settles and reopens it, and all work is listed")

# Many threads read at once give what find and outcome give one by one, over one connection.
store, opened = work_threads.client(), []
plain = T.transaction
T.transaction = lambda dsn: opened.append(1) or plain(dsn)
stopped = store.open("owner", work_threads.key("batch"), "conversation", "c-batch-stopped", "Stopped", "Go.", "mc")["work"]
store.stop(stopped, "owner", work_threads.key("batch stop"))
ended = store.open("owner", work_threads.key("batch 2"), "conversation", "c-batch-concluded", "Concluded", "Go.", "mc")["work"]
store.conclude(ended, "owner", work_threads.key("batch end"), None, words="Done.")
keys = [w["source_key"] for w in store.works("owner", 200) if w["source_kind"] == "conversation"] + ["c-batch-none", "c-'batch\"\\"]
for actor in ("owner", "codex"):                                        # codex is not on every work: those are None, not a refusal
    single = {k: (lambda w: store.outcome(w, actor) if w else None)(store.find(actor, "conversation", k)) for k in keys}
    opened.clear()
    assert store.outcomes(actor, "conversation", keys + keys[:1]) == single and len(opened) == 1, actor
    assert single["c-batch-none"] is None and (single["c-batch-stopped"] is None) == (actor == "codex")
    if actor == "owner":
        assert {o["state"] for o in single.values() if o} == {"open", "concluded", "stopped"}, single
        assert any(o["reopened_no"] for o in single.values() if o)
opened.clear()
assert store.outcomes("owner", "conversation", []) == {} and not opened
try:
    store.outcomes("stranger", "conversation", keys)
    raise AssertionError("an actor this login may not act for was answered")
except Refused as exc:
    assert exc.code == "forbidden"
T.transaction = plain
print("PASS 18 many threads are read over one connection with the same outcomes")

asked_on_thread = [r for r in os.listdir(os.path.join(root, "requests")) if work_threads.is_thread_request(root, r)]
assert asked_on_thread and not work_threads.is_thread_request(root, "r-" + "0" * 24)
host._principal = lambda: "someone else"
assert call(work_threads_api.read)[0] == 403
print("PASS 6 the page reads what is new and adds the owner's note once; others are refused")
