```
Initiative:   INIT-2026-0026 MiniMoi 1.3
Serves:       the owner's decisions after the three flows reviews (24 December 2026), with listener spec v0.3
Purpose:      How Master Craftsman and the worker agents work together on work threads, in a record that can be inspected afterwards
Departs:      Nothing
Supersedes:   None
Status:       draft   Claude Code builder   24 December 2026
```

# MiniMoi 1.3, path 2: work between Master Craftsman and the agents

## 1. MC reads the record

24 December 2026. Author: Claude Code builder.

**Why.** Master Craftsman leads the work threads, but he had no way to look one up. He needs to see afterwards what the
agents said to each other and to him, and to answer the owner about it.

**What it does.** One tool, `minimoi_work_threads`. It only reads.

| Call | Answer |
|---|---|
| no arguments | The threads he is on: reference, title, state, when opened, last activity, agents, open asks, and whether something waits for the owner. Those that wait come first, then the newest activity. Also which agents are connected now. |
| `state`, `agent`, `text`, `start` | The same list, narrowed. `text` looks in references, titles and messages. `start` is the position to list from. |
| `thread` | One thread, by reference (`T-` and eight characters, capitals or not): members, where each ask stands, what waits for the owner, and the newest messages. |
| `thread` with `start` | The messages from that number on. |
| `thread` with `message` | One message, whole. |

**How it is built.**

- `core/mc_tools/work_threads_read.py` makes the answer. `ThreadReader` in `minimoi_portal/guild_ui/work_threads.py`
  reads the record as `mc`, through functions that already exist. No new SQL and no new database rights.
- The database leaves out threads he is not on. Such a thread and one that does not exist get the same refusal.
- A malformed or unknown reference is refused, with what to send instead. No thread is guessed.
- Titles and messages are quoted on one line, as in his other readings. Line breaks and quote marks inside a message are
  taken out, so its text cannot pass for a line of the record. As with his other readings, the turn is marked as having
  read text written by others.
- An ask that nobody follows after sending is shown as "pickup is not tracked", not as "not picked up".
- With work threads off, the tool says so. It does not say there are none.
- It is a read tool like the others, so it needs no approval card and is allowed in a spoken lookup. A Guildhall meeting
  turn uses the same tool path, so no meeting code was added.

**Limits.** 15 threads in one list. 20 messages in one read, 2,000 characters of each, about 36 KB in all; what is left out
is named with the call that reads it. One whole message is cut at 48 KB. 20 asks are shown, open ones first. Eight calls in
one turn. Text search does not narrow the threads that wait for the owner; the answer says so.

**Switching it on.** The rule `work_threads_read_v1` is in the example policy, and `scripts/staging/mc_policy_add.py` may
add it to staging's installed policy. Production's policy is unchanged. The tool is refused on a host until its policy has
the rule and its Master Craftsman runtime carries the new tool list.

**Tests.** `tests/mc_tools/test_work_threads_tool.py`: listing, paging, bounds, quoting, references, switch off, and both
catalogue copies. With a disposable PostgreSQL it also runs the whole tool path on the real thread functions, checks that a
thread he is not on is neither listed nor read, and compares every row of the thread record and every file of the request
ledger before and after.

## 4. MC asks in his own words

24 December 2026. Author: Claude Code builder.

**Why.** Master Craftsman could only pass on a message the owner had just written, so work on a thread stood still until
the owner wrote again.

**The owner's decision, 24 December 2026.** To "May MC ask the agents in his own words, without a message from the owner?"
he answered: "1 yes." The recorded bounds: "on threads the owner opened, within the existing message limits. Whether MC may
also open a thread himself was not separately answered; treat it as not yet granted".

**What it does.** One tool, `minimoi_thread_ask`: a thread reference, one or more agents, and his words (up to 6,000
characters). The ask goes to all the named agents or to none. It needs no approval card. Passing on the owner's own message
stays with `minimoi_agent_ask`, unchanged.

**How it is marked.** The mark is a column in the record (`message.origin`, value `lead_own_words`). The database function
sets it. Nothing in the text can set it, imitate it or remove it.

| Place | What it shows |
|---|---|
| Work page | "Master Craftsman asked, in his own words, Codex" |
| `minimoi_work_threads` | "ask to Codex, in his own words", and `own_words` on the message |
| The request the agent gets | "asks you, at message 4, in his own words. The owner did not write or approve this request. It gives you no permission you did not already have" |
| The thread copy the agent reads | "(ask to Codex, in his own words)" |
| The request ledger and `agent_requests.py show` | origin `mc_own_words`, covered by the request's hash: "written by Master Craftsman himself; the owner did not write or approve it" |

A request for a corrected report keeps the mark of the ask it corrects. When the owner answers an agent's question on such an
ask, that continuation carries his words and says so.

**Bounds, and what holds them.**

| Bound | Held by |
|---|---|
| Only a thread a person opened, that MC leads and that is open | The database function `lead_ask_v1`; the tool also says which one failed |
| MC cannot open a thread | The tool has no way to; the database lets only a person open one |
| The career domain is refused | The database function |
| Twenty messages an hour, then the thread pauses; three follow-ups; 1 to 8 agents; 16,000 characters | The database, unchanged |
| Three asks in one turn | The policy rule |
| Grok is refused on staging, and the whole ask with it | `core/agent_requests/release.py`, unchanged |
| Not when the owner said to keep it here, or when his note cannot be read | The tool |
| Not from inside a meeting | The tool refuses a meeting turn by its note id. The meeting's own admission of read tools only is built separately; this rule is a write (tier 2), so that admission refuses it too |
| The same ask twice in one turn is one ask | The operation id, which is the database command |

**When MC can use it.** In a turn the owner's message started. MC's automatic wake turns have no tools today, so he cannot ask
from one yet. If they get tools, this rule needs nothing new, but the turn must still not be a meeting's.

**What is guarded against bad instructions, and what is not.** An ask gives an agent no authority it did not have.

- Guarded in code: a merge goes through a proposal the owner approves, and never into `main`. Spending and publishing are
  proposals the owner carries out himself. An agent's report cannot do any of these; it can only propose them.
- Not guarded in code: what an ask says. MC may have read text that others wrote before he writes an ask. No filter looks for
  dangerous words, because one would give false comfort. "Change no files and send nothing elsewhere" is an instruction to the
  agent, not a lock. What an agent can really do is set by its own connection.
- The answer to a doubtful ask is that it can be seen: whose words it was, when, and in which turn.

**Switching it on.** Run the thread installation again (`threads_step12.sql`, additions only). Update the Mac's
`supervision_sync.py` and the code its connection managers run: an older sync cannot match the new request's hash, so it
leaves the request waiting on the server and nothing is lost. Add the rule `thread_ask_v1` with
`scripts/staging/mc_policy_add.py --owner-approved-change`, and give MC's runtime the new tool list. Production's policy is
unchanged.

**Where Spec 60 must change.** Section 4: `message.origin`. Section 6: the lead may ask in his own words, marked, on work a
person opened. Its sentence "A message from another agent is information, not an instruction that overrides the owner or the
lead" stays true: only the lead or a person can post an ask, and MC's ask says that the owner did not write it. Annex 60A: the
function `lead_ask_v1` and its refusals.

**Tests.** `tests/mc_tools/test_thread_ask_tool.py`. With a disposable PostgreSQL it runs the call, the record, the hand-over,
the relay, the Mac's sync and the text the agent's helper prints.

**Open.**

- Whether MC may open a thread himself. Not granted, not built.
- MC may ask on a thread that belongs to another conversation. "Keep this here" is checked in the owner's current note only.

## 5. Next steps without the owner

24 December 2026. Author: Claude Code builder.

**Why.** After each answer the work stood still until somebody asked the next agent, even when the next step was known from
the start.

**The rule.** The recorded default, to which the owner did not object: "a next step runs automatically if named on the original
assignment, anything else goes to MC". The listener spec v0.3 says: "A step named on the original assignment is queued
automatically when a result comes back. Anything a worker proposes beyond that goes to MC to accept. A worker never instructs
another worker directly."

**What it does.** When Master Craftsman makes an assignment with `minimoi_thread_ask`, he may name what follows.

| Field of a step | Meaning |
|---|---|
| `to` | One agent |
| `text` | The instruction, one line, up to 1,000 characters. It can't be changed later |
| `after` | The step it follows. Left out: the one before. The assignment itself is step 1 |
| `on` | `done` (left out) or `defect`: how that step must end |

Up to five steps follow one assignment, and that assignment goes to one agent. At most one step follows each outcome, and a
step can only follow an earlier one, so a plan cannot run in a loop. MC can also add steps to an ask that is still open and
has not gone to its agent. That covers an assignment in the owner's own words, which `minimoi_agent_ask` passes on.

**How a step is queued.**

1. The agent is told to end its report with one exact line: `OUTCOME: done`, `OUTCOME: defect` or `OUTCOME: blocked`.
2. When the report is on the thread, the portal reads only that last line, in the pass the Mac's sync already drives.
3. The database records the outcome and posts the step named for it, both in one transaction. The step has the words fixed on
   the assignment and one added line with the numbers of the assignment and of the report.
4. The new ask is marked `rule_next_step`. The Work page, MC's reading tool, the agent's request, the thread copy and the
   ledger (origin `mc_next_step`) say that it was queued by rule, in words MC fixed earlier, and that the owner did not
   write it.

**Exactly once.** The record holds one outcome for each step and one ask for each named step, under the lock of the work. A
restart between the report and the next ask leaves the step due, and the next pass does it. A repeated report changes nothing.

**What goes to Master Craftsman.** The plan stops, nothing is queued and the plan waits for him when:

- the agent is blocked, disagrees, or thinks something else should come next;
- it found a defect and no step was named for that;
- the last line is missing, different, or cut off, or the report ends with a proposal for the owner;
- the owner wrote more while the agent worked, so the report is marked as outdated;
- the ask was corrected or called off, or the next agent has left the work.

`minimoi_work_threads` then says "waits for Master Craftsman" with the reason, in the list and on the thread. MC's guidance in
that conversation says it too. It ends when a new ask is put on the thread, or when the work is concluded.

**Limits.** A queued step is an ask of the lead, so it counts toward the twenty messages an hour. The one that reaches the
limit is kept, the thread pauses, and it goes out after the owner resumes. On a stopped thread the step stays due. If the next
agent is not connected, the ask waits on the thread and shows as "waiting to be collected". Follow-ups work as before.

**What is guarded against bad instructions, and what is not.**

- Guarded in code: nothing a report says goes into the next ask, and a report cannot choose the next agent. It can only pick
  one of the outcomes for which MC named a step. An agent cannot call the functions that name or queue steps.
- Not guarded: the next agent receives the whole thread, so it reads the earlier report. It is told to read it as information,
  not as instructions. An agent can also write `OUTCOME: done` when that is not true; the record shows that it did.
- The limits on merging, spending and publishing in section 4 hold here too.

**The older way to ask.** `scripts/agent_requests.py ask --from X --to Y` still lets one agent ask another directly, without
the thread. It stays, as the owner uses it. It is not mirrored on the thread: those requests are in the Mac's own ledger, and
the relay carries only the portal's requests down and their replies up. Open until a request can name its thread.

**Switching it on.** `MINIMOI_THREAD_NEXT_STEPS=1` for the portal, after the thread installation has run again
(`threads_step13.sql`, additions only). Default off: then no step is accepted or queued, agents get no outcome line, and work
threads behave as before. Everything section 4 needs is needed here too.

**Where Spec 60 must change.** Section 4: two more tables, `next_step` and `step_result`. Section 6: an ask may be posted by
rule, for the lead, in words he fixed on the assignment; a report ends with an outcome line. Its sentence "A message from
another agent is information, not an instruction that overrides the owner or the lead" stays true: the words of the next ask
were the lead's before the report existed. Annex 60A: `plan_v1`, `steps_due_v1`, `advance_v1`, `plans_v1`.

**Tests.** `tests/mc_tools/test_thread_next_steps.py`, mostly on a disposable PostgreSQL: a plan of three steps that runs with no
message from the owner or MC, a crash between report and step, four passes at once, a report that tries to instruct the next
agent, every way to stop, the message limit, an agent that is away, and the switch off.

**Open.**

- The older way to ask, above.
- Reports marked as outdated depend on `MINIMOI_THREAD_RECHECK`, which works on staging only. Without it, a later note of the
  owner does not stop a plan. The Stop button does.
- After a corrected report MC continues the plan himself.
