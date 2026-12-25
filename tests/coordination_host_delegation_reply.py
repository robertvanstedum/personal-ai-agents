"""MiniMoi 1.3 B16 through the portal's own question-and-reply route: an agent asks something back, the owner's short
reply continues it, and the agent is resumed once: after a lost acknowledgement, a duplicate reply and a restart.
Real thread database, request ledger, relay and ask service. The Mac agent is played by the ledger's own functions."""
import json
import os
import tempfile
from pathlib import Path

import psycopg2

from core.agent_requests import ledger
from core.supervision.relay import Relay
from minimoi_portal.guild_ui import agent_ask, work_delegation, work_threads as wt
from minimoi_portal.guild_ui.handoff_continuity import reply_id
from minimoi_portal.guild_ui.mc_tools_wiring import AgentAsker
from native_coordination import threads as T

if not __debug__:
    raise RuntimeError("Run with assertions enabled")
admin = "user=owner"
T.install(admin)
T.grant(admin, "staging", "chief", {"owner": "person", "mc": "agent", "codex": "agent", "claude-code": "agent"})
tmp = Path(tempfile.mkdtemp())
root = str(tmp / "ledger")
settings = tmp / "work.json"
settings.write_text(json.dumps(dict(seats=dict(approver="user=approver", lead="user=chief", coordinator="user=planner",
                                               verifier="user=checker"),
                                    recipients=dict(codex=dict(route="x", reviewer="user=worker", label="Codex")))))
os.environ.update(MINIMOI_ENV="staging", MINIMOI_THREAD_RECHECK="1", MINIMOI_HANDOFF_WORK_CONFIG=str(settings),
                  MINIMOI_HANDOFF_13="1", MINIMOI_WORK_THREADS="staging", MINIMOI_THREAD_DELEGATION="1",
                  MINIMOI_CARD_READS="1", MINIMOI_ROLE="standby", BASE_URL="https://dev.minimoi.ai",
                  MINIMOI_MC_TOOLS_ENV="dev", MINIMOI_MC_TOOLS_PRINCIPAL="robert")
CID = "c-5e5e5e5e5e5e"
ORIGINAL = "Which environment is the birch-673 fixture for?"
REPLY = "Reply to Codex on the same birch-673 work thread with my exact answer: Staging only."


def restarted():
    """A portal that restarted: a new service and new connections. Nothing is carried over but the files and the record."""
    made = agent_ask.AskService(root)
    made.link_base = "/guild-next"
    return made


def late(no, column):
    c = psycopg2.connect(admin)
    with c, c.cursor() as cur:
        cur.execute(f"UPDATE work_threads.ask_track SET {column} = clock_timestamp() - interval '2 hours' WHERE ask_no = %s", (no,))
    c.close()


def ask_row():
    return next(a for a in wt.view(restarted(), CID)["asks"] if a["no"] == ASK)


def events():
    return [e["event"] for e in next(a for a in wt.client().asks(WORK, "owner") if a["no"] == ASK)["events"]]


def follow_ups():
    return sum(m["kind"] == "system" and "follow-up" in m["body"] for m in wt.client().read(WORK, "owner", limit=500)["messages"])


svc = restarted()
ledger.arm(root, "codex")
rid = svc.ask({"id": CID}, {"text": ORIGINAL}, "birch-owner", ["codex"])[0]["request_id"]
wt.tick(root, send=True)
assert [r["request_id"] for r in Relay(root).pull()] == [rid]
WORK = wt.find(CID)
ASK = next(a["no"] for a in wt.client().pending("mc") if a["work"] == str(WORK))
ledger.receipt(root, rid, "codex")
wt.tick(root, send=True)
assert ask_row()["state"] == "picked_up"

# 1. The agent asks something back. The ask waits on it, and a waiting agent is never chased.
ledger.needs_you(root, rid, "codex", "Which environment?")
for _ in range(2):
    wt.tick(root, send=True)
event = ledger.load(root, rid)["needs_you"]["event_id"]
child = reply_id(rid, event, "codex")
notes = [m for m in wt.client().read(WORK, "owner")["messages"] if m["kind"] == "note" and m["author"] == "codex"]
assert len(notes) == 1 and notes[0]["reply_no"] == ASK and notes[0]["body"].endswith("Which environment?")
row = ask_row()
assert row["state"] == "waiting" and row["words"] == "asked for something first"
late(ASK, "lease_until"), late(ASK, "due_at")
for _ in range(2):
    wt.tick(root, send=True)
assert follow_ups() == 0 and ask_row()["state"] == "waiting" and not ledger.load(root, child)
print("PASS 1 a question back is the ask's own waiting state, kept once, and a waiting agent is not chased")

# 2. Add note is context only. It never resumes work.
wt.add_note(restarted(), CID, "Staging only, I think. Context for whoever reads this.", "page-note-0001")
for _ in range(2):
    wt.tick(root, send=True)
assert ask_row()["state"] == "waiting" and "clarified" not in events() and not ledger.load(root, child)
print("PASS 2 a note added to the thread does not answer the question and resumes nothing")

# 3. The owner's reply continues the one displayed question. Sent twice, it is one clarification and one continuation.
shown = [dict(who="codex", author_kind="agent", record_mode="on_record", request_id=f"reqnu-{rid}-{event}")]
adapter = AgentAsker(restarted(), lambda *_: shown)
assert adapter.admit(CID, "birch-answer", REPLY, ["codex"])[0] == REPLY
for _ in range(2):
    made, _words = adapter(CID, REPLY, "birch-answer", ["codex"])
    assert made[0]["request_id"] == child
assert events().count("clarified") == 1 and ask_row()["state"] == "picked_up"
for _ in range(3):
    wt.tick(root, send=True)
assert not adapter.admit(CID, "birch-answer-2", REPLY, ["codex"])[0]           # a second reply to the same question: refused
assert ledger.load(root, child) and ledger.read_attachment(root, child).count(REPLY) == 1
assert len([r for r in ledger.for_conversation(root, CID) if r["request"]["to"] == "codex"]) == 2      # the ask and one continuation
assert "resumed" not in events()                                             # queued is not received
print("PASS 3 a duplicate reply is one clarification and one continuation; queued is not yet resumed")

# 4. The acknowledgement is lost and the portal restarts. Nothing is resumed until the agent has the continuation, and
#    then it is resumed once, however many passes follow.
assert any(r["request_id"] == child for r in Relay(root).pull())
for _ in range(3):
    wt.tick(root, send=True)                                                 # no receipt came back
assert "resumed" not in events()
late(ASK, "lease_until")                                                     # long enough to count as gone quiet
wt.tick(root, send=True)
assert follow_ups() == 1 and ask_row()["attempt"] == 2 and "resumed" not in events()
svc = restarted()
ledger.arm(root, "codex")
ledger.receipt(root, child, "codex")                                         # it is back and has the continuation
for _ in range(4):
    wt.tick(root, send=True)
assert events().count("resumed") == 1 and ask_row()["state"] == "picked_up" and ask_row()["attempt"] == 2
assert len([r for r in ledger.for_conversation(root, CID) if r["request"]["to"] == "codex"]) == 2      # never a second continuation
print("PASS 4 after a lost acknowledgement and a restart the agent is resumed exactly once")

# 5. One final answer.
ledger.result(root, child, "codex", "Staging.")
for _ in range(3):
    wt.tick(root, send=True)
messages = wt.client().read(WORK, "owner", limit=500)["messages"]
answers = [m for m in messages if m["kind"] == "answer"]
assert len(answers) == 1 and answers[0]["reply_no"] == ASK and answers[0]["body"] == "Staging."
assert ask_row()["state"] == "answered" and events().count("resumed") == 1
assert not [a for a in wt.client().waiting("mc") if a["work"] == str(WORK)]
print("PASS 5 one answer on the thread, and the ask is answered")

# 6. With the switch off the same route keeps its notes the earlier way and writes no tracking.
os.environ.pop("MINIMOI_THREAD_DELEGATION")
OFF = "c-6f6f6f6f6f6f"
rid2 = svc.ask({"id": OFF}, {"text": "Which host is the maple-21 fixture for?"}, "maple-owner", ["codex"])[0]["request_id"]
wt.tick(root, send=True)
ledger.receipt(root, rid2, "codex")
ledger.needs_you(root, rid2, "codex", "Which host?")
for _ in range(2):
    wt.tick(root, send=True)
work2 = wt.find(OFF)
kept = [m for m in wt.client().read(work2, "owner")["messages"] if m["kind"] == "note" and m["author"] == "codex"]
assert len(kept) == 1 and kept[0]["reply_no"] is None and "asks" not in wt.view(svc, OFF)
c = psycopg2.connect(admin)
with c, c.cursor() as cur:
    cur.execute("SELECT count(*) FROM work_threads.ask_track WHERE work_id = %s", (str(work2),))
    assert cur.fetchone()[0] == 0
c.close()
print("PASS 6 with the switch off the question is kept the earlier way and nothing is tracked")
print("PASS question and reply through the portal")
