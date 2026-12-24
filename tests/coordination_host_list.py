"""Ticket 959, annex 60A R3/R6 on the real thread database: list_page_v1 at volume. Empty database, test roles installed."""
import datetime
import time
import uuid

from native_coordination import threads as T
from native_coordination.threads import Refused

if not __debug__:
    raise RuntimeError("Run with assertions enabled")
admin = "user=owner"
T.install(admin)
T.grant(admin, "staging", "chief", {"owner": "person", "mc": "agent", "claude-code": "agent", "codex": "agent", "grok": "agent"})
store = T.Threads("user=chief", "staging")
N = 260
made = []
for i in range(N):
    opened = store.open("owner", uuid.uuid4(), "conversation", f"c-{i:012x}", f"Thread number {i}", f"Opening words {i}", "mc")
    made.append(opened["work"])
    if i % 3 == 0 or i < 5:
        store.member(opened["work"], "owner", uuid.uuid4(), "join", "codex")
    if i % 5 == 0:
        store.member(opened["work"], "owner", uuid.uuid4(), "join", "grok")
    store.post(opened["work"], "codex" if i % 3 == 0 else "mc", uuid.uuid4(), "note", f"Progress on item {i}")
# one unusual phrase in the middle of one thread's messages, and a percent sign in another
store.post(made[100], "mc", uuid.uuid4(), "note", "The quokka migration plan is agreed")
store.post(made[101], "mc", uuid.uuid4(), "note", "Cost is 100% of budget_left")
for w in made[:5]:                                     # five threads wait for the owner: the lead proposes a conclusion
    asked = store.post(w, "mc", uuid.uuid4(), "ask", "Is it ready?", target="codex")
    store.post(w, "codex", uuid.uuid4(), "answer", "Yes.", reply_no=asked["no"])
    store.propose_conclusion(w, "mc", uuid.uuid4(), "Agreed to ship.")
store.stop(made[200], "owner", uuid.uuid4())

page = lambda **kw: store.works_page("owner", **kw)
first = page()
assert first["counts"] == {"all": N, "waiting": 5, "for_lead": 0, "open": N - 1, "stopped": 1, "concluded": 0}, first["counts"]
assert len(first["waiting"]) == 5 and all(w["needs_owner"] and w["pending"] == 1 for w in first["waiting"])
assert len(first["rows"]) == 50 and first["matched"] == N - 5

seen = []                                              # every thread beyond the old limit of 200 is reachable, once
for off in range(0, first["matched"], 50):
    seen += [w["work"] for w in page(offset=off)["rows"]]
assert len(seen) == N - 5 == len(set(seen)) and set(seen) == set(str(w) for w in made[5:])
assert [w["work"] for w in page(offset=250)["rows"]] == seen[250:]

assert [w["ref"] for w in page(q="quokka")["rows"]] == [x["ref"] for x in page(q="QUOKKA")["rows"]] and page(q="quokka")["matched"] == 1
assert page(q="quokka")["rows"][0]["work"] == str(made[100])                    # found by message text
assert page(q="100%")["matched"] == 1 and page(q="budget_left")["matched"] == 1 and page(q="%")["matched"] == 1   # no wildcards
assert page(q="_")["matched"] == 1                                              # a bare underscore is literal too
assert page(q="Thread number 77")["matched"] == 1
label = first["rows"][0]["ref"]
assert [w["ref"] for w in page(q=label.lower())["rows"]] == [label]
assert len(page(q="no such words anywhere")["waiting"]) == 5                    # filters never hide what waits
assert page(state="stopped")["matched"] == 1 and len(page(state="stopped")["waiting"]) == 5
assert page(waiting=True)["rows"] == [] and len(page(waiting=True)["waiting"]) == 5
today = datetime.date.today()
assert page(since=today)["matched"] == N - 5 and page(since=today + datetime.timedelta(days=1))["matched"] == 0
assert page(until=today - datetime.timedelta(days=1))["matched"] == 0

codex = page(agent="codex")                           # threads where Codex is a member: every third, minus the waiting ones
assert codex["matched"] == len([i for i in range(5, N) if i % 3 == 0])
assert all("codex" in w["agents"] for w in codex["rows"])
assert page(agent="grok")["matched"] == len([i for i in range(5, N) if i % 5 == 0])
assert page(agent="codex")["matched"] > page(agent="codex", q="Thread number 3")["matched"] >= 0

def find(work):
    for off in range(0, N, 50):
        for w in page(offset=off)["rows"]:
            if w["work"] == str(work):
                return w
    raise AssertionError("not listed")


row = find(made[5])      # unread: others' words after the owner's cursor
assert row["unread"] == 1 and row["agents"] == ["grok"] and row["lead"] == "mc"
store.ack(made[5], "owner", 3)
assert find(made[5])["unread"] == 0
store.post(made[5], "mc", uuid.uuid4(), "note", "One more")
assert find(made[5])["unread"] == 1

assert page()["counts"]["all"] == N and store.works_page("codex")["counts"]["all"] == len([i for i in range(N) if i % 3 == 0 or i < 5])
assert page(limit=1000, offset=0)["rows"].__len__() == 200                      # the page size is capped
started = time.time()
for _ in range(5):
    page(q="item 1")
assert (time.time() - started) / 5 < 2.0, "a search over 260 threads took too long"
print("PASS list_page_v1: paging past 200, search by message text, filters, waiting always shown, unread and approval counts")
