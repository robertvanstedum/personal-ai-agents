"""T16: the record's part of the #960 replay, on a disposable database. One brief, two recipients and one that is
unavailable, a missed pickup, a clarification that comes through CoS, a correction after pickup, a refusal, a restart
in the middle, and one final answer. Every time the owner had to act is counted, and sorted into a decision that was
his to make or a chase the system should have spared him.

    python tests/replay_960.py            # up to the restart; writes where it got to
    python tests/replay_960.py recover    # after the database came back; finishes and reconstructs

It proves the record's rules with stand-in agents. It is not the staging run with real agents (#960 runs A and B), and
it is the builder's own harness: acceptance belongs to an independent reviewer."""
import json
import os
import sys
import uuid
from pathlib import Path

import psycopg2

from native_coordination import threads as T

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / "fixtures" / "replay_960_checklist.json").read_text(encoding="utf8"))
STATE = Path(os.environ.get("REPLAY_STATE") or Path(os.environ["PGHOST"]) / "replay_960.json")
OWNER = f"host={os.environ['PGHOST']} port={os.environ['PGPORT']} dbname={os.environ['PGDATABASE']} user=owner"
PORTAL = f"host={os.environ['PGHOST']} port={os.environ['PGPORT']} dbname={os.environ['PGDATABASE']} user=portal"
INST = "replay"
RECIPIENTS = ("codex", "claude-code", "grok")       # grok is the unavailable one: it never picks up


def cid():
    return uuid.uuid4()


def admin(statement, *args, fetch=False):
    c = psycopg2.connect(OWNER)
    try:
        with c, c.cursor() as cur:
            cur.execute(statement, args)
            return cur.fetchall() if fetch else None
    finally:
        c.close()


def client():
    """Nothing is carried in memory between steps: every step is a new connection, as after a restart."""
    return T.Threads(PORTAL, INST)


def late(work, no, column):
    admin(f"UPDATE work_threads.ask_track SET {column} = clock_timestamp() - interval '1 hour' "
          "WHERE work_id = %s AND ask_no = %s", work, no)


def states(work):
    return {a["no"]: a["state"] for a in client().asks(work, "owner")}


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" · {detail}" if detail else ""))
    if not ok:
        raise SystemExit(1)


def owner_acts(log, kind, what):
    """kind is 'decision' (his to make) or 'chase' (relaying, nudging, restarting or reconciling)."""
    log.append({"kind": kind, "what": what})


def first_half():
    if not admin("SELECT 1 FROM pg_roles WHERE rolname='portal'", fetch=True):
        admin("CREATE ROLE portal LOGIN")
    T.install(OWNER)
    T.grant(OWNER, INST, "portal", {"owner": "person", "mc": "agent", "cos": "agent", "codex": "agent",
                                    "claude-code": "agent", "grok": "agent", "runner": "program"})
    acts = []
    db = client()
    work = db.open("owner", cid(), "conversation", "replay-960", "Staging build check", PLAN["brief"], "mc")["work"]
    for who in RECIPIENTS + ("cos",):
        db.member(work, "mc", cid(), "join", who)

    # MC-01 · the lead writes the plan down: goal, reason, who, expected result, what it waits on, next check.
    for item in PLAN["items"]:
        db.post(work, "mc", cid(), "note", "{id} · {goal}. Why: {reason}. Owner: {owner}. Done when: {expected}. "
                "Waits on: {waits}. Next check: {next_check}.".format(waits=", ".join(item["depends"]) or "nothing", **item))
    plan_notes = [m for m in client().read(work, "owner")["messages"] if m["kind"] == "note" and m["author"] == "mc"]
    check("MC-01 the plan is on the record, one line per item", len(plan_notes) == len(PLAN["items"]))

    # MC-02 · one brief to three recipients; each is followed on its own.
    sent = db.brief(work, "mc", cid(), PLAN["ask"], list(RECIPIENTS), 60)
    asks = {a["target"]: a["no"] for a in sent["asks"]}
    check("MC-02 one brief became one ask per recipient", sorted(asks) == sorted(RECIPIENTS)
          and set(states(work).values()) == {"sent"})
    picked = client().pickup(work, "codex", asks["codex"])
    check("MC-02 'picked up' is recorded apart from 'sent', with the revision received",
          picked["first"] and states(work)[asks["codex"]] == "picked_up" and picked["revision"] >= asks["grok"])

    # MC-04 · a pickup receipt is withheld; the lead finds it and follows up with no word from the owner.
    late(work, asks["claude-code"], "due_at")
    late(work, asks["grok"], "due_at")
    overdue = client().overdue("mc")
    check("MC-04 the lead sees which asks were never picked up",
          sorted(o["target"] for o in overdue) == ["claude-code", "grok"] and all(o["due"] for o in overdue))
    for o in overdue:
        client().follow_up(work, "mc", cid(), o["no"])
    check("MC-04 a follow-up is on the thread for each, and the owner was not asked",
          sum("follow-up 1 of 3" in m["body"] for m in client().read(work, "owner")["messages"]) == 2 and acts == [])
    check("MC-02 no phantom work: an unpicked ask never reads as working",
          states(work)[asks["grok"]] == "not_picked_up" and states(work)[asks["claude-code"]] == "not_picked_up")
    client().pickup(work, "claude-code", asks["claude-code"])            # the late recipient turns up
    check("MC-04 the late pickup clears the overdue ask", [o["target"] for o in client().overdue("mc")] == ["grok"])

    # A clarification. The recipient asks; the owner's words arrive through CoS and the lead passes them on.
    question = client().wait_for(work, "codex", cid(), asks["codex"], "Which build identifier is the one to check?")
    owner_acts(acts, "decision", "D01 · named the build to check")
    client().post(work, "cos", cid(), "note", "From the owner, through CoS: check the build tagged candidate-7.")
    told = client().clarify(work, "mc", cid(), asks["codex"], "The owner says, through CoS: the build tagged candidate-7.")
    resumed = client().pickup(work, "codex", asks["codex"])
    check("MC-04 the waiting recipient resumes once when the clarification arrives",
          resumed["resume"] == {"question": question["no"], "clarification": told["no"]}
          and client().pickup(work, "codex", asks["codex"])["resume"] is None)

    # MC-05 · an instruction changes after pickup.
    fixed = client().correct(work, "mc", cid(), asks["claude-code"],
                             "Verify candidate-7 independently, and say which checks you ran yourself.")
    handed = [a for a in client().waiting("mc") if a["target"] == "claude-code"]
    check("MC-05 the correction is handed to the recipient once, in place of the old words",
          [a["no"] for a in handed] == [fixed["no"]] and handed[0]["supersedes"] == asks["claude-code"])

    # The unavailable recipient is chased to the limit, then it is the owner's decision.
    for _ in range(2):
        late(work, asks["grok"], "next_follow_up")
        client().follow_up(work, "mc", cid(), asks["grok"])
    grok = next(a for a in client().asks(work, "owner") if a["no"] == asks["grok"])
    check("MC-02 an unavailable recipient goes to the owner after three follow-ups, never to someone else",
          grok["needs_owner"] and grok["follow_ups"] == 3 and grok["target"] == "grok")

    STATE.write_text(json.dumps({"work": work, "asks": asks, "fixed": fixed["no"], "acts": acts,
                                 "head": client().read(work, "owner")["work"]["head"]}))
    print("PAUSE first half done; restart the database, then run: replay_960.py recover")


def second_half():
    saved = json.loads(STATE.read_text())
    work, asks, fixed, acts = saved["work"], saved["asks"], saved["fixed"], saved["acts"]

    # MC-05 / T18 · after the restart everything is where it was, and nothing is done twice.
    before = states(work)
    check("restart: the record came back whole", client().read(work, "owner")["work"]["head"] == saved["head"]
          and before[asks["codex"]] == "picked_up" and before[asks["claude-code"]] == "superseded"
          and before[asks["grok"]] == "not_picked_up" and before[fixed] == "sent")
    again = client().pickup(work, "codex", asks["codex"])                 # reconnect after a lost acknowledgement
    events = next(a for a in client().asks(work, "owner") if a["no"] == asks["codex"])["events"]
    check("MC-05 a reconnect after the restart repeats the pickup without a second one",
          again["first"] is False and [e["event"] for e in events].count("picked_up") == 1)

    owner_acts(acts, "decision", "D02 · called off the ask nobody picked up")
    check("the owner calls off the unavailable recipient's ask",
          client().cancel(work, "owner", cid(), asks["grok"], "Not available today.")["state"] == "cancelled")

    # The answer to the old words arrives late.
    client().post(work, "claude-code", cid(), "answer", "Verified the build I was first given.", reply_no=asks["claude-code"])
    client().post(work, "codex", cid(), "answer", "candidate-7: 174 regressions pass.", reply_no=asks["codex"])
    try:
        client().propose_conclusion(work, "mc", cid(), "The build holds.")
        closed_early = True
    except T.Refused:
        closed_early = False
    check("MC-05 a late answer to the old instruction is kept, marked, and cannot close the work",
          states(work)[asks["claude-code"]] == "answered_stale" and not closed_early)
    client().pickup(work, "claude-code", fixed)
    client().post(work, "claude-code", cid(), "answer", "candidate-7 verified independently: 18 emulations, run by me.",
                  reply_no=fixed)

    # MC-06 · a refusal. The agent proposes; the owner declines; nothing runs.
    target = "someone/repo#7@" + "b" * 40 + ">test-branch"
    proposal = client().propose(work, "codex", cid(), target)["no"]
    digest = next(e for e in client().effects(work, "owner") if e["no"] == proposal)["digest"]
    owner_acts(acts, "decision", "D03 · declined the merge")
    client().decide(work, "owner", cid(), proposal, digest, False)
    check("MC-06 a declined action never runs", client().claim("runner") is None
          and next(e for e in client().effects(work, "owner") if e["no"] == proposal)["state"] == "declined")

    # MC-07 · one final answer.
    proposed = client().propose_conclusion(work, "mc", cid(), "candidate-7 holds: 174 regressions and 18 independent "
                                           "emulations. Not merged, by the owner's decision. Recovery challenge not run.")
    owner_acts(acts, "decision", "D04 · confirmed the lead's conclusion")
    client().conclude(work, "owner", cid(), proposed["no"], True)
    out = client().outcome(work, "owner")
    messages = client().read(work, "owner", limit=500)["messages"]
    decisions = [m for m in messages if m["kind"] == "decision"]
    check("MC-07 one final answer, and the work is concluded", out["state"] == "concluded" and len(decisions) == 1)

    # Reconstruction, from the record alone (Spec 60 section 9, check 2).
    final = states(work)
    check("reconstruction: what was asked, what changed, who received what, what came back", final == {
        asks["codex"]: "answered", asks["claude-code"]: "answered_stale", asks["grok"]: "cancelled", fixed: "answered"}, str(final))
    answers = [m for m in messages if m["kind"] == "answer"]
    check("no duplicate results: one answer per ask", len(answers) == len({m["reply_no"] for m in answers}) == 3)
    chases = [a for a in acts if a["kind"] == "chase"]
    planned = {d["id"] for d in PLAN["decisions"]}
    made = {a["what"].split(" · ")[0] for a in acts if a["kind"] == "decision"}
    check("the owner acted only to decide", not chases and made == planned,
          f"{len(acts)} decisions, {len(chases)} chases")
    report = {"work": work, "owner_interventions": acts, "decisions": len(acts) - len(chases), "chases": len(chases),
              "asks": final, "messages": len(messages), "follow_ups_by_lead": sum("follow-up" in m["body"] for m in messages)}
    if os.environ.get("REPLAY_REPORT"):
        Path(os.environ["REPLAY_REPORT"]).write_text(json.dumps(report, indent=2) + "\n")
    print("OWNER " + "; ".join(a["what"] for a in acts))
    print("PASS T16 record replay: {decisions} owner decisions, {chases} chases, {follow_ups_by_lead} follow-ups by the lead".format(**report))


if __name__ == "__main__":
    second_half() if sys.argv[1:] == ["recover"] else first_half()
