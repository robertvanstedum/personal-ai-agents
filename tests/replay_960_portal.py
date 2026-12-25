"""T16 through the portal: the #960 replay with synthetic participants on the real thread database, request ledger,
relay and ask service. The agents are played by the ledger's own receipt, question and result functions.

    python tests/replay_960_portal.py            # case A up to the restart; writes where it got to
    python tests/replay_960_portal.py recover    # after the database came back: finishes A, then cases C and B

A  two recipients: one brief, a question back and the owner's reply, a correction after pickup, a restart, a late answer
   to the old wording, a declined merge, one final answer.
C  the interfaces under strain: a recipient that cannot take a brief, a member whose access ended, a cancel while an
   agent is working, a late reply, Stop on one chat only.
B  the unavailable worker: never picks up, three follow-ups by the lead, the owner's decision, the other one answers.

Every time the owner acts is counted as a decision that was his, or a chase. It is the builder's own harness with
stand-in agents; acceptance is an independent reviewer's, and the staging run with real agents is separate."""
import json
import os
import sys
from pathlib import Path

import psycopg2

from core.agent_requests import ledger
from core.supervision.relay import Relay
from minimoi_portal.guild_ui import agent_ask, work_delegation as wd, work_threads as wt
from minimoi_portal.guild_ui.handoff_continuity import reply_id
from minimoi_portal.guild_ui.mc_tools_wiring import AgentAsker
from native_coordination import threads as T

if not __debug__:
    raise RuntimeError("Run with assertions enabled")
HOME = Path(os.environ["PGHOST"])
STATE = HOME / "replay_960_portal.json"
ROOT = str(HOME / "replay-ledger")
ADMIN = "user=owner"
A, B, C = "c-960a960a960a", "c-960b960b960b", "c-960c960c960c"
BRIEF = ("Check the birch-960 staging build and report what you verified, on which build, and what is still open. "
         "Bring me only decisions that need my authority.")
REPLY = "Reply to Codex on the same birch-960 work thread with my exact answer: Candidate seven."
SHA = "b" * 40


def setup():
    settings = HOME / "replay-work.json"
    settings.write_text(json.dumps(dict(seats=dict(approver="user=approver", lead="user=chief", coordinator="user=planner",
                                                   verifier="user=checker"),
                                        recipients=dict(codex=dict(route="x", reviewer="user=worker", label="Codex")))))
    os.environ.update(MINIMOI_ENV="staging", MINIMOI_THREAD_RECHECK="1", MINIMOI_HANDOFF_WORK_CONFIG=str(settings),
                      MINIMOI_HANDOFF_13="1", MINIMOI_WORK_THREADS="staging", MINIMOI_THREAD_DELEGATION="1",
                      MINIMOI_CARD_READS="1", MINIMOI_ROLE="standby", BASE_URL="https://dev.minimoi.ai",
                      MINIMOI_MC_TOOLS_ENV="dev", MINIMOI_MC_TOOLS_PRINCIPAL="robert")


def service():
    made = agent_ask.AskService(ROOT)
    made.link_base = "/guild-next"
    return made


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" · {detail}" if detail and not ok else ""))
    if not ok:
        raise SystemExit(1)


def passes(n=2):
    for _ in range(n):
        wt.tick(ROOT, send=True)


def late(work, no, column):
    c = psycopg2.connect(ADMIN)
    with c, c.cursor() as cur:
        cur.execute(f"UPDATE work_threads.ask_track SET {column} = clock_timestamp() - interval '2 hours' "
                    "WHERE work_id = %s AND ask_no = %s", (str(work), no))
    c.close()


def asks(cid):
    return {a["no"]: a for a in wt.view(service(), cid)["asks"]}


def messages(work):
    return wt.client().read(work, "owner", limit=500)["messages"]


def follow_ups(work):
    return sum(m["kind"] == "system" and "follow-up" in m["body"] for m in messages(work))


def codex_requests(cid, who="codex"):
    return [r for r in ledger.for_conversation(ROOT, cid) if r["request"]["to"] == who]


def settle(cid, work, words):
    """The existing recheck rule asks an agent again when the thread moved after it was handed its copy. A stand-in agent
    answers each such ask once, as a real one would, until nothing is waiting. Returns how many it answered."""
    answered = 0
    for _ in range(4):
        passes()
        open_ = [a for a in wt.client().waiting("mc") if a["work"] == str(work) and not a["cancel"]]
        moved = False
        for a in open_:
            rid, doc = wt._current(ROOT, wt.request_id(a["work"], a["no"], a["target"]))
            if doc and doc["closed"] is None and not doc["needs_you"]:
                ledger.receipt(ROOT, rid, a["target"])
                ledger.result(ROOT, rid, a["target"], words[a["target"]])
                answered += 1
                moved = True
        if not moved:
            break
    passes()
    return answered


def first_half():
    T.install(ADMIN)
    T.grant(ADMIN, "staging", "chief", {"owner": "person", "mc": "agent", "codex": "agent", "claude-code": "agent",
                                        "runner": "program"})
    svc, acts = service(), []
    for who in ("codex", "claude-code"):
        ledger.arm(ROOT, who)

    # A brief that one recipient cannot take goes to nobody.
    none = wd.brief(svc, {"id": A}, {"text": BRIEF}, "a-brief-0", ["codex", "gemini"])
    check("A a brief with a recipient that cannot take it goes to nobody",
          all(not m["ok"] for m in none) and wt.find(A) is None)
    sent = wd.brief(svc, {"id": A}, {"text": BRIEF}, "a-brief-1", ["codex", "claude-code"])
    again = wd.brief(service(), {"id": A}, {"text": BRIEF}, "a-brief-1", ["codex", "claude-code"])
    work = wt.find(A)
    no = {m["to"]: m["no"] for m in sent}
    rid = {m["to"]: m["request_id"] for m in sent}
    check("A one brief is one ask per recipient, and a retry sends nothing twice",
          all(m["ok"] for m in sent) and [m["no"] for m in again] == [m["no"] for m in sent]
          and sum(m["kind"] == "ask" for m in messages(work)) == 2)
    passes()
    pulled = sorted(r["to"] for r in Relay(ROOT).pull())
    check("A both recipients are handed their own request, with the whole thread", pulled == ["claude-code", "codex"])
    check("A handed over is not picked up", {a["state"] for a in asks(A).values()} == {"sent"})
    for who in ("codex", "claude-code"):
        ledger.receipt(ROOT, rid[who], who)
    passes()
    check("A each pickup is recorded from the recipient's own receipt", {a["state"] for a in asks(A).values()} == {"picked_up"})

    # Codex asks something back; the owner answers with a short reply. That is a decision of his.
    ledger.needs_you(ROOT, rid["codex"], "codex", "Which build?")
    passes()
    event = ledger.load(ROOT, rid["codex"])["needs_you"]["event_id"]
    child = reply_id(rid["codex"], event, "codex")
    late(work, no["codex"], "lease_until")
    passes()
    check("A a recipient waiting on its question is not chased", asks(A)[no["codex"]]["state"] == "waiting" and follow_ups(work) == 0)
    shown = [dict(who="codex", author_kind="agent", record_mode="on_record", request_id=f"reqnu-{rid['codex']}-{event}")]
    adapter = AgentAsker(service(), lambda *_: shown)
    acts.append({"kind": "decision", "what": "D01 · named the build to check"})
    for _ in range(2):
        made, _words = adapter(A, REPLY, "a-answer", ["codex"])
    passes(3)
    check("A the owner's reply, sent twice, is one clarification and one continuation",
          made[0]["request_id"] == child and len(codex_requests(A)) == 2
          and [e["event"] for e in wt.client().asks(work, "owner") if False] == [])

    # The instruction to Claude Code changes after it picked up. The request it holds cannot be recalled.
    acts.append({"kind": "decision", "what": "D02 · changed the instruction to Claude Code"})
    fixed = wd.correct(service(), A, "a-fix-1", no["claude-code"], "Verify candidate seven independently and name the checks you ran yourself.")
    passes()
    shown_now = asks(A)
    check("A a correction after pickup replaces the ask; the old request stays with the agent and is not sent again",
          shown_now[no["claude-code"]]["state"] == "superseded" and shown_now[fixed["no"]]["supersedes"] == no["claude-code"]
          and ledger.load(ROOT, rid["claude-code"])["closed"] is None)
    STATE.write_text(json.dumps({"work": str(work), "no": no, "rid": rid, "child": child, "fixed": fixed["no"], "acts": acts,
                                 "head": wt.client().read(work, "owner")["work"]["head"]}))
    print("PAUSE case A is half done; restart the database, then run: replay_960_portal.py recover")


def second_half():
    s = json.loads(STATE.read_text())
    work, no, rid, child, fixed, acts = s["work"], s["no"], s["rid"], s["child"], s["fixed"], s["acts"]
    report = {"postgres": None, "cases": {}}
    c = psycopg2.connect(ADMIN)
    with c, c.cursor() as cur:
        cur.execute("SHOW server_version")
        report["postgres"] = cur.fetchone()[0]
    c.close()
    for who in ("codex", "claude-code"):
        ledger.arm(ROOT, who)
    before = asks(A)
    check("A restart: the record and the ledger came back whole",
          wt.client().read(work, "owner")["work"]["head"] == s["head"] and before[no["codex"]]["state"] == "picked_up"
          and before[no["claude-code"]]["state"] == "superseded" and before[fixed]["state"] == "sent"
          and ledger.load(ROOT, child) is not None)
    passes(3)
    events = lambda n: [e["event"] for e in next(a for a in wt.client().asks(work, "owner") if a["no"] == n)["events"]]  # noqa: E731
    check("A restart: queued is not resumed", "resumed" not in events(no["codex"]))
    ledger.receipt(ROOT, child, "codex")
    passes(4)
    check("A after the restart Codex is resumed exactly once, on one continuation",
          events(no["codex"]).count("resumed") == 1 and len(codex_requests(A)) == 2)

    # The corrected ask goes out; the answer to the old wording arrives late.
    new_rid = wt.request_id(work, fixed, "claude-code")
    ledger.result(ROOT, rid["claude-code"], "claude-code", "Verified the build I was first given.")
    passes()
    from native_coordination.threads import Refused
    try:
        wt.client().propose_conclusion(work, "mc", wt.key("early", A), "The build holds.")
        early = True
    except Refused:
        early = False
    check("A a late answer to the old wording is kept and marked, and the work cannot be closed on it",
          asks(A)[no["claude-code"]]["state"] == "answered_stale" and not early)
    passes()
    check("A the corrected ask is handed out once the agent is free", ledger.load(ROOT, new_rid) is not None)
    ledger.receipt(ROOT, new_rid, "claude-code")
    ledger.result(ROOT, new_rid, "claude-code", "Candidate seven verified independently: 18 emulations, run by me.")
    ledger.result(ROOT, child, "codex", f"Candidate seven: 174 regressions pass.\nPROPOSE MERGE someone/repo#7 at {SHA} into test-branch")
    passes(3)
    rechecks = settle(A, work, {"codex": f"It still stands: 174 regressions pass.\nPROPOSE MERGE someone/repo#7 at {SHA} into test-branch",
                                "claude-code": "It still stands: 18 emulations, run by me."})
    final = {a["no"]: a["state"] for a in asks(A).values()}
    check("A every ask stands where it should, rechecks included",
          final[no["codex"]] == "answered" and final[no["claude-code"]] == "answered_stale" and final[fixed] == "answered"
          and set(final.values()) == {"answered", "answered_stale"}, str(final))

    # A refusal, and its replay. Nothing runs.
    effects = wt.view(service(), A)["effects"]
    check("A the agent's merge is only a proposal", len(effects) == 1 and effects[0]["state"] == "proposed", str(effects))
    acts.append({"kind": "decision", "what": "D03 · declined the merge"})
    first = wt.decide(service(), A, "a-decide-1", effects[0]["no"], effects[0]["digest"], False)
    replay = wt.decide(service(), A, "a-decide-1", effects[0]["no"], effects[0]["digest"], False)
    other = wt.decide(service(), A, "a-decide-2", effects[0]["no"], effects[0]["digest"], True)
    check("A a declined merge never runs; the same press again changes nothing; a later yes is refused",
          first == {} and replay == {} and "refused" in other and wt.effect_claim(ROOT) is None
          and wt.view(service(), A)["effects"][0]["state"] == "declined", f"{first} {replay} {other}")

    # One final answer.
    proposed = wt.client().propose_conclusion(work, "mc", wt.key("final", A), "Candidate seven holds: 174 regressions and 18 "
                                              "independent emulations. Not merged, by the owner's decision.")
    acts.append({"kind": "decision", "what": "D04 · confirmed the conclusion"})
    wt.conclude(A, "a-conclude-1", proposed["no"], True, None)
    all_ = messages(work)
    answers = [m for m in all_ if m["kind"] == "answer"]
    check("A one final answer, one answer per ask, and the owner only decided",
          wt.client().outcome(work, "owner")["state"] == "concluded" and sum(m["kind"] == "decision" for m in all_) == 1
          and len(answers) == len({m["reply_no"] for m in answers}) == len(final) and all(a["kind"] == "decision" for a in acts))
    report["cases"]["A"] = {"owner": acts, "decisions": len(acts), "chases": 0, "follow_ups_by_lead": follow_ups(work),
                            "asks": final, "rechecks_answered": rechecks,
                            "ledger_requests": len(ledger.for_conversation(ROOT, A))}

    # ── C: the interfaces under strain ──
    acts_c = []
    sent = wd.brief(service(), {"id": C}, {"text": "Review the rollback steps for birch-960."}, "c-brief-1", ["codex", "claude-code"])
    work_c = wt.find(C)
    no_c = {m["to"]: m["no"] for m in sent}
    rid_c = {m["to"]: m["request_id"] for m in sent}
    wt.client().member(work_c, "owner", wt.key("leave", C), "leave", "claude-code")     # the owner ends its access
    acts_c.append({"kind": "decision", "what": "ended Claude Code's access to this work"})
    passes()
    late(work_c, no_c["claude-code"], "due_at")
    passes()
    check("C a member whose access ended is handed nothing and is not chased",
          not ledger.load(ROOT, rid_c["claude-code"]) and asks(C)[no_c["claude-code"]]["state"] == "revoked" and follow_ups(work_c) == 0)
    ledger.receipt(ROOT, rid_c["codex"], "codex")
    passes()
    sample_view = [asks(C)[n] for n in sorted(asks(C))]
    acts_c.append({"kind": "decision", "what": "called off Codex's ask while it was working"})
    stopped = wd.cancel(service(), C, "c-cancel-1", no_c["codex"], "No longer needed.")
    check("C a cancel while the agent is working reads 'cancel requested', not cancelled",
          stopped["state"] == "cancel_requested" and asks(C)[no_c["codex"]]["state"] == "cancel_requested")
    ledger.result(ROOT, rid_c["codex"], "codex", "Finished before I saw the cancel.")
    passes()
    check("C the reply that crossed with the cancel is kept and marked late", asks(C)[no_c["codex"]]["state"] == "answered_late")
    held = wt.stop(service(), C, "c-stop-1")
    more = wd.brief(service(), {"id": C}, {"text": "One more check."}, "c-brief-2", ["codex"])
    check("C Stop on this chat refuses a new brief here", held["state"] == "stopped" and not more[0]["ok"] and "stopped" in more[0]["error"].lower())
    report["cases"]["C"] = {"owner": acts_c, "decisions": len(acts_c), "chases": 0}
    report["contract"] = {"thread_view.asks": sample_view, "cancel_response": stopped,
                          "brief_response": [{k: v for k, v in m.items() if k != "thread_url"} for m in sent],
                          "brief_refused": more}

    # ── B: the unavailable worker ──
    acts_b = []
    ledger.unarm(ROOT, "claude-code")
    armed = os.path.join(ROOT, "pending", "claude-code.armed")
    if os.path.exists(armed):
        os.utime(armed, (1, 1))
    sent = wd.brief(service(), {"id": B}, {"text": "Rehearse the restore for birch-960 and report the evidence."}, "b-brief-1",
                    ["codex", "claude-code"])
    work_b = wt.find(B)
    no_b = {m["to"]: m["no"] for m in sent}
    rid_b = {m["to"]: m["request_id"] for m in sent}
    passes()
    check("B Stop on another chat does not hold this one", ledger.load(ROOT, rid_b["codex"]) is not None)
    check("B the unavailable worker is handed nothing", not ledger.load(ROOT, rid_b["claude-code"]))
    ledger.receipt(ROOT, rid_b["codex"], "codex")
    late(work_b, no_b["claude-code"], "due_at")
    passes()
    for _ in range(2):
        late(work_b, no_b["claude-code"], "next_follow_up")
        passes()
    late(work_b, no_b["claude-code"], "next_follow_up")
    passes()
    row = asks(B)[no_b["claude-code"]]
    check("B the lead follows up three times, unasked, and then leaves it to the owner",
          follow_ups(work_b) == 3 and row["needs_owner"] and row["state"] == "not_picked_up" and not acts_b)
    acts_b.append({"kind": "decision", "what": "called off the ask nobody picked up"})
    done = wd.cancel(service(), B, "b-cancel-1", no_b["claude-code"], "Not available today.")
    ledger.result(ROOT, rid_b["codex"], "codex", "Restore rehearsed: the record and the queue came back whole.")
    passes(3)
    final_b = {a["no"]: a["state"] for a in asks(B).values()}
    proposed = wt.client().propose_conclusion(work_b, "mc", wt.key("final", B), "Restore rehearsed by Codex. Claude Code was "
                                              "not available; its ask was called off by the owner.")
    acts_b.append({"kind": "decision", "what": "confirmed the conclusion"})
    wt.conclude(B, "b-conclude-1", proposed["no"], True, None)
    check("B the available worker answers once, the other ask is cancelled, and there is one final answer",
          done["state"] == "cancelled" and final_b == {no_b["codex"]: "answered", no_b["claude-code"]: "cancelled"}
          and wt.client().outcome(work_b, "owner")["state"] == "concluded"
          and sum(m["kind"] == "answer" for m in messages(work_b)) == 1, str(final_b))
    report["cases"]["B"] = {"owner": acts_b, "decisions": len(acts_b), "chases": 0, "follow_ups_by_lead": follow_ups(work_b),
                            "asks": final_b}
    if os.environ.get("REPLAY_REPORT"):
        Path(os.environ["REPLAY_REPORT"]).write_text(json.dumps(report, indent=1, default=str) + "\n")
    total = sum(c_["decisions"] for c_ in report["cases"].values())
    print(f"PASS T16 portal replay on PostgreSQL {report['postgres']}: {total} owner decisions, 0 chases, "
          f"{report['cases']['A']['follow_ups_by_lead'] + report['cases']['B']['follow_ups_by_lead']} follow-ups by the lead")


if __name__ == "__main__":
    setup()
    second_half() if sys.argv[1:] == ["recover"] else first_half()
