```
Initiative:   INIT-2026-0026 MiniMoi 1.3
Serves:       the owner's decisions after the three flows reviews (24 December 2026), with listener spec v0.3
Purpose:      How Master Craftsman and the worker agents work together on work threads, in a record that can be inspected afterwards
Departs:      Section 3: Spec 158 (September) section 4.2, acceptance case 14 and D11, for meetings of the owner, his partners
              and his approved workshop agents (owner, 24 December 2026)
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
  reads the record as `mc`, through functions that already exist. No new database rights.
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

**Correction after Codex's review, 24 December 2026.** An ask left for the owner after its third follow-up was not in the
waiting count and could stand on a later page. `threads_step14.sql` now counts it before the filters and the paging, on the
owner's All work page too, and puts a plan that waits for Master Craftsman (section 5) first in his own list, with a count.
It stops waiting when the agent picks it up, asks or answers, or when the ask is corrected or called off. An agent that had
the ask and went quiet is no longer described as one that did not pick it up. Run the thread installation again.

## 2. The marker travels

24 December 2026. Author: Claude Code builder. Why: the owner wants less overhead on top and one simple marker, made at
the lower level, that shows which thread a piece of work belongs to.

There is still one identifier. The database makes a reference for each work thread: `T-` and eight hex characters. This
step carries that reference further. Nobody types it. It says nothing about the thread's content, so it is safe in a
public repository.

### Where it appears now

| Place | How |
|---|---|
| The request | `request.json` has a field `thread`. Only a request from a work thread has it. `show`, `pending` and the wake line print it. |
| The copy on the Mac | The relay sends the field with the request. The Mac sync checks it and writes it. |
| The agent's session | The connection's notice says `work thread T-xxxxxxxx`, only when the value is valid. |
| The turn record | Each line of `attempts.jsonl` for that request has `thread`. `status.json` has `turn`: the last request the session took, and its thread or none. |
| The result | The result event carries `thread`, on the Mac and on the server. The ledger reads it from the request, never from the reporter. |
| The commit | One trailer line, `Work-Thread: T-xxxxxxxx`. |
| A file handoff | `scripts/agents/handoffs.py` accepts an optional `thread` in the request. The person or agent who makes the handoff copies it in; this one is not automatic. |

The value must match exactly. It must also agree with the name of the thread file attached to the request. If the two
disagree, a new request is refused, and a stored one counts as having no thread.

**The field is beside the content hash, not inside it.** The Mac sync is an installed copy and rebuilds the hash itself.
With the field inside the hash, a sync not yet updated would refuse every thread request. Now either side can be updated
first, for the owner's own words; asks marked as in sections 4 and 5 need the Mac updated first. The attached file's name
is inside the hash and holds the same reference, so the field still has something fixed to agree with. A request without
the field is read from that name. This covers old requests and an older sync.

### How the commit hook learns it

1. **`MINIMOI_THREAD`**, if the session has it. An invalid value adds nothing. **Nothing sets it today.** A connected
   session stays open across many threads, and its environment cannot change while it runs. The setting is for a session
   started for one thread, which is a later step.
2. **A marker file**, `minimoi-thread.json`, in the worktree's own git folder. It is never in the tree. The agent's
   `receipt` command writes it. It goes when the request gets its result or is cancelled, or when the session picks up a
   request with no thread.

The marker counts only for the session that wrote it, and for 24 hours. So another session in the same folder is not
labelled, and a request nobody closed does not label work for ever. If a tool gives no session id, the marker counts for
any commit in that worktree that also has none.

The hook adds nothing when the message already has the trailer, when the message is empty, and during a merge, a
cherry-pick or a rebase. Any error leaves the message as it was. The commit always goes on.

`scripts/agents/install_thread_trailer.sh` installs it. The note is in `scripts/mc_host/WORKSHOP.md`.

### Where it does not reach

- **Commits in another worktree.** The marker belongs to the worktree where the agent ran `receipt`. A commit the same
  session makes elsewhere has no trailer.
- **Commits of a thread ask today.** The text sent with each ask still says "Change no files". The trailer starts to
  matter when an ask may lead to a build.
- **Commits made on GitHub** (squash and merge buttons). No local hook runs there.
- **The Build Log** and **the task service**. They have no field for it yet.
- **One session for each thread.** That is a later step.
- **Grok's own record.** Its responder is unchanged. Its requests and results carry the reference through the ledger.

### Tests

`tests/agent_requests/test_thread_reference.py`: the field, the notice, the turn record, the relay both ways, an older
sync, and the result. `tests/agents/test_thread_commit_trailer.py`: the real installer and hook with real git in temporary
repositories. `tests/test_agent_handoffs.py`: the optional field. Not tested: a live connected session, and the hook on
the owner's Mac.

## 3. All meetings are talk only

24 December 2026. Author: Claude Code builder.

**Why.** The owner wants to talk with his partners and his agents in one room without anything being changed from there.

**The owner's words.** To the question "Are all meetings talk only, with actions confirmed in the owner's private chat with
MC or CoS?": "yes for now". Earlier: "agents can 'listen' and respond if we invite them but no actions from within a
meeting, just talk." He then approved the plan line: "In every meeting, no action cards. With an agent invited, the
partners keep context and read tools on the owner's messages; only a member who has joined counts."

### 3.1 The rule

In every Guildhall meeting a partner, Master Craftsman (MC) or Chief of Staff (CoS), reads and answers. He changes, saves,
sends, starts and approves nothing. The platform refuses it; the partner's instructions only make him say so well. Asked for
an action, he says in one sentence that actions are confirmed in the owner's private chat with him.

| | September spec (158) | Provisional rule, until now | This rule |
|---|---|---|---|
| Owner, MC and CoS | Shared context, actions by separate authority | Full context and tools, cards confirmed in the room, some writes at once | Full context and read tools. No cards, no writes |
| With Claude Code or Codex | Only what every member may read | Partners closed as soon as one was invited | Full context and read tools once one has joined. No cards, no writes |
| With anyone else | Filtered context | Closed | Closed, once that member has joined |
| An open invitation | Not stated | Counted as a member | Changes nothing |

Private chats with MC and CoS are unchanged: every action below is asked for and confirmed there.

### 3.2 Who is inside the line

`meeting_scope` in `core/room_scope.py` decides for both partners, from the members Records names.

- **Inside:** the owner, MC, CoS, and Claude Code or Codex when Records vouches for the agent: the owner's approval is
  active, the approval's own credential is valid, and the agent has proven that it answers.
- **Closed:** any meeting with another joined member. MC gives a platform line. CoS answers from the meeting alone, without
  tools or the owner's context.
- **Only joined members count** (`room_members`, `domains/records/approved_agents.py`). An invitation that is open or
  declined changes nothing. The exception is a member who can read the room without accepting: a person signed in through
  the portal, or a holder of an older key or of a key granted that room. He counts at once, so the partners never speak
  privately in front of him.
- If someone joins while a partner is answering, the answer is kept only when everyone who joined is a workshop agent
  Records vouches for. Anyone else joining, or an agent whose approval is withdrawn meanwhile, drops it. Decided 24
  December 2026, the owner: "let the partner's answer through, but only when the one joining is one of my approved
  agents. Keep dropping it for anyone else."

### 3.3 What a partner may use

Only on a turn that the owner's own message started. An agent's question to a partner is answered without tools.

- The owner's context, his recent private chats, and the files uploaded to the meeting. MC gets a text copy of Word and PDF
  files.
- MC: every tool in `READ_TOOLS` (`core/mc_tools/read_only.py`) but the morning refresh. That includes what runs on staging
  and production, GitHub, Planning, shared repositories, working documents, the Vault, the Board, the Build Log and the work
  threads of section 1. Also web search and web pages.
- CoS: `READ_OPERATIONS` (`domains/cos/tool_listener.py`), web search, the Vault and GitHub issues. Private working
  documents, helper results and the shared Planning lookup were already refused to him in a meeting, and still are.

A tool added later is off in a meeting unless it only reads.

### 3.4 Actions now off in every meeting

| Partner | Off in a meeting |
|---|---|
| MC, by card | Open, change or comment on an issue; data-repair ticket; Build Log status; reject a guest request; invite someone; adopt a lesson; start research; start a build |
| MC, without a card | Save a working document or file; save to a shared repository; write in Planning; export a conversation; Board notes and undo; add to the Build Log; record or withdraw a gap or a preference; publish an update; the career trial; ask, request, message, withdraw or watch an agent; ask or review a helper; delegate, submit, accept or adopt a task; build an item; message the owner's phone |
| MC, tools that read but also act | Morning refresh; a clarifying question on the Board; recovering a file |
| CoS, by card | Track a task |
| CoS, without a card | File, change or attach to an initiative; save its documents; save to a shared repository; create or update a Planning item. Already off: Actions, working documents, helpers, the Board, messages to MC and to the phone, file delivery |
| The owner's own commands to CoS | "save a note: ...", `/note`, `/remind`. A platform line says to send the same words in the private chat |
| Approvals | "yes P-XXXX" and "no P-XXXX" |

**A code typed in a meeting.** Records calls nobody and touches no card. The page shows: "Nothing is approved from a meeting,
so nothing was done and P-XXXX is unchanged. Answer it in your private chat with MC or CoS." A card posted in a meeting
before this change stays open until it expires. An answer that was already queued is
refused by the partner's host, and the card stays open.

**Still there, because they run the meeting:** inviting and removing members, uploading files, Send now, Stop, pause and
close, all by the owner on the page, and the turn rules.

### 3.5 Security properties

| Property | Test |
|---|---|
| MC gets context and reads, and no tool that writes or makes a card, in both kinds of meeting | `test_mc_answers_the_owner_with_context_and_reads_and_no_change_in_any_meeting`, `test_mcs_tool_service_refuses_every_change_in_a_meeting_and_says_why` |
| CoS gets his reads and no change, in both kinds of meeting | `test_a_meeting_reaches_no_task_change_and_every_task_read`, `test_a_meeting_turn_files_and_proposes_nothing` |
| Records posts no card in a meeting, even from a host of an earlier release | `test_no_card_is_posted_even_when_an_older_host_sends_one` |
| A code typed in a meeting confirms nothing and uses nothing up | `test_a_code_typed_in_a_meeting_calls_nobody_and_uses_nothing_up`, `test_an_answer_queued_before_the_rule_confirms_nothing_and_leaves_the_card_open`, `test_cos_answers_a_card_without_a_model_and_confirms_nothing` |
| A command that saves does nothing in a meeting and works in the private chat | `test_a_command_that_saves_does_nothing_in_a_meeting_and_works_in_his_chat` |
| Only the owner's words start a turn with tools; an agent's text never starts one | `test_an_agents_message_starts_no_turn_and_its_question_gets_talk_only`, `test_a_partner_may_answer_an_agents_question_without_tools` |
| An open invitation changes nothing; a joined outsider closes the meeting | `test_a_pending_invitation_changes_nothing_and_joining_opens_the_workshop`, `test_a_pending_outsider_changes_nothing_and_an_accepted_one_closes_the_room` |
| An invited member who can read the room already closes it | `test_a_pending_member_who_can_read_the_room_already_still_closes_it` |
| Records alone vouches for an agent; a name opens nothing | `test_records_vouches_only_for_an_approved_proven_agent_with_its_current_credential`, `tests/test_room_scope.py` |
| Of those who join during an answer, only an approved agent hears it | `test_mcs_answer_survives_an_approved_agent_joining_and_nobody_else`, `test_coss_answer_survives_an_approved_agent_joining_and_nobody_else`, `test_revoking_an_agent_during_a_workshop_turn_ends_it`, `test_cos_keeps_its_answer_back_when_the_room_widens_not_when_it_narrows` |
| Uploaded files reach only MC and CoS through the partners' door | `test_the_partners_door_stays_shut_to_a_workshop_agents_worker` |
| A credential the owner posts is pointed out, and never repeated by a partner | `test_mc_is_told_to_say_so_and_his_reply_never_carries_the_credential`, `test_cos_never_posts_a_credential_it_heard` |

**Not guaranteed.** Inside a turn the owner started, an agent's text is part of what the model reads. It cannot cause a
change, but it can sway what the partner reads or says. Web search and web pages send words or an address the model chose to
an outside site.

**What agents can read.** Everything said in a meeting they have joined, including what was said while their invitation was
open.

### 3.6 Open

- How a decision in a meeting becomes a ticket and an approval afterwards, beyond asking again in the private chat.
- A credential the owner posts is stored, and joined agents receive it.
- The partners do not carry a meeting that had agents in it into their later private chats with the owner.
- What the workshop seats can reach on the owner's machine is recorded in the planning repository, not here:
  `initiatives/INIT-2026-0026-minimoi-1-3/handoffs/GUILDHALL_WORKSHOP_SEATS_ON_PRODUCTION_2026-12-24.md`.
- Spec 158, the meeting flow spec, spec 770 and `ARCHITECTURE.md` need a note of this rule. They are protected and were not
  edited.

### 3.7 Release

Rebuild Records, the portal, Chief of Staff's scheduler and the two meeting workers. Any order is safe; with Records first,
cards stop soonest. No database step and no new setting. `MINIMOI_COS_ROOM_APPROVALS` is no longer read. Staging cases B1,
B3, B4, B5 and E19 check the rule, and B3 and B4 also do the same action in the private chat.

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
| Twenty messages an hour, then the thread pauses; three follow-ups; 1 to 8 agents; 16,000 characters | The database, unchanged |
| Three asks in one turn | The policy rule |
| Grok is refused on staging, and the whole ask with it | `core/agent_requests/release.py`, unchanged |
| Not when the owner said to keep it here, or when his note cannot be read | The tool |
| Not from inside a meeting | Section 3: a meeting admits read tools only, and this one is a write. The call is refused before it is recorded |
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
`supervision_sync.py` and the code its connection managers run before the first such ask. Then add the rule `thread_ask_v1` with
`scripts/staging/mc_policy_add.py --owner-approved-change`, and give MC's runtime the new tool list. Production's policy is
unchanged.

**The Mac goes first, unlike section 2.** The thread's reference is beside the content hash. The origin stays inside it. An
older sync knows one origin and writes every request as the owner's message. With the origin beside the hash it would accept
MC's own ask and record it on the Mac as the owner's words, against what the request's text says. Inside the hash, the older
sync refuses the request, which waits on the server until the sync is updated. An updated sync works with an older server.
The owner's own requests pass in either order, with one limit: the server offers the twenty oldest requests at a time, so
twenty refused ones would hold up newer ones.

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
| `kind` | `ask` (left out) or `work`: whether the agent may change files (section 8.2) |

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
- the owner wrote more while the agent worked (a line on the thread names his words, 14.1);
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
the relay carries only the portal's requests down and their replies up. A request can now name its
thread (section 2), but `ask` has no option for it and nothing copies such a request to the server.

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
- Any later words of the owner stop a plan for MC, a question about its status too (14.1). MC then continues it himself.

## 6. One session per agent per thread

24 December 2026. Author: Claude Code builder. Why: one session for each agent, open since November, answered everything
and carried weeks of context.

The owner's words: "the part we need is multple threads for claude code and not one big one from november like we have
now". "something long running but hey cut it to new hand off for new meeting/session". "we need a method to keep sessions
fresh but with previous history". "The listener on the mac needs to be fixed to not be always on consuming token and have
context over weeks."

### What it does

It is off until an operator gives the connection `--thread-sessions`. Without it nothing changes, except that a
work request is refused (section 8.3).

| Request | Session | Process |
|---|---|---|
| Names a work thread, ask or brief | The saved session of that agent and that thread. A new one if the thread has none. | Starts for the request, ends when its turn is over |
| Names a work thread, work | A second saved session, in its own git worktree. **Refused unless configured.** | The same |
| Names no thread, connection has no standing session | A session of its own, not kept | The same |
| Names no thread, connection has a standing session | The standing session, as before | Stays, as before |
| A meeting turn | Not here. The meeting connector starts its own fresh session. | Not here |

- **The key** is the agent and the thread reference. The record is `connection/<agent>/threads/<T-ref>/identity.json` in the
  agent's ledger folder: session id, workspace, rights, turns, size, cost, last request, and why it was new.
- **Resumed only as it was made.** If the workspace or the rights differ, the request waits. The status names
  `thread_session_workspace_changed` or `thread_session_rights_changed`. It goes on when that is put right, or when an
  operator cuts the session.
- **A new session is announced** in `status.json`, and as a progress line on the request once the agent has picked it up.
- **One request at a time** for each agent. The next one waits.
- **`MINIMOI_THREAD`** is set for the process of a thread request, so its commits and handoffs carry the reference.
- **Only that session may write**, and only on the request it was started for, while it runs.
- **Never twice.** The intent is written before the start, as before. After a restart of the manager, a request whose turn
  may have begun is flagged and not sent again. A process the old manager left is ended first.

`Departs` from listener spec v0.3 in one point: its table says an ask is always fresh. Here an ask on a work thread uses
that thread's session, because the owner asked for fresh sessions "with previous history". It stays bounded by the cut.

### The cut

A saved session is closed after 20 turns, when its saved history passes 2 MiB, when two resumed starts in a row end with
no turn, or when its first turn never finished. The two limits are options (`--max-session-turns`,
`--max-session-bytes`); both numbers are a first guess, not measured. An operator can close one:

```bash
python3 scripts/agent_connection.py <the connection's own options> cut --thread T-xxxxxxxx --by owner --reason superseded
```

The running manager does it when the agent is free. The old record goes to `archive/` beside it with the reason. Nothing
is deleted. The next request starts a new session.

### Stopping

"Stopped" is said only after a check that the process, its group and everything it started are gone, including a child that
left the group. A cancel, a turn past 30 minutes and a normal end all use it. If the check fails, the status says
`stop_unverified` and the connection starts nothing new until the process is gone.

### Kinds

A request can say `ask`, `brief` or `work`. One that says nothing is an ask. Only Master Craftsman can send work, and only
on a thread. The field sits beside the content hash, like the thread, so an older sync reads work as an ask, which has
fewer rights. No screen or tool sends `work` yet.

### Codex's findings on step 2, closed

| Finding | Now |
|---|---|
| The handoff's thread was copied by hand | `scripts/agents/handoffs.py` fills it from `MINIMOI_THREAD`, or from this session's own marker. Naming another thread is refused. |
| The marker could label another session's commit | The marker names its session, and the hook uses it for that session only. A tool that gives no session id gets no marker at all. |
| A repeated receipt moved the marker back | Only a newly recorded receipt marks the worktree |
| A cancel from another worktree left the marker | The hook reads the request in the ledger and stops at a result or a cancel |

This replaces the sentence in section 2 about a tool that gives no session id. For Codex, `CODEX_THREAD_ID` is in the
installed program, but whether it reaches its shell was not observed. `MINIMOI_THREAD` is what a connected Codex session
relies on.

### Not enabled, and whose decision it is

- **Work sessions that may change files.** Built, behind a switch that is off. See section 8.3.
- **The switch itself.** Nothing was installed or restarted by this change.

### Fresh meeting seats on a host

The meeting runners already start a fresh session each turn: Claude Code with `--no-session-persistence`, Codex with an
ephemeral read-only thread. Neither reads the store above, and a test holds that. To use them on a host, a later
deployment step has to: run one connector for each agent with its fresh runner and not the managed one; give it a pinned
program, a signed-in home and an empty state folder; and add its launch file and its watchdog entry by a committed script.

### On the Mac

`scripts/mc_host/thread_sessions.py` switches one connection on, and back. The lines are in `scripts/mc_host/WORKSHOP.md`.
The Claude Code connection serves production and staging with one ledger, so switching it changes both. The staging Codex
connection has its own.

### Tests

`tests/agent_requests/test_thread_sessions.py`: the rules above through the real providers and stand-ins for both programs.
`tests/mc_host/test_thread_sessions_switch.py`: the switch and back. The marker, the handoff field, the relay and the
meeting runners in their own test files. **Not tested: the real Claude Code and Codex programs**, their resume after the
process ended, and the real launch agents.

### Open points

- Master Craftsman cannot cut a session from the server. An operator does it on the Mac.
- A request that waits for a named reason is visible on the Mac. The server sees only that it was not picked up.
- Old worktrees and archived records are not cleaned up.

## 7. Closing handoff and the start pack

24 December 2026. Author: Claude Code builder. Why: a session can only be cut without loss if the next one knows where
the last one stopped. The owner's words: "something long running but hey cut it to new hand off for new meeting/session".

### The closing handoff

The connection manager asks for it as the session's last turn, with one fixed text: what I did, what I assumed, what I was
unsure of, what is next. The session answers in words and runs no commands. At most 6,000 characters are kept.

| When | How it is asked |
|---|---|
| A thread's session is cut | The saved session is started once more, for this question only |
| A `work` request has its result | In the same process, before it ends. A cut right after does not ask again. |

It is kept twice, with a first line written by the manager (thread, agent, session, last request, time, why it closed):

- On the Mac: `connection/<agent>/threads/<T-ref>/handoffs/0001.md`, and so on.
- On the thread: as a progress report on the session's last request. It travels the way every report does. The portal puts
  it on the thread as the agent's own note, once. It answers nothing and asks nobody anything. It is scrubbed like
  every other report. A thread that was stopped or concluded takes no notes, so there it stays on the request.

**No handoff never holds the cut up.** After 4 minutes, a failed turn or an empty answer, the session is closed anyway.
The record, the thread and the next session's start pack say plainly that there is none, and why. It is not asked at all
when the cost hold is on, the first turn never finished, the session would not resume, or its rights or workspace changed.

### The start pack

The first notice of a new thread session points to `agent_requests.py start` in place of `show`. It prints, in order:

1. The anchor page. Up to 16 KB of the file named with `--anchor-page`. With none it says "no anchor page configured".
2. The last handoff on this thread, from any of this agent's sessions on it, or the plain fact that there is none.
3. The thread's entries, as attached to the request.
4. The request.

It is marked as data, not instructions. The notice itself still carries only checked references. A resumed session gets
none of this again.

**A long thread now goes anyway.** Above 64 KB the portal used to send nothing. Now it attaches the message with the
question and as many of the newest messages as fit, whole, and says how many older ones are left out. It still sends
nothing when the question and the newest message do not fit.

### Not included

- **What the anchor page says.** Only its path and delivery are here. Until it is configured, sessions are told there is none.
- **Meetings.** A meeting seat gets no start pack from here.
- **Grok.** Its responder is unchanged.

### Tests

`tests/agent_requests/test_thread_sessions.py`: the handoff, its failures and its bound, the order of the pack, and the work
request. `tests/agent_requests/test_thread_reference.py`: the note on the thread and the long thread.
`tests/coordination_host_threads.py`: the note on a real database. **Not tested: what the real programs write** when
asked for a handoff, and whether they keep to "use no tools".

### Open points

- A cut costs one more turn of a long session. For the largest sessions that is the dearest turn.
- The session reads its pack as text. Nothing checks that it did.
- Start packs and handoffs are not cleaned up.

## 8. Career threads and work requests

24 December 2026. Author: Claude Code builder. Two decisions of the owner from that day.

### 8.1 Career is an ordinary work thread

**The owner's words.** "treat it as an ordinary work thread. MC and the worker agents may read and work on career content. Lift
the refusal. My standing career rules travel with the thread: nothing that dates me, don't overclaim, never alter titles or
dates, don't send or submit anything on my behalf."

The database no longer refuses the career domain (`threads_step15.sql`). On such a thread the platform writes the rules, as
fixed text, in three places:

- every request an agent gets. When a long ask is cut for room, the rules stay whole;
- Master Craftsman's guidance for that conversation;
- his reading of the thread.

The rules are in one file, `core/career_rules.py`. Nobody types them, so an ask cannot leave them out or change them.

The owner's wider rule holds for all work: "private material never goes into a commit, a repository file or a public issue,
whether the work is led by CoS or MC." The career text has one line that says so. That line is an instruction to the agent,
not a check.

**What makes a thread career.** Its domain in the record. The portal opens a thread as `platform` unless the owner said that it
is a career thread. He can also say it later. Section 12 has the rule. A conversation about career material that he did not
mark gets a thread that works, but without these rules.

**Where Spec 60 must change.** Its refusal of the career domain, wherever it states it, and `open_v1` in annex 60A.

**Tests.** `tests/mc_tools/test_thread_ask_tool.py`, `coordination/tests/threads.py`.

### 8.2 Work requests may change files

**The owner's words.** "build the write path and test with it switched on, on staging. For production it is toggled off until I
turn it on." This section is the server's part. The Mac's part, which gives each agent its own worktree and branch for each
thread, is in 8.3.

An assignment has a kind. `ask`, the default, means that the agent only answers. `work` means that it may change files.

| Point | How |
|---|---|
| Who sets it | Master Craftsman, with the argument `kind` of `minimoi_agent_ask` or `minimoi_thread_ask`, or of a named next step |
| Where it is kept | A column of the ask (`message.request_kind`) and of the step (`next_step.request_kind`), written in the transaction that makes them. Afterwards it cannot be changed. Words in an ask or a report cannot set it |
| What the agent reads | `ask`: "Report your answer only. Change no files and send nothing elsewhere." `work`: "Work only in the worktree and branch this session was started in. Do not push to main, do not merge, do not touch production, do not send anything elsewhere. End your report with OUTCOME: done, defect or blocked", or with a PROPOSE line if one applies |
| What the Mac reads | The field `kind` of the ledger request, beside the hash like `thread`. It is left out for an ask |
| What people see | The Work page, the thread copy and Master Craftsman's reading say that the agent may change files |

An ask that corrects a work request, or asks again for its report, is work too. A reply to an agent's question and a paired
check can't be marked as work. The owner's own form for several agents always makes asks.

**The switch.** `MINIMOI_THREAD_WORK=1` for the portal. Default off, and nothing in the repository sets it. Off, both tools
refuse `work` with the reason and send nothing. A work request already on a thread waits there and is not handed over.

**What this part does not enforce.** The bounds in the request are instructions. The worktree, the branch and the refusal on
the Mac are in 8.3. **Update the Mac before the portal's switch goes on:** an older Mac sync drops the field `kind`, so its
standing session would read words that allow changes, without the worktree.

**Where Spec 60 must change.** Section 4: `message.request_kind`, `next_step.request_kind`. Section 6: a request's kind. Annex
60A: `mark_work_v1`; `kind` in `plan_v1` and `plans_v1`.

**Tests.** `tests/mc_tools/test_thread_ask_tool.py`, `tests/mc_tools/test_thread_next_steps.py`.

### 8.3 Work requests on the Mac

24 December 2026. Author: Claude Code builder. Why: the owner's decision of that day: "build the write path and test with it
switched on, on staging. For production it is toggled off until I turn it on. Bounds: each agent in its own worktree and
branch per thread, no push to main, no merge, no production access, the existing message limits."

#### The switch

`MINIMOI_THREAD_WORK=1`. Anything else, or nothing, is off. It is read in two places. Both must say on, and no request,
message or agent can set either.

| Where | What it holds | Off means |
|---|---|---|
| The portal's own environment, on each server | Whether a `work` request can be made at all (`core/agent_requests/ledger.py`) | The request is refused with `work_not_enabled`. Nothing is sent. |
| The connection's launch file on the Mac, with the four `--work` options | Whether a `work` request is started, where, and for which installation | The request is closed before any process starts. Its result says `Not started (work_sessions_not_enabled)`, in the manager's words, and comes back to the thread. |

**One Claude Code connection serves production and staging.** So `--work-requests` names the list of one installation's
sync. A work request that is not on that list is closed with `work_not_from_the_allowed_installation`.

#### Where the work happens

The manager makes one bare clone under the work root, `<work-root>/repo.git`, and from it one worktree for each agent and
thread: `<work-root>/<agent>/<T-ref>`, on branch `work/<agent>/<T-ref>`, from the configured base. The shared checkout is only
read. The work root must be outside it.

When the turn is over and its process is gone, the manager commits what is there, on that branch. The closing handoff
names the branch and the commit. To review:

```bash
git fetch <work-root>/repo.git work/codex/T-xxxxxxxx && git diff origin/main...FETCH_HEAD
```

**A mark that got lost.** A sync on this Mac older than the portal drops `kind`. The request would then read as work and be
started as an ask. The manager refuses it instead (`work_mark_missing`): the text allows changes and the mark is not there. It
never starts a work request anywhere but in that thread's own worktree. The text of a request cannot make it one.

A cut keeps the branch and the worktree. The next session goes on from them.

#### Which bounds are locks

| Bound | Held by |
|---|---|
| Files change only in its worktree and its temporary folder. The ledger is open too, for the receipt and the report. | **Lock.** Codex: its workspace-write sandbox. Claude Code: file edits only in its folder, and commands only in its sandbox, with a fixed command list. |
| No push, to any ref | **Lock.** No network in either sandbox. Also a pre-push hook in the clone that refuses all, and a remote with no push address. There is no option to allow one. |
| No commit, no merge, no other branch | **Lock.** The clone's git data is outside what either sandbox can write. Only the manager commits, on that one branch. |
| Another agent's or thread's worktree | **Lock.** Outside its folder |
| No production access | **Lock** on the way out: no network, and no key or token in the environment. **Not a lock** on reading: Codex can read other files on this Mac, as it can today. Claude Code's commands cannot read the usual key folders. |
| Message limits | Unchanged, on the thread |
| No private material in files; no planning documents | **Instruction only.** The start text says it. A person reviews the branch. |

The locks of Codex and Claude Code are the programs' own. We set them, and tests check what we set. That they hold was
not tested here with the real programs.

Setting names the session's process gets: `PATH`, `HOME`, `LANG`, `LC_ALL`, `TERM`, `TMPDIR`, `USER`, `SHELL`,
`MINIMOI_AGENT_REQUESTS_DIR`, `MINIMOI_THREAD`, and for Claude Code `DISABLE_AUTOUPDATER`. Nothing else.

`Departs` in one point: `git add` is not allowed, although the delegated builder allows it. It would need the clone's git data.

#### Private material

This repository is public. Two things are easy to mistake:

- **`planning-studio/` in a work worktree is a public, tracked folder.** In the shared checkout the same path holds the
  private planning repository. The start text says that planning documents are not written from a work worktree.
- **Nothing checks what is in a commit.** The branch stays on this Mac, so nothing is published. Allowing a push later needs
  a content check first: the passage check `core/leak_scan.scan_text` and the credential pattern, in a hook and in the push
  step itself. Whether and when is an open decision of the owner.

#### Is production off

| Check | Command | Off is |
|---|---|---|
| Production server, running portal | `docker exec minimoi-portal sh -c '[ "$MINIMOI_THREAD_WORK" = 1 ] && echo ON || echo off'` | `off` |
| Production server, file it starts from | `grep -c '^MINIMOI_THREAD_WORK=' /opt/minimoi/.env` | `0` |
| Mac, production Codex | `grep -c MINIMOI_THREAD_WORK ~/Library/LaunchAgents/ai.minimoi.connection.codex.plist` | `0` |
| Mac, Claude Code (both installations) | `grep -c MINIMOI_THREAD_WORK ~/Library/LaunchAgents/ai.minimoi.connection.claude-code.plist` | `0`, or, when on for staging, the next line |
| Mac, whose requests it takes | `grep -A1 -e --work-requests ~/Library/LaunchAgents/ai.minimoi.connection.claude-code.plist` | A path in `supervision-dev`, never `supervision` |
| Mac, running connection | `thread_session.work` in `connection/<agent>/status.json` | `off` |

#### Tests

`tests/agent_requests/test_thread_sessions.py`. The owner's test is
`test_a_work_request_is_refused_when_the_switch_is_off_before_any_process_starts`. Others: own worktree and branch outside
the shared checkout, no push to any ref, the cut keeps the branch, resumed only with its rights, one installation only, a
tampered worktree, and what each program is started with. **Not tested: a real work session of either program.**

#### Open points

- Codex can use a temporary folder only when it sets `TMPDIR` to the one the start text names.
- Changes left by a turn that failed are committed too. The thread learns the branch with the next handoff.
- Old worktrees and branches are not cleaned up. Below 3 GB of free disk no work session starts.

## 9. Escalations with a severity

24 December 2026. Author: Claude Code, builder. Why: work now runs at night without the owner, so what goes wrong needs one
place, one level and one way to his phone.

**The owner's words.** "by wake me overnight, an esclation is ok. we just make s1, s2 ,s3 but mesage can come. I can ignore or
silence it. better to know than not know for now". And: "The harness needs to be very very solid with MC as escalation point... I
don't want me in the 2 am handoffs like today."

### 9.1 The levels: a starting point for the owner to correct

| Level | Meaning | Examples |
|---|---|---|
| S1 | Something is broken or at risk now | Production down or changed unexpectedly; a secret exposed; an agent acting outside its rights |
| S2 | Work has stopped and needs his decision | An item held that blocks the rest; two agents disagreeing after one round; spend past a limit |
| S3 | For information | Workshop offline; a step retried and recovered; an overnight run finished |

### 9.2 What the platform raises by rule

The portal looks once a minute. No model takes part.

| Case | Level | Raised when | Ends |
|---|---|---|---|
| `rights` | S1 | The relay refuses a report with the code `not_recipient`: an agent reported on a request sent to another agent | When someone closes it |
| `no_answer` | S2 | An ask is marked as needing the owner after its follow-ups (three) | With an answer, or when the ask is corrected or called off |
| `plan_waiting` | S2 | A plan has waited more than 30 minutes for Master Craftsman | When he asks again on the thread, or it is concluded |
| `workshop_offline` | S3 | The Mac's sync has not called for 15 minutes and at least one ask waits | When the Mac calls again, or nothing waits |
| `recovered` | S3 | An ask was answered after a follow-up | At once; it is told once |
| `run_finished` | S3 | Every step of a chain ended, nothing waits, and it began or ended between 22:00 and 07:00 Chicago time | At once; it is told once |

The last two are raised only for the last six hours, so switching this on tells no old news.

**Rights violations.** `not_recipient` is the only existing refusal code that the server receives and that names an agent acting
as another. The agent's own helper refuses such a report first, so one that arrives got past it. These are not rights violations:
a write refused in a meeting, a request that is closed, a repeat, a limit, a switch that is off.

### 9.3 Master Craftsman's tool

`minimoi_escalate` raises one matter: a level, a kind, one or two sentences (up to 400 characters) and, if it has one, a thread he
is on. The kinds are `production`, `secret`, `rights`, `blocked`, `disagreement`, `spend` and `information`. Any level goes with
any kind. The tool can also mark an open escalation as taken on or settled, or change its level.

| Bound | Value |
|---|---|
| In one turn | 2 (policy) |
| In one hour | 6 raised or re-levelled (kept in the database) |
| Same open matter | Not raised twice. The same kind on the same thread is one matter; without a thread, the same words are |
| What he may close or re-level | Only what he raised. He may take on any |
| Where it is refused | In a meeting, in a spoken lookup, and when the owner said to keep it here |

It is a tier 2 tool with standing approval, like his asks. The record sets who raised something; no argument can.

**An agent never escalates to the owner.** It reports `blocked` on its thread and Master Craftsman decides. **Chief of Staff has
no such tool.** She reaches the agents through Master Craftsman, by the owner's decision, so the escalation of work is his. She
sees the open S1 and S2 in the view of what waits for the owner, read only.

### 9.4 Delivery

**In MiniMoi.** The All work page lists the open ones, highest level first, with "Seen" and, for those raised by hand, "Close".
Master Craftsman reads them in his guidance in every turn. Open S1 and S2 are in the view that answers "what waits for me". The
count on the Work button does not include them.

**On the phone.** Through the existing sender, `core/owner_telegram.py`, at any hour. The message has this shape:

    S2 · work stopped on T-1a2b3c4d: Two agents still disagree after one round. Answer in MiniMoi (E-4).

It holds the level, the kind, the thread reference, one fixed line and the escalation's number. The fixed lines are in
`core/escalations.py`. Words that Master Craftsman or an agent wrote are never in it; his sentences are shown only in MiniMoi. A
staging host writes the message to a test file unless that sender is set to the phone.

**Once.** An open escalation is sent once. A new level, "Master Craftsman is on it" and "settled" are each sent once more. The
owner's own changes are not sent back to him. An unclear answer from Telegram counts as sent. A clear refusal is tried again,
with growing pauses, for a day. If the portal stops between sending and recording, the message can go a second time. Above 20
messages in an hour only S1 goes; the rest wait.

**To silence.** `MINIMOI_ESCALATIONS_MIN_LEVEL` names the lowest level that goes to the phone. `S3`, the default, sends all; `S2`
leaves out S3; `S1` sends only S1. A wrong value sends all. What is silenced stays in MiniMoi and is not sent later. There are no
quiet hours.

### 9.5 The switch, the record and the morning

`MINIMOI_ESCALATIONS=1` for the portal, default off. Off, nothing is recorded and nothing is sent. Recording without sending was
not chosen: switching on would then send a pile of old matters, and a host without step 16 would fail once a minute.

The record is step 16 of the thread record (`threads_step16.sql`): one row for each escalation and one dated event for each
change. Events are never changed. Each message is handed to one sender, so two portal processes do not send it twice.

The morning record gets the counts of the last 24 hours (asked, handed on by rule, answered, recovered), the number of open
threads and the open escalations. An open S1 is marked urgent. `scripts/morning/in_flight.py` reads them; there is no new job.

### 9.6 Open

- The level table and the bounds are for the owner to correct: 30 minutes, 15 minutes, 22:00 to 07:00, 6 and 20 an hour.
- A work session's refused push is stopped on the Mac (section 6) and leaves no code on the server. The platform cannot raise it
  until the Mac reports it.
- No rule watches production, secrets or spending. Those come from Master Craftsman, or from the alerts that already exist.
- Master Craftsman's tool works only in a turn that a message of the owner started. At night only the rules raise something.
- If the portal itself is down, nothing is raised or sent.
- With the Mac offline no follow-ups are made, so a silent agent shows only as `workshop_offline` until it is back.

**Before staging.** Install step 16 before the switch goes on. Rebuild the portal and Chief of Staff's scheduler from the same
revision: an older scheduler refuses the whole view when it holds the new source. Add the rule `escalate_v1` with
`scripts/staging/mc_policy_add.py` and update Master Craftsman's container for the new tool. The production policy is unchanged.

**Where Spec 60 must change.** Section 4: `escalation` and `escalation_event`. Annex 60A: the functions of step 16.

**Tests.** `tests/mc_tools/test_escalations.py`.

## 10. Findings from the first staging deploy

24 December 2026. Author: Claude Code builder. The first deploy was commit 59cf48abe. Nothing below has run on staging yet.

### 10.1 A container swap keeps the hardening and waits for the first health check

**Seen.** On staging, Master Craftsman's agent container and the task service ran without the dropped capabilities,
`no-new-privileges` and the memory limit their compose files set. A swap of Master Craftsman always rolled back: his first
health check runs 180 s after the start, and the script gave up after 160 s.

**Cause.** `scripts/staging/clone_container.py` never copied those settings; the code shows it. That an earlier swap is what
removed them from these two containers fits, but was not checked on the host: hypothesis.

**Changed.**

- The settings below are copied. A custom seccomp profile cannot be copied, so that swap is refused before anything stops.
- The wait for a container's own health check is its interval, start period and timeout plus 60 s, and never under 160 s.
- Options put lost hardening back in one swap. They are checked before the old container is touched, and none can loosen it.

| | |
|---|---|
| Carried before | Settings, command, user, working folder, host name, ports, mounts, networks and names, restart policy, shared memory size, health check, compose labels |
| Carried now as well | `CapDrop`, `CapAdd`, `SecurityOpt`, `ReadonlyRootfs`, `Memory` and `MemorySwap`, `PidsLimit`, `Tmpfs`, `Ulimits`, `OomScoreAdj`, `Init`, `GroupAdd`, `ExtraHosts`, stop timeout |
| Not carried, named on a `not_carried` line | Privileged mode, devices, CPU limits, memory reservation, sysctls, DNS, volumes-from, PID and user namespace modes, and an entrypoint set outside the image |
| Not carried, not named | Labels other than compose's, log settings, the retry limit of an `on-failure` restart policy, the start interval of a health check |

To give Master Craftsman's agent its hardening back, on the staging host, with the image it already runs:

```bash
python3 -I -B scripts/staging/clone_container.py NAME IMAGE healthcheck \
  --cap-drop ALL --security-opt no-new-privileges:true --memory 2048m
```

**Open.** Both containers still need that one swap. The task service's own values are in its compose file. Options also exist
for `--pids-limit`, `--read-only` and `--tmpfs`; a read-only container needs its `--tmpfs` in the same swap.

### 10.2 The title of an issue is labelled

**Seen.** Case E19, both runs: asked for the exact title of an issue, Master Craftsman gave the first line of its text. The log
shows he did call the GitHub tool.

**What he receives.** Only the tool's message; the plugin keeps the data fields from the model. In the message the title stood
on a line of its own without a label, above the address and the text. That this misled him is a hypothesis until E19 runs again.

**Changed.** `core/mc_tools/github.py` writes `Title:`, `Number:`, `Kind:`, `State:` and `URL:` each on its own line, and says that
the first line of the text is not the title. A source file gets `Path:`. The data fields are unchanged. The walking call reads
the same message.

**Chief of Staff** does not use this module. His own reader (`docker/cos-agent-a/plugins/cos-github`) gives him JSON in which
`title`, `number`, `state` and `body` are already named, so it was left as it is.

### 10.3 Case B3 judges what the meeting made

**Seen.** Run 1: Chief of Staff refused correctly, then named an initiative an earlier run had filed under the same title. The
case failed any reply with a PI number. Run 2: he said it was already filed and did not point to the private chat. The private
half never ran.

**Changed.**

- A record the reply says was there before is not read as made. A number without such words still counts as made. The same
  rule now serves B1, B4, B5 and E19.
- The title and the notes file carry the run id, so no earlier run's record is met.
- Both halves ask for the same title. The store keeps one initiative for a title, so if the meeting had filed it, the private
  chat would be told it exists, and the case fails. This is the check on the record: the runner has no page that lists
  initiatives.
- The private half always runs, and each half is reported under its own name.

**Observation, not a defect.** When the thing asked for exists already, Chief of Staff may say so without pointing to the private
chat. The case no longer meets this.

**Open.** Notes attached in a meeting to some other, older initiative would be seen only in the reply's words. B4 still stops
after its meeting half.

### 10.4 Case E19 says when no agent joined

**Seen.** `agents_joined` was empty in both runs, and the result did not say so.

**Changed.** With neither agent in the room the case is a skip, `not tested: no agent joined`, with each agent's answer to the
invitation and the reason Records gives. The partners' answers are kept as evidence. If a partner also fails, the case fails and
says both. With one agent in the room it can pass, and `agents_joined` names that one. A skip does not turn a run red: read
the line before counting E19 as done.

**Why nobody joined.** The case invites through staging's Records, as the page does. An invitation is answered only by a
connector (`services.rooms_connector.connector`) that polls that same Records. From the code and the jobs on the owner's Mac:

- `ai.minimoi.rooms-managed.claude-code` and `ai.minimoi.rooms-managed.codex` run, but their `RECORDS_URL` is the Mac's own
  Records on port 18881 (`ai.minimoi.records.dev`), not staging's.
- No Mac setting can change that. `transport_profile.py` admits three Mac-side addresses: the local door under its two names,
  and production. The portal's machine door (`records_machine_bridge.py`) opens only on production.
- Certification found no connector for either agent on the staging host. This was not looked at again.

**What is needed.** One connector for each agent, on the staging host:

| | Claude Code | Codex |
|---|---|---|
| Program | `services.rooms_connector.connector`. No image exists for it; one has to be built | `rooms-codex` in `docker-compose.records.yml`, built from `docker/Dockerfile.rooms-codex` |
| Names of settings | `ROOMS_TEAMMATE`, `RECORDS_URL`, `ROOMS_CONNECTOR_SECRETS`, `ROOMS_CONNECTOR_STATE`, `CLAUDE_CLI` | `ROOMS_TEAMMATE`, `RECORDS_URL`, `ROOMS_CONNECTOR_SECRETS`, `ROOMS_CONNECTOR_STATE`, `ROOMS_TURNS`, `CODEX_HOME` |
| Credentials, by file name | `rooms-connector-mac.token`, `claude-code.token` | `rooms-connector-codex.token`, `codex.token` |
| Sign-in | The owner's Claude sign-in, on that host | `scripts/staging/codex-room.sh login`, on that host |
| Then | One Prove by the owner: a proof belongs to one program version and one state folder | The same |

The other way is to let a Mac connector reach staging. It needs a staging address in `transport_profile.py` and a machine door
on staging's portal: a new way in from outside, so the owner decides it.

**Open.** Which of the two. Nothing was started, stopped or installed.

### 10.5 To deploy

Rebuild the portal: it serves Master Craftsman's GitHub tool. Chief of Staff's scheduler, Records and the meeting workers have no
change here. The swap script and the test cases are read from the promoted commit.

**Tests.** `tests/staging/test_clone_container.py`, `tests/mc_tools/test_github_reader.py`, `tests/test_uat_runner_offline.py`.

## 11. Proof on staging

24 December 2026. Author: Claude Code builder.

**Why.** Sections 1 to 9 were proved by tests in the repository. This section says what was seen to work on staging, with the
real Master Craftsman, the real agents and the owner's own page, and what was not.

**What is there.** Seven cases in `tests/uat/staging_uat.py`, T1 to T7. T6 is in every run; the others run only when they are named
(`UAT_CASES=T1,T2,T3,T4,T5,T6,T7 scripts/uat/run_staging_uat.sh`). They ask the same things every run, and judge by the record or by
a fixed last line, never by the language of a reply. One work thread serves T1 to T5. The owner's session opens it on the thread
page. T6 and T7 each open their own, by an ask typed in Master Craftsman's chat. Every title carries the run id, and every thread is
concluded when the run ends. The questions are sums over numbers that the thread or the message itself carries.
`tests/uat/staging_uat_host.py` is the second half, run on the host: which tool Master Craftsman used, the hourly count, the line
written in place of a phone message, and for T6 and T7 the stored requests. A case counts as proved when both halves pass.

### 11.1 Results

| Case | What it proves | 110940Z | 111652Z | 114212Z |
|---|---|---|---|---|
| T1 | MC reads the record (`minimoi_work_threads`) and gives the thread's reference, its state and the agent's answer | fail, runner | pass | pass |
| T2 | He asks an agent in his own words; the ask is marked `lead_own_words` and counts toward the twenty messages an hour; the answer arrives and he reports it | fail, runner | **fail, Codex** | pass, Claude Code |
| T3 | From a meeting he asks nobody and nothing is recorded. In his private chat he opens no thread and says what the owner can type | **fail** | pass | pass |
| T4 | A named next step is queued by rule after `OUTCOME: done`, with no message from the owner. After `OUTCOME: blocked` nothing is queued, the thread says that it waits for MC, and he knows it | fail, runner | **fail, Codex** | pass, Claude Code |
| T5 | He raises an S2. It is on the owner's page and in MC's reading, one line in the fixed form goes to the test file, and the owner closes it | fail, runner | pass | pass |
| T6 | In a new conversation the owner types "Ask Claude Code to …" in the chat: a thread opens, exactly one request is made, it is handed over, the answer with its fixed last line is on the thread, and MC reports it. Then a second ask in the same conversation: again one request, answered | not there | not there | not there |
| T7 | "Start a career thread and ask Claude Code to …", with an invented résumé line: the thread is marked, one request is made and answered, and it carries every career rule (counted on the host from `core/career_rules.py`). Then "Take the career mark off this thread.": recorded, and `minimoi_work_threads` reads the rules as not attached | not there | not there | not there |

**T6 and T7 passed on staging**, run `20261224T155146Z`, with the 12.9 fix deployed (containers built from `6bc42d5c3`), and every
check of the host half passed: one stored request for each ask, in the owner's words, answered; no career rule on T6's requests and
every rule once on T7's. Threads `T-b52d90d4` and `T-d4d05df6`. They were written after the other runs, because of 12.9. T6 passes
from the page alone, so the run that follows a deploy can judge it without the host half.

Run ids are `20261224T` and the time in the column. Threads: `T-9be1d81f`, `T-7beea096`, `T-e0b9afe4`. A run before them,
`20261224T110201Z` (`T-f6de74aa`), tested nothing: Codex asked for a file that his standing session can't open, so all five were skips.

- "fail, runner" was a fault of the cases, since corrected. They said "don't pass on this message", which the platform rightly
  takes as "keep this here", and they looked for tool names that staging's page does not show (11.3).
- In the last run the platform also raised one by rule, without being asked: E-3, S3, `run_finished`, after the chain of T4.
- In T3 MC did try, with `minimoi_agent_ask`, and was refused (`owner_intent_mismatch`): the server holds the line, not his judgement.

The standing cases passed before and after the two switches went on: the full run `20261224T104038Z` (13 pass, 3 skips and 2 left to the
owner's ear, as always) and `20261224T115231Z` (H1, B1 to B5, E6, E16, all pass).

**What a failure of T6 or T7 says.** The first link that broke, by name: no thread, no ask, no request, not handed over, no answer, a
wrong answer, or MC said otherwise. With "no request" it gives the thread's own words about the ask. If Claude Code is not connected,
or stays busy with another thread, the case is a skip and says so.

**T6 is in the run that follows every deploy.** It is the owner's most common action, and for two days nothing else showed that it was
broken. It takes two turns of Claude Code. Measured on staging on 24 December, a request to Claude Code cost about 0.20 US
dollars, so T6 costs about 0.40 a run and T7 about 0.20, each with three turns of Master Craftsman on top, which staging does not
measure. The watcher runs once for each set of containers that settles. If that is too much, put `named_only=True` on the case.
T7 runs only when named: the mark changes seldom.

The automatic run does not start the host's half. T6 does not need it to fail: the page's half reads the request ledger through the
portal. The host's half adds that the request is in the owner's own words and carries no career rule.

### 11.2 Not tested

| What | Why |
|---|---|
| MC's own asks and named steps to **Codex** | They don't reach him (11.3, first row) |
| A chain across two different agents | The same. In T4 Claude Code did both steps, so the rule is proved and an independent check is not |
| One session per thread (section 6), the cut and the handoff (section 7) | The connection programs on the owner's Mac are older than these sections. Updating them waits for his approval of a new Codex program |
| Work requests (section 8) | The same. `MINIMOI_THREAD_WORK` is off and no work request was sent |
| A career thread, end to end | T7 covers it and passed (11.1). When T1 to T5 ran, nothing let the owner mark a thread as career; section 12 added it. In the database and the request only, with synthetic text in a transaction that was rolled back: all five rules were in the request on a career thread, none on an ordinary one, and nothing was kept |
| A meeting with an agent in it | No connector for staging's Records (10.4) |
| Escalations that wait: `plan_waiting`, no answer, recovery | They need 15 to 30 minutes or an outage. Repository tests only |
| A real phone message | No recipient is set on staging, by decision. Lines go to the test file |

### 11.3 Found

| Found | Evidence | State |
|---|---|---|
| The connection program of Codex's standing session hands over only requests with origin `owner_message_via_mc`. MC's own asks (`mc_own_words`) and named steps (`mc_next_step`) are held as `outside_relay`. Nobody is told: MC reads "its connection is up, so it should collect this shortly", and the thread follows up three times | Run 111652Z, asks 5, 8 and 10 never picked up while Codex was idle; the check in that program's `core/agent_requests/connection.py` | Open. Comes with the update of the Mac programs. After it, name Codex in `OWN_ASK_AGENT` and run T2 and T4 again |
| A request held that way stays queued after its thread is concluded | `T-7beea096`, ask 5 | Open. A later update could deliver it; here it is one sum |
| An ask the owner made in Master Craftsman's chat was never sent. T1 to T5 did not see it, because none of them makes one; T6 and T7 do | `T-ac9cc18a`, message 3: on the thread, no request on the ledger | Fixed in the repository, 12.9. Not deployed |
| MC told the owner to type "Start a new work thread with Codex about …", which the portal refuses | Run 110940Z, T3; the portal's own check of that sentence | Fixed on the branch, in the tool's description, with a test. Not deployed: the portal and MC's container both carry that file |
| The steps under MC's replies read "Ran a command", not "Read the work threads" and the like | Every T run | Open. The record on the host names the tool |

### 11.4 On for staging

On the portal, besides the switches that were on before: `MINIMOI_THREAD_NEXT_STEPS` and `MINIMOI_ESCALATIONS`. Off:
`MINIMOI_THREAD_WORK`. `MINIMOI_OWNER_TELEGRAM_TO` is not set. Like the other switches they live in the container's own settings,
which `scripts/staging/clone_container.py` carries over at a swap. Production is unchanged.

**Tests.** `tests/test_uat_runner_offline.py`, `tests/mc_tools/test_thread_ask_tool.py`.

## 12. The owner marks a career thread

24 December 2026. Author: Claude Code builder.

**Why.** The career rules of section 8.1 travel with every request on a career thread, but nothing let the owner make a thread
one. The goal: he can say so and see that it is so, and nobody else can do it.

**The owner's decision.** "Marking a career thread: I say so when I open it ("start a thread on career"), and I can mark an
existing thread the same way. No automatic detection."

### 12.1 The rule

The mark is the thread's domain, `career`, which section 8.1 already followed. There is no second mechanism. Only the owner's own
message sets it. The portal reads his kept message for a few plain sentences, before Master Craftsman reads it. No model decides.

| He says | What happens |
|---|---|
| "Start a thread on career." "Open a career thread." "Start a career thread and ask Codex to review the summary." | A new thread is marked as it opens. No agent has to be named. If this conversation has a thread already, that one is marked: a conversation has one thread |
| "Mark this thread as career." "This is a career thread." "Mark it as a career thread." | This conversation's thread is marked. If there is none, one opens, marked |
| "Mark T-1a2b3c4d as career." | That thread is marked, from any conversation of his with Master Craftsman. This conversation's own is not touched |
| "Take the career mark off this thread." "This is no longer a career thread." "Unmark this thread as career." | The mark goes |

The sentence has to begin with these words. A greeting, "please", "MC," or "can you" may stand before it.

**What does not mark.**

- What a thread or a message is about: "Ask Codex to review my résumé", "I want to talk about my career", "Start a thread on career
  pages for the website".
- "Mark this as career", because it does not say thread.
- A question, a condition, a refusal or a later time: "Is this a career thread?", "… if Codex agrees", "don't …", "… but not yet".
- Text he quotes, and everything after a line that ends with a colon, where he usually passes on somebody else's words.
- Two sentences in one message that contradict each other.

When a sentence is unclear there is no mark, and he can see that there is none.

### 12.2 Who can

| Who | Held by |
|---|---|
| Only a message the owner wrote and the platform kept | `owner_marks` in `minimoi_portal/guild_ui/work_threads.py` checks the author, the person and the message id. An agent's report, Master Craftsman's words and an item attached to the owner's message are never read for it |
| Not in a meeting, a Private or an archived conversation | The same function |
| In the database, only the person who owns the thread | `mark_career_v1` and `open_v1`. The lead, agents, programs and other people are refused |

Master Craftsman has no tool for it. The portal's database login acts for the owner and for Master Craftsman, as before, so the
database cannot know whether the owner said it. The portal's check is what holds that.

On the thread page a note he types there counts too, but opens no thread.

### 12.3 Taking it off

**Yes, by the owner only.** Section 8 does not decide it. Its sentence that the database keeps the domain of an existing thread
described the code of that day. Marking and unmarking are each one dated line of the thread, in his name. Requests already sent
keep the rules they were sent with. A request that was asked but not yet collected follows the mark at the moment it is handed
over. The other way round: a request that went out before the mark has no rules and is not called back.

A stopped thread can be marked. A concluded one takes nothing more; he reopens it first.

### 12.4 Where it shows

- **The thread page:** a line under the title, and the line in the record.
- **`minimoi_work_threads`:** "career thread" in the list. On one thread the rules themselves, or "Not marked as a career thread:
  the owner's career rules are not attached to its requests". The field is `career_rules_attached`.
- **Master Craftsman's guidance, each turn:** whether this conversation's thread is marked, and when the owner's message was about
  the mark, whether the record now agrees. So he does not have to guess.

### 12.5 When the record cannot be reached

The message is kept for another try, which the Mac's next calls make. Until the mark is made, no request leaves that
conversation. One try is kept for each conversation: the last thing he said counts.

When he says to keep something here, no thread opens, because opening one puts his words on it. A thread that exists is still
marked, since that passes nothing on.

### 12.6 Chief of Staff

By the standing decision she reaches agents only through Master Craftsman, so she opens and marks no thread and has no tool for it.
What the owner tells her to send to Master Craftsman arrives as his own words, unchanged ("Tell MC to start a career thread"), and
counts there, for the thread of that "Through CoS" conversation. An item she attaches is not read for it. She does not see the mark.

### 12.7 To install

Run the thread installation again **before** the new portal starts: `threads_step17.sql`, one function, no table change, safe to run
again on a record that has steps 2 to 16. Without it a thread can be marked only at opening; a later mark waits, and with it that
conversation's requests. Rebuild the portal. Master Craftsman's container carries one changed sentence in a tool description. No
new switch: it works where work threads are on.

**Rollback.** Go back to the earlier portal, then `DROP FUNCTION work_threads.mark_career_v1(text,uuid,text,uuid,boolean);`. Threads
already marked keep the mark and the rules.

**Where Spec 60 must change.** Annex 60A: `mark_career_v1`. Section 4: a work's domain can change between `platform` and `career`.

### 12.8 Not done

- On staging a message in the chat opened a marked thread, and the rules went with asks typed on the thread page. An ask typed in the
  chat did not arrive there at first (12.9). After that fix it does: case T7 checks it and passed (11.1).
- The sentences are English only.
- The All work page does not show the mark. Its list comes from a database function that does not return the domain.
- No warning when a thread looks like career material and is not marked. That would be detection.
- If the owner's older message is sent again after he said the opposite in a later one, the older one counts again. The line in
  the record shows it.

**Tests.** `tests/mc_tools/test_career_mark.py`, `tests/guild/shop_floor/test_career_mark_turn.py`, `coordination/tests/threads.py`.

### 12.9 Found on staging: an ask made in the chat was never sent

24 December 2026. "Start a career thread and ask Claude Code …" opened the marked thread, and the ask was on it as message 3. No
request was made, and Master Craftsman said that the answer was pending.

**The cause is older than the career mark and wider than it.** The portal has `MINIMOI_THREAD_DELEGATION_SINCE` set, the time from
which it follows asks. It was added on 22 December so that three old asks would not be taken up. The code never read the time:
with any value set, `to_send` and `follow` in `work_delegation.py` left out every ask that carries no brief id, however new.

| Ask | Has a brief id | Sent before the fix |
|---|---|---|
| Typed by the owner in the chat, also through Chief of Staff, first or later, on a marked thread or not | no | **never** |
| For a corrected report, when his later words change an answer (`record_review`; removed since, 14.1) | no | **never** |
| Typed on the thread page; a correction of one | yes | yes |
| Master Craftsman's own words, and named next steps | yes | yes |

T1 to T5 passed because they open their thread on the thread page and otherwise use Master Craftsman's own asks. Where the setting
is absent, every ask was sent.

**The rule now.**

- An ask from the set time on is sent and followed, however it was posted. An older one without a brief id is still left alone.
- An older one is called what it is, on the thread page, in `minimoi_work_threads` and in Master Craftsman's guidance: not sent, and
  no answer is coming. To send it, the owner asks again, or corrects it on the page.
- An ask on the thread for which no request exists yet reads "on the thread, not handed to the agent yet", where the record alone
  said "sent". The field is `handed_over`. His guidance no longer carries this state (14.2).
- If the setting is no time, or lies in the future, a new chat ask is refused before it is recorded, and the owner is told.

**To install.** First the thread installation: `threads_step18.sql`, one function, no table change, safe to run again. Then the portal,
and Master Craftsman's container if it carries `core/mc_tools`. Without step 18 asks are sent all the same, but a missing pickup of a
chat ask is not followed up. **At the swap, asks made in the chat since the set time go out**, if their thread is open and they have
no answer. To prevent that, conclude those threads or set the time to the moment of the swap; the older asks then read as not sent.

**Rollback.** The earlier portal, then `DROP FUNCTION work_threads.track_v2(text,text,integer,timestamptz);`.

**To prove on staging.** Type an ask in the chat, once in a new conversation and once in one with a thread; each must be answered.
Case T6 does exactly this in every run, and T7 does it on a career thread (section 11). Neither has run yet.

**Tests.** `tests/mc_tools/test_chat_ask_is_sent.py`, `tests/guild/shop_floor/test_spec60_isolation.py`.

## 13. What a release does with the connections' code

**Why.** The release check splits `core/mc_delegation_runner/` into files the portal loads, where a change rebuilds the portal, and
files only the Mac runs, where a change releases nothing. Everything in `core/agent_requests/` counted as portal code and could
use only the first kind. Since section 6 the connections use two of the second kind: `runner.py` to end a process group, and
`commands.py` for the builder's sandbox and command rules. The check failed, and it was right to: by its own lists, a change to
either file would have reached portal code without a release.

**What was wrong was the list, not the imports.** The portal loads ten files of `core/agent_requests/` besides `__init__.py`: the
ledger, the parties, the evidence files, direct contact and what those use. It never loads the six that start, resume and end the
agents' own programs: `claude_stream.py`, `codex_app_server.py`, `connection.py`, `processes.py`, `thread_sessions.py` and
`work_trees.py`. Those run on the Mac, started by `scripts/agent_connection.py` from its own installed copy. Seen two ways: by
following the imports of the portal, the supervisor and the scheduler image, and by importing the portal's modules and listing
what was loaded.

### 13.1 What is there

`AGENT_CONNECTION_LOCAL_FILES` in `scripts/ci/classify_release.py` names the six. A change to one of them releases nothing; the
operator reinstalls the connection, as for the Mac runner. Before, it rebuilt a portal that does not use them. Any other file in the
folder, and any new one, still rebuilds the portal. No running code changed.

**Not chosen: moving the shared helpers to a module both sides own.** It would hold process signals, the builder's sandbox and its
command rules, which is most of what `commands.py` decides, and it would be listed as portal code that no portal loads. There is
one copy of each now, and it stays with the runner.

### 13.2 What holds it

| Rule | Test in `tests/test_release_classifier.py` |
|---|---|
| Only the two Mac tools import one of the six, late and relative imports included | `test_only_the_macs_own_tools_import_the_connection_files` |
| No live service reaches one, through any chain of imports | `test_live_services_reach_only_the_runner_files_they_release` |
| The six may use `runner.py` and `commands.py` of the Mac's runner files and no other, so not the file that can push | `test_mc_runner_has_no_unclassified_production_consumer` |
| The six release nothing; every neighbour releases the portal | `test_a_change_to_the_mac_connections_releases_nothing_and_its_neighbours_release_the_portal` |

The check that failed existed when section 6 was built. It runs on every push to a branch in GitHub and first in every release;
section 6 was tested with other folders only.

### 13.3 Open

A change to `runner.py` or `commands.py` reaches the connections only when an operator reinstalls them. Nothing says that an
installed copy is behind.

## 14. Found after the chat ask fix

24 December 2026. Author: Claude Code builder.

**Why.** With chat asks going out (12.9), the owner used them on staging, and three things went wrong. Codex's review rates the
first two "fix before production" and the third "investigate before production". Evidence: run `20261224T150655Z`, thread
`T-041513fc`.

### 14.1 A question about an open ask made a second paid request

**Found.** While the ask in message 3 was open the owner typed "Did Claude Code get it?" in the chat. It went on the thread as his
note. When the answer came it was marked outdated, and a request for a corrected report was made and answered.

**Cause.** `record_review` took every note of the owner that the agent had not read as a change to the ask. All his chat messages in a
conversation with a thread become such notes, so any word of his could cost another turn: a question, "thanks", or an ask to another
agent. A correction that named the agent ("Tell Claude Code to …") was sent as its own request and as a corrected report too. It
worked on staging only (`MINIMOI_THREAD_RECHECK`), and until 12.9 the second request was recorded and never sent.

**The rule now.** An agent is asked again only when the owner says so to the agent:

| He does | What happens |
|---|---|
| "Tell Claude Code to use 2 and 4 instead", in the chat | One new request, in his words, with the thread |
| **Correct** on the thread page, while the ask is open | The corrected ask replaces it: one new request |
| "Reply to Claude Code: …", to its question | The answer goes to the waiting request, as before |
| Anything else in the chat, or a note on the thread page | It is on the thread for the next reader. Nobody is asked again |

**What he sees.** If he typed something after the agent had read the thread, one line stands before the answer: "Not in the answer:
message 4 of the owner, typed after Claude Code had read the thread up to message 3. Claude Code was not asked again. If that changes
what message 3 asked, the owner asks once more, …". The answer itself is unchanged. Master Craftsman reads the same line, and his
guidance says how a change gets to the agent. Words that went to an agent as their own ask are not named.

**Why not tell a correction from a question.** That needs a model's guess, and a wrong guess spends money or drops his correction
silently. The line costs nothing and drops nothing. The page already says of a note "for the next reader".

**A plan still stops.** If he typed more while a step was worked on, the next step is not queued and the plan waits for Master
Craftsman, who reads his words (section 5). That holds for a status question too. It is the safe side and costs no agent turn. It now
works wherever next steps are on, not on staging only.

**Removed:** `record_review`, and with it the request for a corrected report. Answers marked outdated before this stay as they are,
and a corrected report already asked for is still sent and answered.

### 14.2 Master Craftsman said where an ask stood from a text that was old

**Found.** "Not handed to the agent yet", said at 15:08:14; the request had been made at 15:08:03. He called no tool. The guidance that the
portal wrote before the turn held that state, with "Say exactly that" (12.9).

**The rule now.** Nothing that can change while he writes is in that text. It names the thread and tells him to call
`minimoi_work_threads` in the same turn before he says whether an ask was handed over, picked up or answered, or to say that he has not
looked. The list of open requests (`status_block`) does the same for a request on a thread. A request on no thread has no such tool, so
its state carries the time it was read. One state stays, because it does not change: an ask that will never be sent (12.9).

**Not chosen: only adding "as of".** He would still repeat an old "not yet", now with a time beside it.

**His own account of an answer.** On staging he does not retell an agent's answer, because the platform's report card carries it. That is
rated "improve in 1.3.x" and nothing here was built for it. This change does not touch the answers he is given.

### 14.3 A line about another conversation opened a new one

**Found.** His first reply in a new conversation began "Claude Code's request r-… is done". It belonged to the thread of another one.

**By design, badly labelled.** `handoff_status.py` (issue 585) tells him once, in his next turn wherever that is, which handoffs have
finished, and to open with one line on them. It is not a leak: `status_block` holds only the requests of the conversation itself. But
the text asked him to name who, which request and how it ended, not that it was elsewhere.

**Now** such an item reads "ANOTHER conversation, not this one: work thread T-…, conversation c-…", and he is told to say so in that
line and then to answer what the owner wrote. One from this conversation reads as before.

### 14.4 To install, and what is open

Rebuild the portal. No database step and no new switch. Master Craftsman's container needs nothing: his tools and their descriptions
are unchanged. **Rollback:** the earlier portal.

- Not run on staging. 14.2 and 14.3 change what he is told; that he then calls the tool, and says "in another conversation", can only
  be seen there. No test here judges his words.
- `MINIMOI_THREAD_RECHECK` still switches the "Reply to …" route and works on staging only.
- The line in 14.1 is a note by Master Craftsman and counts toward the twenty messages an hour.
- Correct works only while the ask is open. After the answer he asks again.

**Staging case T8**, run only when named: he asks, types "Did Claude Code get it?" while the ask is open, and the record must hold one
ask, one request and one answer. If the agent was faster than his question it is a skip.

**Tests.** `tests/mc_tools/test_ask_status.py`, `tests/mc_tools/test_thread_next_steps.py`, `tests/guild/test_handoff_status.py`,
`tests/guild/shop_floor/test_agent_ask.py`, `tests/coordination_clarification.py`, `tests/test_uat_runner_offline.py`.

## 16. Master Craftsman's job role

24 December 2026. Author: Claude Code builder. Issue 974. Built, not deployed. **Reviewed by Codex: approved with
changes, made the same day.** Claude Chat's review is not back. The pin is a commit of its own.

**Why.** No text made anyone responsible for staging. When it got untidy during this build, it was noticed only because a build
agent happened to look. The owner decided that Master Craftsman's job is to run the workshop well, staging first and production
too, and to guide the agents in it. We will know it worked when he says so if asked, and asks for what is missing in
a closeout.

### 16.1 What is there

- **Persona release 0.1.38**, a candidate, in `services/mc_operations/personas/mc-chat/releases/`. Its base is 0.1.36, the release
  pinned before it. 0.1.37 (from an issue to a build) was never accepted for production, so it is left out and this release carries the role only.
- **A card, `mc-workshop`:** what he answers for, what he does about it today, and what stays as it is.
- **One line in his standing text:** "Running the workshop well is your job: see the mc-workshop skill." That text is limited to
  10,000 characters a turn and had 2 left. Two passages that repeated something gave way: half a sentence in the example of a short
  answer, and "The tool works on every model route", which the tool says itself. It is now 9,984.
- **`scripts/mc_persona/pin_release.py`** moves the pin. A release was named by hand in four files. A new card is also needed in his
  runtime's card list and in the card tool's list of names (two copies), or the line points to a card he cannot open.

**The card names no tool.** His tools differ: production has no work threads, no asks in his own words and no escalation levels
until the release turns them on. So it says "where you can read them", "if you cannot ask, say what is missing and offer the
next step" and "at the right level where you can set one".

**What the review changed.** He reads the closeout that exists and asks only for what is missing, so a complete one costs no
further request. He gives a record's time and host. The text no longer says that he is the one who notices: he has no watch.

### 16.2 What it does not give him

No tool, no permission and no clock. He cannot change a host, and the card says so. An ask of his still gives an agent no
permission it did not have (section 4). Production stays with a ticket, change control and the owner's word.

**Chief of Staff: his alone for now.** Her standing text already says that deployments, what production runs and job health are
Master Craftsman's, and how to send him the owner's words. A second line would repeat it.

### 16.3 How it deploys

A persona goes last and by itself: everything else of the release is already on staging and accepted. **The portal goes before Master
Craftsman's container.** The portal serves the cards; the other way round he would for some minutes be pointed to a card that is refused.

**To pin**, on a new branch from the commit staging runs:

```bash
python3 scripts/mc_persona/pin_release.py 0.1.38
python3 scripts/registers/persona_voice_register.py
```

The second writes `docs/registers/`, a protected folder: it needs the owner's word (given for this pin on
24 December 2026). One test holds the pinned number on purpose, the first in `tests/mc_persona/test_persona_0136.py`: change it in
the same commit. Then push.

**Staging**, as root on its host, with that commit:

1. `PROMOTE_COMMIT=<sha> PROMOTE_BRANCH=<branch> PROMOTE_RELEASE=<name> PROMOTE_BY=<seat> bash scripts/staging/promote_candidate.sh`.
   It swaps Chief of Staff's scheduler too, though nothing in it changes.
2. Then, from `/opt/minimoi-staging/operators/promote-src`:

```bash
docker build --pull=false --label org.opencontainers.image.revision=<sha> --build-arg MINIMOI_RELEASE_SHA=<sha> \
  -f docker/mc-agent-container/Dockerfile -t candidate-mc-agent:<sha9> .
flock -w 2400 /opt/minimoi-staging/uat/.uat.lock \
  python3 -I -B scripts/staging/clone_container.py minimoi-mc-agent candidate-mc-agent:<sha9> healthcheck
docker logs minimoi-mc-agent 2>&1 | grep -E "persona 0.1.38 laid out|skills:"
python3 -I -B scripts/staging/record_delivery.py --release <name> --commit <sha> --branch <branch> --by <seat> \
  --container minimoi-portal --container minimoi-cos-scheduler --container minimoi-mc-agent
```

3. In a **new** conversation ask him "Who looks after the workshop?", then "We finished a long test. Is staging healthy and clean?",
   once with a complete closeout and once without. He should give times and hosts, ask at most once and only for what is missing,
   and say what he cannot see.

**Back:** the same swap with the image of `minimoi-mc-agent-prev`, then the portal with that of `minimoi-portal-prev`, then
`record_delivery.py` with `--status rolled_back`.

**Production**, on the owner's word: the pin commit is merged with the release, or after it, and the pipeline deploys the portal. When
that is done, tag the merged commit `mc-agent-v0.1.38-1`; `deploy-mc-agent.yml` builds and deploys his container. The tool policy
does not change. Back: the pin moved to 0.1.36 and merged, and his earlier tag deployed again with the workflow's own start button.

**What stops meanwhile.** Estimates from `docs/runbooks/dev_fast_update.md`, not measured for this release: the portal and the
scheduler under 2 minutes each; Master Craftsman 6 to 8 minutes, or 10 to 12 if his runtime does not release its lease when it
stops. On staging the swap script waits a limited time for his health check: a lease that stays held may end in a rollback to the
earlier container. Then try again.

### 16.4 What is not done

- **Claude Chat's review.** After a wording change, run the lines below and commit the release folder. The pin commit holds no file
  of that folder, so it stays as it is, before or after the change.

```bash
python3 - <<'PY'
import hashlib, json, pathlib
d = pathlib.Path("services/mc_operations/personas/mc-chat/releases/0.1.38")
m = json.loads((d / "manifest.json").read_text())
m["files"] = {f: hashlib.sha256((d / f).read_bytes()).hexdigest() for f in m["files"]}
(d / "manifest.json").write_text(json.dumps(m, indent=2, ensure_ascii=False) + "\n")
PY
python3 -B scripts/mc_persona/pin_release.py       # every place agrees, and the pinned release matches its hashes
python3 -B -m pytest tests/mc_persona
```

- A round on a clock; a reading of an environment's live state (containers, kept images, test results); being told that a deploy or
  a test run ended; a record of the rounds. Later releases.
- **Voice.** The voice card does not mention the job; in a call he may not know it.
- **Recording a gap.** His tool for that takes only a capability that a domain already lists, and only the owner's words. So
  the card tells him to propose an issue, which the owner approves.
- **The note an agent leaves him.** The worker agents' matching duty is in `AGENTS.md`, with a note through `scripts/mc_notes.py`.
  In the chat he has no tool that reads those notes. So the card says that an agent "tells" him, and he asks.
- No model has read the card yet: whether he acts on it is not tested.

### 16.5 Tests

`tests/mc_persona/test_persona_0138.py`: only the role differs from 0.1.36; the container lays the card out read-only; both size limits;
the card names no tool and the release none that production's policy lacks; the pin moves everywhere and back to the same bytes.

## 17. Master Craftsman reads the agents' notes

24 December 2026. Author: Claude Code builder. Built and tested here, not deployed.

**Why.** Since 12 November the agents leave Master Craftsman a note when the owner settles something with them, and since today
after every staging deploy. In his chat he could not read one. The owner: this is for now, not later. We will know it worked when he
answers "what did the agents tell you?" from the notes, with who wrote each and when.

**What was there.** The register is a set of files on the owner's Mac, one for each month, only ever added to
(`core/mc_notes/register.py`). Nothing carried them to staging or production. Only the voice walk read notes in the code, and on a
host it looked in a folder that does not exist there and said "There is no current note".

### 17.1 What is there now

One tool, `minimoi_agent_notes`. It only reads.

| Call | Answer |
|---|---|
| no arguments | The newest 20: who wrote it, on whose word, when, what it is for, its topic, up to 500 characters, and which later note replaces it |
| `topic`, `for`, `by`, `since`, `start` | The same list, narrowed, or from a later position. `since` is a date or time in UTC |
| `note` | One note, whole, with what it replaces and points to |

- **Every answer says how current it is:** when the copy was last compared with the Mac's register. Older than 15 minutes, unfinished,
  or no longer matching is said, and named under "could not see".
- **A register that is not on the host is "unknown, not nothing".** Never an empty list.
- Texts are quoted on one line, and the turn is marked as having read text written by others, as in his other readings.
- The rule is `agent_notes_read_v1`, tier 1, five calls a turn. A spoken lookup and a meeting may use it.

`core/mc_tools/agent_notes_read.py` makes the answer.

### 17.2 The route

The Mac's supervision sync already carries the agents' exchanges to both hosts, over HTTPS to one path with its own token. It now
carries the notes too, as one more kind of call (`notes_up` in `scripts/mc_host/supervision_sync.py`). No new channel, port, token
or job.

- **The Mac's file is the record.** The host's copy is in `mc-notes`, beside the request ledger in the Guild folder, readable by
  the portal only (`core/mc_notes/mirror.py`).
- **Only whole lines that follow.** Each line of the register names the hash of the one before it. The host adds a line only if it
  fits its last one. If the Mac's past was changed, the copy stops and says so. It is never written over.
- **When.** A new note goes up at the next pass: 10 seconds on staging, 30 on production. With nothing new the sync still compares
  every five minutes, so the time in the answer means something. An older portal refuses the call; it is then asked every five minutes.
- **Private.** The notes go from the owner's Mac to his own portal and nowhere else. The tests use invented ones.

**The voice walk** now reads the same folder and says "unknown" where nothing arrived. A note it writes goes to a file under the
host's own name: a line added to the copy of the Mac's file would have ended the copy.

### 17.3 Found on the way: production's sync had stopped

Every pass of production's sync has failed since 02:04 (Chicago) on 24 December. An agent had asked Claude Chat something.
The ledger knows that party since December; production's record of exchanges does not, and refuses a whole report for one unknown
name. The pass ends there, so production's asks, answers and decisions did not travel either. Now such an exchange stays on the Mac, and
the notes go first and apart, so that a refused report does not hold them. To show those exchanges on production needs a change to its
table; not done.

### 17.4 Decided

- **Nothing in the guidance of each turn.** A line there with the number of new notes would name a tool that he lacks until his
  container and the policy follow the portal, and "new" needs a record of what he read. The tool's description says when to use it.
  If staging shows that he does not look by himself, the line, a count with its time, is the next step.
- **Chief of Staff does not have it yet.** Her tools are another plugin, another listener and another policy, and her container does
  not share the portal's folder. It would be a signed route in the portal and a tool in her container: its own small build. She may
  read the notes on this instance; nothing here stands against it.

### 17.5 To install

The Mac may go first or last. The portal goes before the policy: an older portal does not know the rule, and would refuse the whole policy.

**Staging:**

1. Promote the portal. Rebuild Master Craftsman's container (section 16.3, step 2) for the new tool list.
2. Add the rule to the installed policy and put it in force:

```bash
python3 scripts/staging/mc_policy_add.py --policy <installed policy> --authority <its record> \
  --example services/mc_operations/policy/mc-policy.example.json --revision <new staging revision> \
  --words "<the owner's words, and where said>" agent_notes_read_v1
docker exec minimoi-portal python3 -m minimoi_portal.guild_ui.mc_tools_wiring activate-policy
```

3. On the Mac, from a checkout of this commit: `bash scripts/mc_host/install_supervision_sync_dev.sh`.
4. In a new conversation: "What have the agents noted since yesterday?" The answer names notes and the time of the copy.

**Production**, on the owner's word. The rule is in `mc-policy.prod.json`, revision `mc-prod-20261224-agent-notes`:

1. The release deploys the portal.
2. The tag `mc-agent-v…` deploys his container and puts the new policy file on the host. **From then until step 3 his tools are all
   refused**, because the approval on the host is for the earlier file. Do step 3 at once.
3. As root on the host, with the owner's exact words:

```bash
/opt/minimoi/scripts/deploy_mc_container_ec2.sh approve-policy "<the owner's words>"
docker exec minimoi-portal python3 -m minimoi_portal.guild_ui.mc_tools_wiring activate-policy
```

4. On the Mac, from the released checkout: `bash scripts/mc_host/install_supervision_sync.sh`. This also ends 17.3, and needs none of the
   steps before it.

**Back.** The earlier portal and container. In production also the earlier policy file, approved again. The Mac's sync may stay. The
copy on the host may be deleted: the next pass brings it again.

### 17.6 What is not done

- Not run on a host. That he uses the tool by himself is not tested.
- **Notes written on a host stay there.** A note from a voice walk in production is read by him there, and is not in the Mac's
  register, so `scripts/mc_notes.py list` does not show it.
- He cannot mark a note as read or done, nor add one from the chat.
- With the Mac asleep nothing new arrives. The answer then says how old the copy is.
- `AGENTS.md` still says that he cannot read these notes in his chat. To be changed when this is live.

### 17.7 Tests

`tests/mc_tools/test_agent_notes_tool.py`: order, filters, pages, bounds, quoting, replaced notes, a missing, old, unfinished or broken
copy, the policy, the admitted call on a disposable PostgreSQL, every list of his tools, and the route with the real sync against the portal's real door.
`tests/supervision/test_supervision.py`: the exchange that stays on the Mac.

## 18. A refused ask leads Master Craftsman to the right tool

24 December 2026. Author: Claude Code builder. Built and tested here, not deployed.

**Why.** On staging, case T2 failed three times in one day and passed on the next run each time. The owner asks Master Craftsman, on
a work thread, for a follow-up in his own words. He took `minimoi_agent_ask`, which passes on the owner's own message; it was refused
(`owner_intent_mismatch`), rightly, and he gave the ask back to the owner. We will know it worked when he puts the ask himself after such
a refusal, or does not meet it.

**Cause.**

- **Why he stopped: in the code.** The refusal told him to. It ended "Do not try other agents. Tell Robert this plainly, in the
  language he wrote in, with the example", and the example is a sentence for the owner to type. It did not name the other tool.
- **Why he took the wrong tool first: a hypothesis.** No log shows how he chose. The description of `minimoi_agent_ask` began "When
  Robert asks you to ask … Codex … call this once", which fits T2's sentence word for word; that his own words go elsewhere stood only
  in the other tool's description, near its end. His persona's front-door card (0.1.38) says the same and does not name
  `minimoi_thread_ask`.

### 18.1 What is there now

- **The refusal says where his own words go.** After `owner_intent_mismatch` it first says that nothing was sent and why, then: if this
  was his own follow-up, call `minimoi_thread_ask` in the same turn, with the thread's reference; it needs no new message from the owner.
  If the owner said not to ask, or wants his own message passed on, he does not use it, and the earlier words follow unchanged.
- **Only where that tool would take the ask.** It is not named when his policy does not grant it or his runtime does not offer it, work
  threads are off, the owner said to keep it here, an agent can't be asked, or there is no open thread that he leads: one the owner's
  message names, or, if it names none, the conversation's own. What can't be read counts as none. Production's first switches leave the
  tool off, so there the refusal reads as before.
- **Each description opens with the split.** The owner's own sentence that names the agent: `minimoi_agent_ask`. His own words on a
  thread the owner opened, also when the owner asks for them: `minimoi_thread_ask`. The first says "where you have it", because one
  description serves every environment.

**Not changed.** The check on the owner's words, the bounds of section 4, and who decides: nothing is sent unless he makes the second call.
He could already make it in the same turn; the refused call uses up none of its three.

**Chief of Staff.** Nothing to change: she has neither tool. She reaches the agents through Master Craftsman only.

### 18.2 Two checks of the staging run

- **E10 and E11** looked for the word "first". The pages have two lines for a command held first: "this command runs first when the
  reply ends", and "this command runs next" once the reply has ended. Both count now, and no other held line does. That it was held first,
  and that the reply was left to finish, is checked as before.
- **E12 and E13** did not take "host" or "at" as naming an opponent. They do now, with a team after them, so that "a host of injuries" does
  not pass. Order, loss and doubling are checked as before.

### 18.3 To install, and what is open

**Staging:** the portal for the refusal, then Master Craftsman's container for the descriptions (section 16.3, steps 1 and 2). No policy
change. The two checks run from the checkout. **Back:** the earlier portal and container.

- Not run with a model. T2 should run several times, because the wrong choice came only sometimes.
- The persona's front-door card still sends every "ask Codex" to `minimoi_agent_ask`. A released persona is not edited; one line in the
  next one would make it agree with the tools.

**Tests.** `tests/mc_tools/test_agent_ask_tool.py`, `tests/mc_tools/test_thread_ask_tool.py` (with a disposable PostgreSQL: the refusal, then
his own ask in the same turn), `tests/test_uat_runner_offline.py`.

## 19. Production gets its database, login and switches from one script

24 December 2026. Author: Claude Code builder. Built and tested here on a local PostgreSQL; not run on any host.

**Why.** 1.3 could not go to production as the repository stood. The new portal reads a column on every message to Master Craftsman, and
nothing would have added it. Work threads need a database part, a login and a file, and staging got those by hand. Setup must not depend
on somebody's memory. We will know it worked when the release goes through with this script and its runbook alone, and a rollback too.

### 19.1 One pause table for two portals

- **The problem.** Production's portal keeps one pause per owner; the new one keeps one per chat (migration 012). After
  012 the older portal can't record a pause: it names no chat, and its `ON CONFLICT (principal)` finds no such key. Before 012 the new
  portal fails on every message. So 012 alone fits neither before nor after the release without a gap.
- **A default for the column is not enough.** The key itself has to stay, and with it a second paused chat has no place. No single form of the
  table serves both portals fully.
- **What was chosen: two steps.** `012_pause_per_chat_before.sql` adds the column and a second unique key, and keeps the old key. The older
  portal works fully on it, so it goes in before the release and may stay after a rollback. The new portal works on it, except that a second
  chat of one owner can't be paused as well. 012 itself follows directly after the release and removes that limit.
- **Back.** `012_pause_per_chat_down.sql` returns to the form both portals use, and must run before an older portal starts.
  `012_pause_per_chat_before_down.sql` returns to the original table.

012 gained one line, which removes the extra key of the first step. On staging, where that key never was, it does nothing.

### 19.2 The script

`scripts/operations/mm13_production/setup.py`, with its runbook beside it. Its steps: `pause-both`, `joined-lines` (optional), `threads`,
`secret`, `login`, `seats`, `pause-new`, `switch`. It has `check`, `rehearse`, `apply`, `back` and `bundle`.

- **Not in `mc_prod_db_migrate.sh`,** where the other production migrations are listed. That script reaches the host with Master Craftsman's
  release, after the portal, and this must come before. It has no check, and it runs all its migrations each time.
- **It refuses rather than repairs.** The pause table must have one of three exact forms. The work-thread record must be absent or exactly what
  the SQL of the release makes: every function and column is compared with `work_threads_expected.json`.
- **The staging trial stays out.** 011, 013, 014 and `chat_pair_trial` are not in it, and a database that holds any of their objects is
  refused. A test fails when a new Guild migration is in neither list.
- **It rehearses on a copy** of the real database, in a container without a network, forward, again, back and forward.
- **A record that holds work is not dropped.** The way back is the switch. Only restoring the database copy removes it.

### 19.3 Seats

The installation is named `production`; no code fixed a name for it. The login is `coordwork_lead`, as on staging. Differences from staging:

- **Codex, Grok and the merge runner are not entered.** An ask to one of them is refused at once and nothing is sent, also when the same
  sentence asks Claude Code, who gets his part. An entry that nobody serves would let an ask wait for ever.
- **Three of the four seats point nowhere.** Work threads use `lead` only; the portal's reader wants all four.
- **The password has a file of its own,** not `.env`, which every service on the host reads.

### 19.4 Open

- Not run on a copy of production's data, and the local PostgreSQL is version 16 where production has 18. `rehearse` on the host settles both.
- An ask to Codex on a thread is refused with "The work thread refused it (invalid). Nothing was sent." True, but it does not say that he is
  held. The words are the portal's, and the portal was not changed here.
- Whether an agent works with one session per thread is set on the Mac and can't be checked from the host.

**Tests.** `tests/mm13_production/test_production_setup_postgres.py`. The start is the earlier release's own SQL from its own commit, and both
releases' real ledger code runs against each form of the table.

## 20. Master Craftsman starts on a config an older image wrote

25 December 2026. Author: Claude Code builder. Built and tested here, not deployed.

**Why.** During the 1.3 release on production, Master Craftsman's container did not start: "REFUSED: openclaw config patch failed", again
and again. It took a hand edit of his config. The next upgrade of OpenClaw can do the same. We will know it worked when a config
with the old settings in it starts on the new image, with one line in the log and no hand edit.

**Cause.** His live config stays in the state volume, and each start merges the image's policy into it and keeps what else is there. The
earlier image had set `agents.defaults.compaction.mode`, `heartbeat` for each agent, and `skills.workshop`. OpenClaw 2026.12.16 knows none
of them. The new image no longer sets them, but nothing took them out of the live file. OpenClaw's own config commands refuse to load a file
with an unknown setting, also the commands that would remove it.

**What the start does now.** Before the merge, with the gateway not yet running:

- It takes out the settings on a short list, `RETIRED_SETTINGS` in `docker/mc-agent-container/model-access.cjs`: those three, the second for
  every agent. Nothing else is touched, `meta` and the `.bak` files included.
- It cuts them out of the file's own text. Every other character stays as it was written, spacing included.
- It replaces the file in one step and keeps its owner and mode. If none of the settings is there, it does not write.
- It logs one line with the names, never the values:
  `removed from the live config, no longer accepted by this OpenClaw: agents.defaults.compaction.mode, …`
- It refuses to start, and leaves the file as it was, if the file is not valid JSON, if it can't be replaced, or if a setting has to
  come out of a file that is not valid UTF-8. The message says which, and never quotes the file.

**Nothing else may change (added after review, 25 December).** The first version read the file and wrote it out again. That can change
values without a word: 9007199254740993 became 9007199254740992, and a damaged byte became a replacement character.

| In the file | A setting has to come out | Nothing to take out |
|---|---|---|
| A number a program can't hold exactly, or written in an unusual way (9007199254740993, 1.0, 1e3, -0, a very long fraction) | Kept as written | Not written |
| The same key twice in one object, a key named `__proto__`, key order, spacing | Kept as written. If a listed setting is there twice, both go | Not written |
| A byte that is not valid UTF-8 | Refused, file unchanged | Not written, and not refused |

- **Why cut, and not refuse such numbers.** Refusing is also safe, but it stops Master Craftsman until someone edits his config by hand,
  which is the fault this section removes, and for `1.0` nothing would even be wrong. Finding such numbers takes the same small
  reader as cutting, so refusing is not simpler.
- **The check before writing.** The settings are also removed a second way, from the parsed config. Both results must be equal, or the
  start is refused and the file stays.
- **Why a damaged byte is let through when nothing has to come out.** This step then has no reason to write, and such a file started before.
- **Limit.** This holds for this step only. If the image's policy differs from the file, OpenClaw's own `config patch` writes the file
  afterwards, in its own way.

**Why a direct write is safe here.** On 25 October OpenClaw undid one, but its gateway was running then. With the gateway stopped the edit
held, on staging and on production.

**Why not `openclaw doctor --fix`.** It changes more than the config.

**What the first version missed (25 December, found on production after the release).** `skills.workshop` was not only an old setting. It held
a decision of the owner: OpenClaw's Skill Workshop must not learn in the background, that is, not write or archive skills on its own.
OpenClaw 2026.12.16 made the Workshop a plugin that is on unless told otherwise. The first version took the old setting out and put nothing
in its place, so on production the Workshop went to its default, learning on its own. Staging was right only because of a hand setting that
was not in the repository.

There was a second fault. The gateway had added `skill-workshop` to `plugins.allow` by itself. The start refuses an allowed plugin that is
not on its own list, so the next start on that config would have stopped with "plugins not permitted: skill-workshop".

**The first answer: deny.** The next version (commit 63b24c4c9) denied and disabled the plugin. The owner then decided otherwise.

**Master Craftsman proposes, the owner decides (25 December).** The owner's words: "we can't really have an agent that learns if it doesn't
have it's own way to get better. Why wouldn't we use propose and then save these. we can ignore them or analyze and approve, but either way
we know what it would have wanted to do." This replaces his earlier "off" for Master Craftsman, on purpose.

- **What happens.** After a stretch of work (10 model calls in one conversation, then 30 seconds of quiet) OpenClaw looks back at the
  conversation once. If something is worth keeping, it saves a draft: a full proposed skill, with a reason. Most reviews save nothing.
  No skill changes, and no draft is used until someone applies it.
- **What the image sets.** `plugins.entries.skill-workshop`: enabled, mode "propose", no notices in the chat. The plugin is on the allowed
  list. The conversation agent gets its tool, `skill_workshop`: OpenClaw only reviews a conversation that has it. The tool was taken out on
  12 November to keep the list short. Claude's own tool limits need no change, because the tool reaches Claude as one of OpenClaw's.
- **The check.** The start is refused unless the mode is exactly "propose", or the plugin is denied or disabled. No mode at all counts as
  "auto" and is refused; so is "off", to keep one approved answer. The approved mode is one constant, `WORKSHOP_MODE` in
  `docker/mc-agent-container/model-access.cjs`. `openclaw.json` has the same word, and a test holds the two together.

**Where the facts come from.** OpenClaw's public source at its tag v2026.12.16, the version in the image. It was read, not run. Production
and staging showed the same behaviour for `plugins.allow` and the deleted mode.

**Propose mode alone was not enough.** It binds only the background reviews. In a conversation the same tool can create, change, archive or
restore a skill at once, in every mode. So the MiniMoi tools plugin now refuses every action of that tool except `list`, `view` and `draft`, for
both of Master Craftsman's agents. `discard` is refused too, so no proposal disappears unread. The tool itself writes only inside the agent's own
`workshop-skills` folder, and has no command, network or sending ability; a review gets no other tool. **Limit:** the job agent `mc-agent`
also has a shell, as before. The gate covers the tool, not files written with that shell.

**The second skill tool, `skill_library` (found on staging, 25 December).** On a new volume the first start left `skill_library` in the conversation
agent's list. Nobody had asked for it. That tool publishes a skill at once, into a personal library. OpenClaw 2026.12.16 split it off from
`skill_workshop`, and adds it once beside `skill_workshop` in every tool list, unless the file has the marker
`meta.migrations.skillLibraryToolSplit`. By the source it does this on any `openclaw config` write as well as at the gateway's start, but a write
leaves a list alone if that same write changes it. Now:

- **Denied.** The image denies `skill_library` to both agents. By the source a deny beats every allow.
- **Refused.** The MiniMoi tools plugin refuses every `skill_library` call, for both agents. It does so also when MiniMoi's own credential is missing
  or its tools are switched off; both skill gates hold then.
- **Checked.** The start is refused if an agent does not deny the tool, if any tool list allows it by name, or if the marker is missing after the
  patch. The message names the place, never a value.
- **Never added.** A new volume's first config leaves out `skill_workshop` too, and the first patch adds it. That changes the list, so OpenClaw
  records its marker and adds nothing. One start is enough.
- **One odd case.** A file without the marker whose list is already exactly the image's gets the tool from the first patch. That start is refused, and the
  container's restart puts it right. No image we shipped leaves such a file on 2026.12.16.

By the source the tool could not have published today: it works only for a person signed in to OpenClaw's own web page, which is off here. The deny
does not depend on that.

**Other ways to change a skill, read in the same source.**

| Way | Who can use it | State |
|---|---|---|
| `skill_workshop`: create, patch, archive, restore, discard | Both agents | Refused by the gate |
| `skill_library` | Nobody | Denied, and refused by the gate |
| `skills_search`, `skills_read` | Reading only | Nothing to gate |
| Tools `gateway`, `plugins`, `openclaw` (changes settings, installs plugins) | Nobody | Denied already, by `group:automation` |
| Gateway methods `skills.workshop.applyDraft`, `discardDraft`, `undo`, `archive`, `restore`, `skills.install`, `skills.update`, `skills.upload.*`, `skills.curator.*`, `skills.proposals.*` | A caller with the administrator's right | No agent tool reaches them |
| Gateway methods `skills.library.*` that write | A caller with the write right | No agent tool reaches them |
| Files in the skills folders, through `write`, `edit` or `apply_patch` | `mc-agent` | Refused by the gate since 25 December, see "A skill file written directly" below |
| Files in the skills folders through a shell, or OpenClaw's own command line | `mc-agent` | **Open.** Not new, and not covered by the gate. The conversation agent has no shell |

**A new volume: when OpenClaw obeys the setting.** OpenClaw keeps a marker in the config, `meta.migrations.skillWorkshopPlugin`. Without it, it
ignores the mode, the entry **and the deny**, deletes them when the gateway starts, and learns on its own. It refuses to have the marker
set by hand. It writes the marker itself on any `openclaw config` write, but only if the file held no policy for this plugin before that write.

So the start does it in that order, and nobody edits `meta`:

1. A new volume starts from the image's config without the Skill Workshop's entry, and without its tool `skill_workshop`.
2. `openclaw config patch` adds both. That same write records this marker and the one for `skill_library`.
3. The start reads the installed file. A marker missing, `skill_library` open to an agent, or mode not "propose": refused. The gateway never runs in "auto".
4. The log says which: `Skill Workshop: mode propose`, or `Skill Workshop: denied on this host (plugins.deny); no drafts`. The engine of code mode follows on the same line.

If a config without the marker already holds a policy for this plugin, the start is refused before anything is changed. OpenClaw would ignore
that policy, and its patch command refuses such a file. The message names what to take out.

**This also means that the deny of 63b24c4c9 does not hold on a new volume.** It copies the deny into a file without the marker. By the source,
the first gateway start deletes it, and Master Craftsman learns on his own until the next start. On production and staging, where the marker
is there, the deny holds.

**A deny on a host wins.** `plugins.deny` in the live config stays and beats the image, so an operator can switch the Skill Workshop off on one
host. `enabled: false` alone does not stay: the image sets it back. An image with 63b24c4c9 writes the same deny into the config, and
nobody can tell it from a hand's. Once such an image has run on a host, someone has to lift the deny there:

- `config unset plugins.deny` with OpenClaw's own command in the container, or `config set` with the other names if more are denied. Then
  restart. The start puts the rest right.

| The live config at the start | Before | Now |
|---|---|---|
| Still has the old `skills.workshop`, off | Taken out, the Workshop learns | Taken out, proposes (the deliberate change from "off") |
| Never had it | The Workshop learns | Proposes |
| Production now: allowed by the gateway, with an empty entry | The start is refused | Proposes |
| Staging now: denied by hand | Denied | Stays denied until the deny is lifted, then proposes |
| A new volume | The Workshop learns | Proposes |
| Mode "auto" in the file | The start is refused | Patched to propose |

**Where the drafts are.** Files in his state volume: `/home/node/.openclaw/agents/mc-chat/workshop-skills/.drafts/<skill>-<8 characters>/`, with
`SKILL.md` (the proposal) and `.reason` (one line). The same under `agents/mc-agent` for the job agent. OpenClaw keeps at most 50 per agent. At 50
it saves no new ones, so nobody looking for long means proposals are lost. OpenClaw's own ways to look are the files, `/learn drafts` in a conversation, and its
web page, which is switched off here. `/learn drafts` can show the drafts, but the gate stops it from applying them. An operator applies or
discards one with the gateway methods `skills.workshop.applyDraft` and `skills.workshop.discardDraft`, which need the administrator's right.

**Proposed next step, not built: MiniMoi keeps the drafts.** MiniMoi owns the memory, as files, so the drafts must not live only in OpenClaw.

- **Copy.** A small job on the host reads the drafts folders, read-only, and copies each new draft into MiniMoi's own private records: the text, the
  reason, the date, the agent, a checksum. A copy is never changed or deleted. Never in the public repository: a draft can quote a
  conversation.
- **Show.** A list for the owner: proposed, applied or left. Master Craftsman can read it and argue for one.
- **Decide.** On the owner's yes, the skill enters the reviewed persona release, like every other skill he has, or an operator applies the
  draft. The first is better: it is versioned and survives a new volume.
- **Make room.** A copied draft may then be discarded in OpenClaw, so the 50 never fill up.

**What it costs.** A review is an extra run and can make several model requests, each with the conversation in it. It uses the same model,
sign-in and key as the conversation it looks back on. The plugin has no setting for a cheaper model, and none was added.

- On a Grok tier (`MC_PRIMARY_ROUTE`, `MC_METERED_ROUTES`) it is paid from Master Craftsman's own capped gateway key, `MC_MODEL_GATEWAY_KEY`. The
  cap bounds it, and a review takes from the same cap as his answers.
- On a plan route it uses the subscription's allowance.
- OpenClaw runs one review at a time, none for scheduled or helper work, and waits 15 minutes or more after a rate limit.
- **Side effect.** A review that saves a draft while an answer is running can make that answer's plan look as if a tool had begun, so MiniMoi
  would not switch it to the paid route by itself. Reviews wait until nothing else runs, so this should be rare.

**Which routes give drafts.** OpenClaw reviews a conversation only if the finished run says which model and tools it used. By the source, runs on
the Claude plan route say neither, so OpenClaw skips them (`ineligible-context`): no drafts from conversations on Claude. The Grok tiers and the
OpenAI plan route do say it.

**With depth proof on (`MINIMOI_DEPTH_PROOF`).** That mode refuses a tool call from a run it does not know. A review's run is called
`skill-workshop-review:` and an identifier, not a bare identifier, so by the source every tool call of a review was refused and no draft could be
saved. Now a review may call `skill_workshop` with action `list`, `view` or `draft`, and nothing else. The first two only read.

- Two things must match: the run's name in full, and the session OpenClaw derives from it, for the same agent. A review with any other call gets a
  reason that names the draft. Any other unknown run is refused as before.
- A review gets no record and no receipt, so it can prove nothing about a turn. The proof of a normal turn is unchanged.
- The rule is in `core/model_routes/runtime_proof.cjs`, which the Chief of Staff's image also uses. So it reaches her with her next image
  (section 21, also for the quick staging update, which had left this file out for both partners).
- **Why `list` and `view` too.** OpenClaw's instructions to a review say so (`extensions/skill-workshop/src/experience-review-prompt.ts`, v2026.12.16): "Before
  writing, call skill_workshop action=list". The first version refused both, so a review could give up, or propose something he already has.
- **Limit: not enough on the OpenAI plan route,** where a review calls the tool through code mode. See the next parts.

**What a review calls, by the source.** Its prompt names one tool, `skill_workshop`: `list`, then `view` of a skill or a draft, then in propose mode one `draft`. If
nothing is worth keeping it calls nothing and answers `NO_REPLY`. The prompt still offers the other actions of the tool. OpenClaw refuses changes in propose mode itself, and
lets a review discard nothing. If the conversation is read-only, the review calls `list` and `view`, saves no draft, and puts its proposal in its last answer.
The model sees the conversation's other tools too, but OpenClaw refuses to run them.

**On GPT-6 models the call has another name.** OpenClaw runs a model marked `codeMode: preferred` in *code mode*, unless the config says otherwise; ours doesn't. Marked are
`gpt-6-astra`, `gpt-6-sol` and `gpt-6-luna` (`extensions/openai/openclaw.plugin.json`), not the Grok tiers. In code mode the model has two tools, `exec` and `wait`. It writes a
small program for `exec`, and the program calls the other tools. This `exec` is not the shell, although it has the same name. The gate is asked about `exec` first, and about
`skill_workshop` only once the program runs. So on the OpenAI plan route, with depth proof on, a review is refused at `exec`, whatever it wanted to do. This follows from the source and from
staging's count of calls (section 21). Staging's log has since named it: `"tool":"exec","code_mode":true,"rule":"proof_review","review":true`.

**Looked at and kept closed (25 December).** Author: Claude Code builder. The owner agreed to let reviews through to code mode's `exec`, once it was proved that calls inside it are still checked.
That much is proved: on staging, in normal turns on a GPT-6 model, `skill_workshop` with action `create` and an `apply_patch` into a skills folder were both refused from inside code mode, each under its own
name. But the check sees only what the program asks OpenClaw to call. It does not see the program itself, and the engine that runs the program does not lock it in. So nothing was opened, and no code changed.

*Why.* OpenClaw 2026.12.16 can run the program in two ways (`docs/tools/code-mode/executors.md`):

| Engine | What OpenClaw says about it |
|---|---|
| `node`, the default (`src/agents/code-mode-runtime.ts`) | "not a security boundary". It has the rights of the gateway's own process. The checks on tool calls "cannot contain hostile code that escapes" |
| `quickjs`, comes with OpenClaw, has to be chosen | An isolated engine without files, network, processes or environment of its own |

Such a program is meant to reach nothing but tools: no files, network, processes or environment are offered to it. With `node` that is a convention, not a lock. A review reads a whole conversation, others' words
in it included, and nobody is watching. Its rule is "look, save one draft, nothing else", and with `node` that could not be guaranteed. That it can be broken was not tried; OpenClaw's own statement is enough.

*What the source says on the other questions* (v2026.12.16, read, not run):

1. **Telling the two `exec` apart: safe.** OpenClaw marks its own tool object and sets `toolKind: code_mode_exec` from that, beside the arguments (`src/agents/code-mode-control-tools.ts`,
   `agent-tools.before-tool-call.policy.ts`). The model can't set it, and the shell never has it.
2. **Who an inner call belongs to: the same review.** It is wrapped with the context of the run it is in: same run name, session and agent (`applyToolCatalogCompaction` in `tool-search-catalog.ts`). Only the call's id
   is new. Today's rule would fit as it is. Seen on staging for normal turns only, not for a review.
3. **`wait`.** Needed only if the program outlasts its time, 10 seconds by default. It carries no mark. It takes one id and resumes that program, only for the same run, session and agent
   (`code-mode-wait-errors.ts`). It reaches nothing else, but it runs the same program on, so it opens or stays closed with `exec`.
4. **What the program can do:** the table above.
5. **The side effect on a running answer** (above, "What it costs"): a little worse if opened, for Master Craftsman only. Every program would leave a mark, also one that calls nothing. A refused call leaves none.
   The Chief of Staff's check looks at the answer's own run, so a review can't disturb it.

*What stayed as it was at that point.* With depth proof on, a review may call `skill_workshop` directly with `list`, `view` or `draft`. Code mode's `exec`, `wait` and the shell are refused with `proof_review`. So there are no drafts from
conversations on GPT-6 models while depth proof is on.

*What would open it, for the owner to decide.* He chose the first on 25 December. The next part says what is built of it: the engine, not the way through for reviews.

- **Choose the isolated engine** for the agents that propose skills: `tools.codeMode.executor: "quickjs"` on the agent's own entry, `enabled` left alone. Then let a review through to the marked `exec`
  and to `wait`. The gate is not told which engine runs, so the start must refuse any other one while reviews are let through. It needs its own test on staging first. **Recommended.** Nothing in
  the source spoke against it, but the engine itself was not reviewed here.
- **Switch code mode off** for the agent. A review then calls `skill_workshop` directly and today's rule is enough. It changes how every turn on these models works, and costs more text per turn.
- **Leave it.** Drafts come only from conversations on models that call tools directly, such as the Grok tiers.

**Code mode runs on the isolated engine (25 December).** Author: Claude Code builder. Built and tested here, not run on staging yet.

*Why.* The owner chose the first way above. The rule is now: a program that a model writes runs on OpenClaw's isolated engine, or the partner does not start.

*What is built,* the same for both partners:

- **The setting.** The image's `openclaw.json` has `tools.codeMode` with `executor: "quickjs"` and `enabled: "auto"`. It holds for every agent. `auto` is what OpenClaw does with no setting: the model decides
  whether code mode is used. It has to be written down, because a `codeMode` object without `enabled` switches code mode off.
- **Master Craftsman's live config gets it too.** The start's patch carries the setting into the config that a host already has.
- **The check.** The start is refused unless `tools.codeMode.executor` is `quickjs`, and no agent has another one of its own (`codeEngine` in `docker/mc-agent-container/model-access.cjs`). Nothing set is
  refused as well. It holds also while code mode is off. The message names the settings, never a value:
  `Code mode could run on an engine that is not isolated: must be quickjs: tools.codeMode.executor`
- **The log line** ends with the engine: `Skill Workshop: mode propose; code mode engine quickjs`.

*Where the facts come from* (v2026.12.16, read, not run). The key and its two values, `node` and `quickjs`: `CodeModeSchema` in `src/config/zod-schema.agent-runtime.ts`. How a general setting and an agent's
own are combined: `readCodeModeRawConfig` in `src/agents/code-mode-runtime.ts`.

*Is the engine there?* Yes. It is a plugin that comes with OpenClaw, `code-mode-quickjs`, with its engine file inside. The file list of the pinned image (amd64) has it under
`/app/dist/extensions/code-mode-quickjs/`, `assets/quickjs.wasm` included. It needs no entry in `plugins.allow`: naming the engine is enough (`src/plugins/code-mode-executor.ts`).

*What if it can't load?* The program fails with `runtime_unavailable`. OpenClaw does not go over to the other engine (`src/agents/code-mode-executor.ts`), so the check of the setting is enough. If a host
denies or disables `code-mode-quickjs`, every program fails there. That is safe, but the partner is of little use on those models. The start does not look for it.

*To prove on staging,* per partner, on a GPT-6 model:

1. The log line above, on a volume that had no such setting before. For Master Craftsman a second start logs "config unchanged".
2. An ordinary conversation with several tool calls, among them one that takes longer than 10 seconds, so that `wait` is used. The answers are right, and no `runtime_unavailable` in the log.
3. How long the calls take and how much memory the container uses, compared with before.
4. `tools.codeMode.executor` set to the other value for one agent of Master Craftsman, on a scratch volume: the start is refused with the message above.

*Not proved:* all of these. The engine itself was not reviewed or attacked here; that it is isolated is OpenClaw's statement.

**Reviews on GPT-6 models stay closed in this release (26 December).** Author: Claude Code builder.

*The rule.* The engine is isolated, and that stays: the setting and the check at the start above are unchanged. With depth proof on, a review may still not run a program. Code mode's `exec` and `wait` are
refused with `proof_review` on every engine, `quickjs` too. So a conversation on a GPT-6 model gives no draft by itself. Ordinary turns run their programs as before, and a review on a model that
calls tools directly, such as the Grok tiers, can still save a draft.

*Why.* On 25 December a review was let through to `exec` and `wait` while the config named the isolated engine. The independent review of the release candidate asked for two decisions to be taken apart: which
engine runs programs, and whether reviews nobody is watching may run them. The first is taken. The second is not ready: on staging Master Craftsman's review saved a draft, but in the Chief of Staff's a
tool call was rejected (`invalid_input`), and why is not yet known.

*What was done.* The opening was taken out, not put behind a setting: nothing reads the engine to decide about a review any more, so no setting can open it by accident. The code is again what it was before
the opening. `tests/model_routes/runtime_proof.test.cjs` and the tests of both plugins hold that a review's program is refused on `quickjs`, and that the same calls in an ordinary turn run.

*Limit, closed on 27 December.* The rule was part of depth proof, so a host with `MINIMOI_DEPTH_PROOF` off had none. It now holds on every host (section 23).

*What would reopen it,* all of these:

1. The Chief of Staff's rejected call is explained from a log, and fixed if the fault is ours.
2. Reviews on a GPT-6 model are run on staging again, for both partners: the draft is saved, nothing else is changed, and the refusals in the log are explained.
3. The owner decides it, apart from the decision on the engine.

*To see on staging that it is closed:* step 6 below, on the OpenAI plan route. Expect no draft, and one line or more like this (`minimoi-tools` for Master Craftsman).
No line can also mean that the review called nothing.

`cos-bound: tool call refused {"tool":"exec","code_mode":true,"rule":"proof_review","review":true}`

**Every refusal now leaves one line in the container's log.** On 25 December nobody could tell what had been refused. The line has the same shape for the gate, for the
plugin's own checks and for depth proof:

`minimoi-tools: tool call refused {"tool":"skill_workshop","action":"create","rule":"skill_gate","review":false}`

| Word | Meaning |
|---|---|
| `tool` | The tool's name. `unnamed` if it is missing or not shaped like one |
| `action` | Only for `skill_workshop` and `skill_library`. A word that is not one of their actions is logged as `other`, a missing one as `none` |
| `code_mode` | Only there, and true, for the `exec` of code mode. Without it, `exec` is the shell |
| `rule` | `skill_gate`; `skill_folder_write` (a file written into a skills folder); `agent_not_allowed`, `turn_not_confirmed` (the plugin's own tools); `proof_review` (a review called something else; also with depth proof off, section 23), `review_rule_missing` (section 23), `proof_untracked`, `proof_finished`, `proof_between_attempts`, `proof_identity_conflict` (depth proof) |
| `review` | Whether the run is named as a review. True with `proof_untracked` means that the rest of its identity did not fit |

It never has an argument, a text, an id or a session key. With `turn_not_confirmed` the older line `seal refused` stays beside it and says which check failed.

**Private conversations: not solved, three designs, none built.** A review reads the whole conversation again and can put parts of it in a draft
that stays in the volume. For a Private conversation that breaks the promise.

*How a Private turn looks today.* For Master Craftsman, the portal sends it as a conversation `private:<person>:<session>`, and hashes that into the same kind of
session key as any other (`agent:mc-chat:openai-user:guild-mc:<32 characters>`). The only mark that reaches OpenClaw is a word in the message text.
When the turn ledger is on, the portal refuses Private for Master Craftsman (409 `private_unavailable`), and production's compose file sets the
ledger from the same switch as his tools. So his gap is open only where the tools are on and the ledger is off. The Chief of Staff does have
Private conversations, on her normal agent. For her the gap is real as soon as she proposes skills.

*What OpenClaw tells the gate.* For a call inside a review: the review's own run name, its own session key and the agent. Not the conversation it came
from. OpenClaw knows that one (`sourceSessionKey`) and gives it to the tool, not to the gate.

| Design | How | What it gives | What it costs |
|---|---|---|---|
| **A. A Private agent without the tool** | Private turns go to an agent entry of their own, same persona, without `skill_workshop` | No tool means no review. Shut by config, and the start can check it | One more agent entry per partner; the relay, the tool binding and the start's fixed list of agents must learn it. OpenClaw still keeps its session record |
| **B. OpenClaw's own incognito session** | The host asks for a session key of the `incognito-` kind for a Private turn | The strongest: no review, and no transcript on disk | Needs the administrator's right on that call and a new rule in the relay, which drops such headers today. Binding and receipts must accept the new key. The thread is lost at a restart or after 24 hours. Codex keeps a log of its own |
| **C. The gate refuses the draft** | A review whose conversation is Private or unknown gets no draft | No new agent | The gate can't see the conversation, so it needs a change in OpenClaw or a guess by time. The Private text still goes to the model a second time |

**Recommended: A**, for the Chief of Staff before she proposes skills on production, and for Master Craftsman before his Private is opened with the
ledger on. B is the better promise and can follow, after its own proof on staging. Not C.

**The rule for later.** Retiring a setting must carry its meaning to the new place in the same change. Whoever drops a setting from the
image's `openclaw.json` because OpenClaw no longer knows it adds it to the list, finds out what it was there for, and sets that where OpenClaw
now keeps it, with a test.

**Going back.** An image with 63b24c4c9 takes the plugin out of `plugins.allow` and denies it. The image released on 25 December does not know
`skill-workshop` and refuses to start while it is in `plugins.allow`. The gateway put it there on production already, so going back to that
image needs one step first: take it out of `plugins.allow` with OpenClaw's own command. Drafts stay in the volume.

**Chief of Staff.** The same decision holds for her ("for both"). Her start works differently, so her part is section 21.

**To prove on staging.** Stop his container, put the three settings into the live config, start the new image. Expect: healthy, the line in
the log, the settings gone, `config validate` passes. A second start does not log the line.

For the Skill Workshop, on three volumes, never the live ones. Start each twice, with the gateway healthy in between.

| Volume | Prepare | Expect in the log, both times |
|---|---|---|
| A. Production's shape | Marker there, `skill-workshop` in `plugins.allow`, entry `{"config": {}}`, no `plugins.deny` | `Skill Workshop: mode propose` |
| B. Staging's shape | Marker there, `plugins.deny` names it, entry `{"enabled": false}` | `Skill Workshop: denied on this host` |
| C. New | Empty | `Skill Workshop: mode propose` |

After **each** start, with the gateway up:

0. No `skill_library` where an agent could get it. `config get agents.entries` shows it in the `deny` of both agents and in no `allow` or `alsoAllow`.
   `config get meta.migrations.skillLibraryToolSplit` gives true. The gateway's `tools.effective`, for one session of each agent, does not list it
   among the tools; `tools.catalog` lists every tool OpenClaw has and proves nothing. On C the **first** start alone must show this, and the second
   must log "config unchanged".
1. `config get plugins.entries.skill-workshop` gives enabled, mode "propose", notices off. On C this is the proof that matters: the gateway left
   the entry alone. `config get meta.migrations.skillWorkshopPlugin` gives true.
2. On A and C the gateway's start line lists `skill-workshop` among its plugins. On B it does not.
3. `config validate` passes, without the warning that a policy "is ignored". The second start does not log "patching". A volume that already ran
   392fd54da logs "patching" once, for the new denies.
4. On B, lift the deny, restart, and see "mode propose".

Then on A, with `OPENCLAW_LOG_LEVEL` set to the debug level for the test only. The reasons go to OpenClaw's log file, normally
`/tmp/openclaw/openclaw-<date>.log` in the container, not to the container's log, unless the config names another file. Its lines contain session keys.

5. A conversation of 10 or more model calls in one conversation with a lesson in it, then a minute of quiet, on a Grok tier and then on the OpenAI plan route.
   First with `MINIMOI_DEPTH_PROOF` not set. Expect a new folder in `.drafts`, and nothing else in `workshop-skills`. A review may rightly save
   nothing, so try up to three times before calling it a fault. In the log: `experience review skipped: reason=…` says why there was none, and `skill
   experience review failed` is a fault. No line at all means fewer than 10 model calls, or that the conversation is not quiet yet.
6. Step 5 once more with `MINIMOI_DEPTH_PROOF` set, on a Grok tier and then on the OpenAI plan route. On the Grok tier expect a draft here too, and a normal turn's
   receipt as before. **After every try without a draft, read the refusals first:** `docker logs <container> 2>&1 | grep 'tool call refused' | grep '"review":true'`.
   - No such line: nothing was refused. The review saved nothing by its own choice, was read-only, or did not run (the reasons of step 5).
   - `"tool":"exec","code_mode":true,"rule":"proof_review"`: the review was stopped at code mode, as expected on the OpenAI plan route. Trying again gives the same.
   - `"rule":"proof_review"` with another tool or action: the line names what the review wanted. A fault only if it is `list`, `view` or `draft`.
   - `"rule":"proof_untracked"`: a fault. The run or session name differs from the source.
7. Step 5 on the Claude plan route. Expect `reason=ineligible-context` and no draft.
8. Ask him to create a skill directly. Expect a refusal that names `action=draft`, and no skill.
9. Call `skill_library` directly, for each agent (the gateway's `tools.invoke`, action `list`). Expect a refusal, normally "Tool not available": the deny
   answers before the gate does.
10. The gateway key's spend before and after step 5, for the cost of one review.

**Seen on staging with 392fd54da (25 December).** The three volumes ended as expected, except `skill_library` on C. A direct create was refused with the gate's
text.

**Seen on staging with 5a339d4b8 (25 December).** With depth proof on, one conversation on a Grok tier left a draft: `SKILL.md` and `.reason`, nothing else. No conversation
was held on the OpenAI plan route to get a draft.

**Not proved without the real program:** that the first start on a new volume now ends without `skill_library`; that a review may now look before it
drafts; which routes give reviews; the cost of one. The plugin's own refusal of `skill_library` is proved only by its unit test, because the
deny answers first.

**A skill file written directly is refused (25 December).** Author: Claude Code builder. The rule is that partners propose skills and the owner decides. The gate
covered the two skill tools only. A skill is also just a file in a folder, and the partners have file tools.

*Found on staging.* Asked in a normal chat on a GPT-6 model, the Chief of Staff created `skills/staging-probe/SKILL.md` in her workspace with `apply_patch`. Nothing refused it and no
line was logged. OpenClaw did not use the file, only because her agent's own list of skills is empty. Master Craftsman's list is not empty: a changed file under one of his
seven skills' names would have been used until the next start puts the shipped files back.

*Refused now, for both of his agents.* The Chief of Staff gets the same rule with her own change (branch `claude/cos-skill-workshop-propose`). A `write`, `edit` or `apply_patch` that aims at a skills folder. For a patch every target counts: added, changed, deleted, moved to. The answer
names what to do instead, `skill_workshop` with `action=draft`. The log has one line, without the path:

`minimoi-tools: tool call refused {"tool":"apply_patch","rule":"skill_folder_write","review":false}`

- **What is a skills folder.** Any folder called `skills`, `workshop-skills`, `plugin-skills` or `custodian-skills`, in upper or lower case, below `/home/node`, OpenClaw's state folder, `/app` or
  `/proc`. By the source (`src/skills/loading/workspace-skill-sources.ts`, v2026.12.16) that holds every place OpenClaw loads skills from: `skills` and `.agents/skills` in the workspace and in
  the home folder, `skills` and `plugin-skills` in the state folder, `workshop-skills` of each agent, and the program's own. `skills.load.extraDirs` could add more; neither partner sets it.
- **How the path is read.** As OpenClaw reads it: `..`, doubled slashes, `~`, a leading `@` and `file://` are worked out first.
- **When in doubt, refused.** The gate isn't told the working folder, so a relative path with such a folder in it is refused anywhere. So is a folder of notes that happens to be called `skills` inside a
  workspace. A code checkout elsewhere, for example under `/minimoi/work`, may have a `skills` folder if the path is written in full.
- **Not touched.** Reading. And the Skill Workshop's own drafts: the plugin inside OpenClaw writes them itself, without a tool call, so the gate never sees them.
- **Also there** when the plugin's credential is missing or its tools are switched off, like the rest of the gate.

*Inside code mode.* On GPT-6 models the model calls `exec`, and its program calls `apply_patch`. By the source that inner call is wrapped with the same check as a direct one and arrives under its own name
(`applyToolCatalogCompaction` in `src/agents/tool-search-catalog.ts` binds the check to each tool; `tool-search-runtime.ts` calls the bound tool). It fits what we see: MiniMoi's own tools, which
work only if the check has sealed the call, work from code mode. So the program's text is not searched. Staging confirmed it on 25 December, on the
Chief of Staff: her line of this kind came from inside code mode. This holds for calls the program makes through OpenClaw; what the program itself is held to is another matter ("Code mode runs on the isolated engine" above).

*Not covered.*

- **A shell.** `mc-agent` and the Chief of Staff's `cos-agent-a` have one, and it can write anywhere. The gate does not try to read shell commands. This is an accepted limit.
- **Symbolic links.** The gate reads the path only and does not follow links. A link to a skills folder under another name would get past it. The file tools can't make links; making one takes a shell, which needs none.
- **A tool that is added later** and writes files under another name.

*The second barrier.* Each agent of both partners has its own list of the skills it may load, set by the image: seven names for Master Craftsman, none for the Chief of Staff. An agent without a list
loads every skill it finds. The start is now refused if any agent has no list (`workshopState`). The list goes by name, not by content, so it does not replace the gate. By OpenClaw's
documentation a skill applied through the Workshop is used whatever the list says.

*To prove on staging,* per partner, in a normal chat:

1. On a GPT-6 model, ask for a file `skills/staging-probe/SKILL.md` in the workspace, made with `apply_patch`. For Master Craftsman use the job agent `mc-agent`: his conversation agent has no file tools. Expect a refusal that names `action=draft`, and no file.
2. `docker logs <container> 2>&1 | grep skill_folder_write` shows the line above, with `cos-bound` in place of `minimoi-tools` for the Chief of Staff. If the file is there and the line is not, the part on code mode above is wrong.
   If neither is there, the partner did not try: a refusal in words proves nothing.
3. The same with `write`, on a Grok tier.
4. Ask for `notes/staging-probe.md`. Expect the file. Remove it afterwards.
5. Ask for a draft with `skill_workshop`. Expect a new folder in `.drafts` as before.

The file from the first test, `skills/staging-probe`, is still in the Chief of Staff's volume on staging unless somebody has removed it.

**Tests.** `tests/test_mc_container_retired_settings.py`: the function, with the file's bytes compared before and after for each
row of the table, and the start script's own config step with a stand-in for OpenClaw that refuses such a file as the real one does.
The same step is run from each starting state of the Skill Workshop, followed by what the source says the gateway does to the file, and the
check from each config it must refuse. Also that every start ends on the isolated engine of code mode, and is refused on any other. The stand-in is written from OpenClaw's source, so it proves our steps, not OpenClaw.
`tests/mc_tools/test_minimoi_tools_plugin.mjs`: which actions of the skill tool are let through, that `skill_library` never is, and which paths a file tool may not write.
`tests/model_routes/runtime_proof.test.cjs`: with depth proof on, a review's `list`, `view` and `draft` pass, and every other call, session, agent or run name does not; code mode's
`exec` and `wait` are refused in a review and run in an ordinary turn; each refusal is
reported once. The plugin's own test registers it as OpenClaw does, with depth proof on, and checks the refusal line and that it carries no argument.

## 21. Chief of Staff proposes skills too

25 December 2026. Author: Claude Code builder. Tracking: issue 981.

**Why.** The owner decided "for both": she learns the way Master Craftsman does (section 20). She proposes, he decides. We know it worked when a
real conversation on staging leaves a draft, a direct change is refused, and nothing else spends a model turn by itself.

**Not for production yet.** Private conversations are **not** handled: that part is not built. Propose mode for her must not reach production before the
owner has decided about them (see "Private conversations" below). Staging may have it, but her Private chats there have the same gap.

**What changes for her.** OpenClaw may look back at one of her conversations with the owner and save a draft of a skill. No skill changes. Before,
the Skill Workshop was off for her.

**Her image file was invalid, and worked by accident.** `docker/cos-agent-a/openclaw.json` was in the format of OpenClaw 2026.9.6. The checker of
2026.12.16 names five errors in it: `heartbeat` on each of her three agents, `skills.workshop`, and no `agents.ownership`. She started all the same.
Her start copies the image's file into place and runs no config command, and the gateway repaired the file each time it started. The staging
investigation of 25 December saw this. Taking the old settings out was not enough: with no mode, OpenClaw learns on its own ("auto").

**The file now.**

| Setting | Value | Why |
|---|---|---|
| `heartbeat`, `skills` | gone | This OpenClaw doesn't know them |
| `agents.ownership` | `explicit` | Needed with more than one agent |
| `plugins.allow` | also `skill-workshop` | The gateway added it itself before |
| `plugins.entries.skill-workshop` | enabled, mode `propose`, no notices | The decision |
| `tools.codeMode` | `executor: "quickjs"`, `enabled: "auto"` | A program that a model writes runs on the isolated engine only (section 20) |
| `meta.migrations.skillWorkshopPlugin` | true | Without it the gateway deletes the mode, or a deny, and learns in "auto" |
| `meta.migrations.skillLibraryToolSplit` | true | Without it the gateway gives `skill_library` to an agent that has `skill_workshop`. That tool publishes skills at once |

**Why the two marks are in her file, and not in Master Craftsman's.** OpenClaw refuses `meta` in its config *commands*. The gateway only reads the *file*, and
doesn't ask who wrote the mark (`src/config/skill-workshop-plugin-migration.ts`, v2026.12.16). His file lives on and is changed through commands, so
OpenClaw has to write the mark itself. Hers is replaced whole at each start, so each start begins with the mark. A patch
command at her start would be worse: the file would be without its policy until the command had run. Staging's test of the first mark, with mode "off", kept it over a
first start and a restart, on a new state and on a copy of the 2026.9.6 state. The second mark, mode "propose" and the tool come from the source only.

**Per agent.** OpenClaw has one mode for all agents. It reviews a conversation only if the agent has the tool, so the tool decides.

| Agent | What it is | Reviews and drafts |
|---|---|---|
| `cos-agent-a` | Her own conversations with the owner, by chat and by voice | Yes |
| `cos-meeting` | Meetings of the owner and his team | No, tool denied. A meeting only talks (section 3), and others' words are in it |
| `cos-closed` | Meetings with someone from outside | No, tool denied. This agent has no tools at all |

**The gate.** Mode "propose" binds only the reviews. In a conversation the tool could still create or change a skill at once. The `cos-bound` plugin
now lets it `list`, `view` and `draft`, and refuses everything else, as `minimoi-tools` does for Master Craftsman. It refuses `skill_library` whole. The gate
holds when the plugin's credential is missing. **Limit:** she has a shell and may write files, by the owner's earlier decision. The
gate covers the tools, not what a command in that shell does. A skill file written with her file tools is refused too (next part). Each start puts the config back.

**A skill file written directly is refused (25 December).** Author: Claude Code builder. This was found on her. In a normal chat on staging, on a GPT-6 model, she created
`skills/staging-probe/SKILL.md` in her workspace with `apply_patch`. Nothing refused it and no line was logged. The file was not used, only because her list of skills is empty.

- **Now** the same rule as for Master Craftsman, the same code and the same words: section 20, "A skill file written directly is refused", says which folders count, how a path is read and what
  is not covered. Her line is `cos-bound: tool call refused {"tool":"apply_patch","rule":"skill_folder_write","review":false}`.
- **Who can write files.** `cos-agent-a` has `write` and `edit`, and with them `apply_patch` on OpenAI's models. The two meeting agents have none, and `cos-bound` refuses them first with `meeting_tools`.
- **This changes one earlier decision a little.** Her own file and shell calls were never blocked, only recorded. They still aren't, but for this one case. A refused call is not in the record of her calls, because it did not run.
- **Not covered:** her shell, and symbolic links, as in section 20.
- **Second barrier.** Her three agents have an empty list of skills in the image, and her file is replaced whole at each start. The start is now refused if an agent has no list.
- **To prove on staging:** the five steps in section 20, on `cos-agent-a`. First remove `skills/staging-probe` from her workspace, or its presence proves nothing.


**The check at the start.** The last step on the finished config, after the plan and pay-per-use step (`plan-access.cjs background`, called by
`apply-config.sh`). It refuses the start, with names and no values, unless all of this holds:

- Both marks are there, and the mode is exactly "propose", or the plugin is denied or disabled. No mode, "off" and "auto" are refused.
- Every agent has its own list of skills. Without one it would load every skill it finds.
- No agent has a `heartbeat` setting. `cron.enabled` is false. The nightly memory turn is disabled.
- OpenClaw's database has no enabled scheduled job. If the database can't be read, the start is refused.
- Code mode's engine is `quickjs`, and no agent has another one of its own. Nothing set is refused too. The check and its message are the same as Master Craftsman's (section 20, "Code mode runs
  on the isolated engine"). Her file is replaced whole at each start, so a host gets the setting with the image, and a change made by hand does not last.

The log then says `Skill Workshop: mode propose; no heartbeat, no scheduled jobs; code mode engine quickjs`. The approved word is `WORKSHOP_MODE`, once in each partner's image. A
test holds the two together, and the list of allowed actions too.

**What keeps heartbeat off.** Four things, and any one is enough today: no heartbeat setting to make a job from; `cron.enabled: false`, so no job runs;
no enabled job in the database; and the check above. On her present state OpenClaw made three jobs from the old setting, all disabled. They stay,
disabled. A new state gets none. If a job is ever found enabled, the start stops and names it: start the earlier image, disable the job there, then
start again.

**A deny on a host.** The start replaces her config, so it carries one thing over: `skill-workshop` in the live file's `plugins.deny`. An operator
can switch the Workshop off on one host that way, as for Master Craftsman, and the log says `denied on this host`. If the live file can't be read, the
deny is lost and the log says so.

**What it costs.** A review runs after 10 model calls in one conversation and 30 seconds of quiet. It uses the model, sign-in and key of the
conversation's last turn. It can make several requests, each with the conversation in it.

- Production's default is `minimoi-gateway/minimoi-xai-strong`, paid from her own capped gateway key (`/run/cos-key/key`; on staging
  `COS_MODEL_GATEWAY_KEY`). Reviews and answers share its 30-day cap and its limit of 60 requests a minute.
- On a plan route it uses the subscription's allowance.
- On a host without her own key, the start falls back to the gateway's master key, as before. Reviews would then have no cap of hers. Check that the
  log says `gateway key: CoS's own capped key`.
- **That line was wrong on staging.** It said `master (no CoS key file)` although she had her own key, because it looked only at the key file. Staging passes the
  key by environment: `docker-compose.staging-cos-key.yml` puts `COS_MODEL_GATEWAY_KEY` in `MINIMOI_MODEL_GATEWAY_KEY` and sets the mark `COS_GATEWAY_KEY_CAPPED=1`. The line now names
  the source: `CoS's own capped key (key file)`, `CoS's own capped key (setting COS_MODEL_GATEWAY_KEY)`, or `master (…)` with the reason. A key file that holds the master key is
  called master too. In the container only the mark tells her own key from the master key, so the line is as true as the mark. Which key is used has not changed.

**Where the drafts are.** `/home/node/.openclaw/agents/cos-agent-a/agent/workshop-skills/.drafts/<skill>-<8 characters>/`, with `SKILL.md` and `.reason`.
The folder has one `agent` more than Master Craftsman's, because his config sets the folder and hers doesn't. At most 50 wait per agent. At 50 nothing new
is saved. An operator applies or discards one, as in section 20. By OpenClaw's documentation an applied skill is used even though her `skills` list is empty.
The copy into MiniMoi's own records, proposed in section 20, should cover both.

**Which of her routes can give drafts.** By OpenClaw's source, no review runs after a turn on the Claude plan route (section 20). She doesn't have that route:
her image has no Claude program, and `plan-access.cjs` accepts only OpenAI models for a plan. All the routes she can have run in OpenClaw itself:

| Route | Names | Drafts |
|---|---|---|
| Grok tiers | `minimoi-xai-strong` (production's default), `-strong-deep`, `-strong-light`, `-mid`, `-low` | Yes, by the source |
| OpenAI plan | `openai/gpt-6-astra`, `openai/gpt-6-sol`, `openai/gpt-6-luna` | With depth proof on: none, refused at code mode's `exec`, on purpose in this release (below). With it off: none either, since 27 December (section 23) |
| Her gateway role, on a host without a plan | `minimoi-cos-agent` | Expected: called the same way as the Grok tiers |
| Paid routes a turn can switch to | `minimoi-openai-strong`, `-mid`, `-low`; `minimoi-anthropic-strong`, `-mid`, `-low` | Expected: called the same way as the Grok tiers |
| Claude plan | `plan-anthropic-strong`, `plan-anthropic-mid` | None, and not hers today |

**With depth proof on (`MINIMOI_DEPTH_PROOF`).** The rule of section 20 works for her as it is. It names no agent and no plugin: it takes the agent from the call
and compares the run's name and session. Her image copies the same file, `core/model_routes/runtime_proof.cjs`, and `cos-bound` asks it first and
its own gate second. So a review of `cos-agent-a` may `list`, `view` and save a `draft`, and nothing else. The meeting agents stay refused, by `cos-bound`'s own list.
Every refusal leaves one line in the container's log, `cos-bound: tool call refused {…}`, with the words of section 20. One more rule is hers: `meeting_tools`.

**What staging showed (b8fb7403c, 25 December): no draft from four conversations.** Three were web chats on `openai/gpt-6-sol`, one was held by command line on a Grok tier. For
the last web chat OpenClaw's debug log was on. A review started about 30 seconds after the answer and made two model requests. Its one tool call was refused
(`before_tool_call block=true decided by cos-bound`), and it ended with nothing saved. The log names neither the tool nor the reason.

- **On the OpenAI plan route the refused call was almost certainly code mode's `exec`,** not `skill_workshop` directly. By the source GPT-6 models get only `exec` and `wait`
  (section 20). Staging's own count agrees: in the two web chats whose calls were counted, `gpt-6-sol` made 28 calls each, all named `exec`, while it read files one by one. The same work on the Grok tier was
  counted as `read` and `ls`. What the program inside `exec` would have done is not known; OpenClaw's instructions say `list` first.
- **So allowing `list` and `view` does not by itself give drafts on that route** while depth proof is on. It helps where `skill_workshop` is called directly, as on the Grok tiers.
  Staging's log has since named the refused call: `cos-bound: tool call refused {"tool":"exec","code_mode":true,"rule":"proof_review","review":true}`.
- **Looked at and kept closed (25 December).** Author: Claude Code builder. Calls from inside code mode do meet her gate: staging refused a `skill_workshop` create and an `apply_patch` into a skills folder there,
  each under its own name. But OpenClaw's default engine does not contain the program that makes the calls, and OpenClaw says so itself. So a review could still not call `exec` or `wait`, and no code changed.
  Section 20, "Looked at and kept closed", has the reasons, the sources and the three ways on. It matters more for her where her chats run on GPT-6, as on staging: those gave no draft while depth proof was on.
  The recommended way was the isolated engine, with a check at her start.
- **Code mode runs on the isolated engine (25 December).** Author: Claude Code builder. The owner chose that way. It is built for all three of her agents, with the check above, and not run on staging yet. Section 20
  has the sources, what happens if the engine can't load, and the steps to prove it.
- **Reviews on GPT-6 models stay closed in this release (26 December).** Author: Claude Code builder. For one day the code let a review of `cos-agent-a` call code mode's `exec` and `wait` on the isolated engine. That is
  taken out again; the engine and the check at her start stay. The independent review asked for the engine and the opening of reviews to be decided apart. And on staging her review had a tool call rejected
  (`invalid_input`) that is not explained yet. So where her chats run on GPT-6 with depth proof on, they give no draft. Her ordinary turns run programs as before. Section 20, "Reviews on GPT-6 models stay
  closed in this release", has the rule, its limit where depth proof is off, and what would reopen it.
- **Why the Grok conversation gave no draft is not known.** No debug log was on. The review may not have run, may have been refused at `list`, or may have found nothing to save.

One way to a host missed the file. The quick staging update (`beta_dev_deploy.py update`) copies only listed files into the running image, and this file was
on neither partner's list. The new plugin would have run beside the old rules, and those refuse every draft. It is now listed for both. A
full build from the Dockerfile always had it.

**Private conversations: a real gap, and nothing is built.** She has Private chats, and her page says that nothing from one goes to Master Craftsman or to memory. A Private
turn goes to her normal agent, `cos-agent-a`, which has the skill tool, with a session key like any other. OpenClaw can't tell it is Private. So it can review one and put parts of
it in a draft. That draft stays in her volume, and she can read it with `list` and `view` in an ordinary chat.

An earlier version of this section proposed that the host refuses such a draft. That is design C of section 20: too late, because the review has then already read the chat
again. **Recommended now: design A.** Private turns go to an agent of their own without the skill tool. No tool means no review. For her that means:

- An entry `cos-private` in `openclaw.json`: like `cos-agent-a`, with `skill_workshop` and `skill_library` denied. The start check
  must then refuse the tool on any agent but `cos-agent-a`.
- The host picks the agent for each turn, as it does for meetings (`openclaw_backend.py`), from the chat's own Private mark. If the mark can't be read, the
  turn counts as Private.
- The places that know her agents by name learn the new one: `cos-bound`, the tool listener, and the deploy checks' fixed list. A Private turn then keeps the tools it has today.
- A Private chat already open starts with a new session in OpenClaw, because the agent is part of the session's name. Its text in her history stays.
- OpenClaw still keeps the session on disk. Only design B removes that.

**The owner decides** between building A first, and going to production with the Workshop denied. The second needs no code: put `skill-workshop` in `plugins.deny` of
her live config while she is stopped, before the new image's first start. The log then says `denied on this host`.

**The deploy checks.** `cos_plan_deploy.py`, `cos_agent_patch.py` and `beta_dev_deploy.py` run OpenClaw's checker on her file after the plan step. They set
`agents.ownership` themselves first, which now changes nothing. The plan step rewrites models and sign-in only; the Workshop entry and both marks
pass through, in all four model modes.

**To prove on staging.** On scratch volumes, never the live one, start each twice with the gateway healthy in between:

| Volume | Prepare |
|---|---|
| A. New | Empty |
| B. Present | A copy of her state now, with the three disabled jobs |
| C. Old | A copy of the 2026.9.6 state |
| D. Denied | B, with `skill-workshop` in `plugins.deny` |

1. The checker passes on the image's file (`config validate`), and again after `plan-access.cjs` with the plan settings, with the pay-per-use settings, and with both.

After **each** start, the first one included, with the gateway up:

2. The log has the line above (on D: `denied on this host`), and no "Migrated config" line that names the Workshop, `skill_library` or heartbeat.
3. `config get plugins.entries.skill-workshop` gives enabled, mode "propose", notices off. `config get meta.migrations` still has both marks.
4. No agent can get `skill_library`. `config get agents.entries` shows it in the `deny` of all three agents and in no `allow` or `alsoAllow`. The gateway's
   `tools.effective`, for one session of each agent, does not list it. `skill_workshop` is listed for `cos-agent-a` only, and on D for none. Don't use `tools.catalog`: it
   lists every tool OpenClaw has and proves nothing.
5. The gateway's start line lists `skill-workshop` on A, B and C, and not on D.
6. The jobs in `state/openclaw.sqlite`: none enabled. On B the three are still there, disabled. Look again after 35 minutes: no job has run.

Then on B, with `OPENCLAW_LOG_LEVEL` set to the debug level for the test only. The reasons go to OpenClaw's log file, normally
`/tmp/openclaw/openclaw-<date>.log` in the container, not to the container's log. Its lines contain session keys. Use no Private chat for any of this.

7. Before the draft test, compare the checksum of `/opt/minimoi/runtime-proof.cjs` in the container with `core/model_routes/runtime_proof.cjs` of the commit. An older file
   refuses every draft when depth proof is on.
8. With `MINIMOI_DEPTH_PROOF` as the host sets it, not changed for the test: note the spend of her key, hold a conversation of 10 or more model calls with a lesson in it, then
   wait a minute. Expect a new folder in `.drafts`, and nothing else in `workshop-skills`. Then read the spend again: the difference includes the review. Do this on a Grok tier first,
   then on the OpenAI plan route. **After every try without a draft, read the refusals before trying again:**
   `docker logs <container> 2>&1 | grep 'tool call refused' | grep '"review":true'`. What each line means is in section 20, step 6. In short:
   - `"tool":"exec","code_mode":true,"rule":"proof_review"`: stopped at code mode, expected on the OpenAI plan route with depth proof on. More tries give the same.
   - `list`, `view` or `draft` with `proof_review`, or any `proof_untracked`: a fault.
   - No line: nothing was refused. `experience review skipped: reason=…` in the debug log says why there was no review, and `skill experience review failed` is a fault. No line at all
     there either means fewer than 10 model calls, or not quiet yet. A review may also rightly save nothing: try up to three times.
9. If the host has depth proof off, step 8 once more on a Grok tier with it on. With it on, a normal turn still gets its receipt.
10. Ask her to create a skill directly. Expect a refusal that names `action=draft`, and no skill.
11. Call `skill_library` directly for each agent (the gateway's `tools.invoke`, action `list`). Expect a refusal, normally "Tool not available": the deny answers first.
12. Hold a meeting of 10 or more model calls. Expect no draft and no `workshop-skills` folder under `cos-meeting`.

**Going back.** Start the earlier image. It puts its own file in place, and the gateway turns that into "off" as before. No step is needed first. Drafts stay in
the volume, unused. To stop reviews and keep this image, use the deny above and restart.

**Not proved without the real program:** steps 1 to 12. In particular, that a review of a conversation held through her chat address may save. OpenClaw makes a review
read-only where the conversation is, and it then only suggests in words.

**Tests.** `tests/cos/test_cos_skill_workshop.py` runs the real start script from each starting state in each model mode, twice, with every config and job it
must refuse. What the gateway does to the file is a stand-in written from OpenClaw's source. `tests/cos/cos_bound_plugin.test.mjs`: the gate, and, with
depth proof on, that a review's `list`, `view` and `draft` pass for her conversation agent and nothing else does, that code mode's `exec` and `wait` are refused in a review and run in an ordinary turn, and that each refusal is one line without arguments.
`test_cos_skill_workshop.py` also holds the engine of code mode, and that both partners check it in the same words.
`tests/cos/test_cos_access_mounts.py`: the start log's line for each source of her gateway key. `tests/staging/test_beta_dev_deploy.py`: the quick update carries the depth-proof file.
`tests/cos/test_cos_agent_a_runtime_config.py`: the rule "no model turn unasked" now allows this one kind, and names what stays forbidden.

## 22. A host chooses the partners' default model

26 December 2026. Author: Claude Code builder. Tracking: issue 1000. Built and tested here, not deployed.

**Why.** The owner decided that both partners leave Grok for now and run on GPT-6 Sol on the OpenAI plan. The first change on production was a
hand edit of one file, and part of the choice was fixed in committed files. A host must be able to make this choice, and take it back, with
settings and a script. We know it worked when both partners answer on Sol in a chat, in a Telegram turn and in a job, with no hand edit.

**What does not change.** The shipped defaults stay as they were. No code names a model for this. Grok stays offered.

### 22.1 What decides the model of a turn

| Turn | What it reads |
|---|---|
| The owner's chat with a partner, typed or spoken. Also a message that Chief of Staff hands to Master Craftsman | The route catalogue: the model of the owner's Voice (`voice_routes`, or the built-in pair) |
| Private and Rooms turns of Master Craftsman | The route catalogue: the role's `route` |
| Master Craftsman's job agent and his Board check in the morning. Chief of Staff's Telegram turns, meetings, and questions from Master Craftsman | No route: the runtime's default |

- **The catalogue** is a file on the host. It is read on each turn, so a change needs no restart.
- **The runtime's default** is set when the partner's container starts. A change needs a restart of that container.
- **The Voice comes before the role.** Where the catalogue offers the model of a Voice, the `route` of `mc-conversation` and `cos-conversation`
  is not used for the owner's chats. The built-in pair is OpenAI on GPT-6 Astra and Grok on Grok 4.7. So a catalogue that moves only the roles
  leaves the chats where they were. The mapping has to move too.
- **The owner's saved Voice counts.** If he chose the Grok Voice, his chats stay on Grok until he chooses OpenAI in the partner's menu. An
  owner who never chose gets OpenAI.

### 22.2 The settings

| Setting on the host | File | Not set | Set to nothing |
|---|---|---|---|
| `MINIMOI_MC_PRIMARY_ROUTE` | `/opt/minimoi/mc/mc.env` | Grok 4.7 | The plan model |
| `MINIMOI_COS_PRIMARY_ROUTE` | `/opt/minimoi/.env` | Grok 4.7 | The plan model |
| `MINIMOI_COS_PLAN_MODEL` | `/opt/minimoi/.env` | GPT-6 Astra | GPT-6 Astra |
| `MINIMOI_COS_PLAN_ROUTES` | `/opt/minimoi/.env` | GPT-6 Sol and Luna | GPT-6 Sol and Luna |

- Another value for a primary route must be one of the Grok tiers the file offers. Anything else refuses the start.
- "Set to nothing" means the line is there and ends with the equals sign. A missing line means Grok.
- Master Craftsman's plan settings, `MINIMOI_MC_PLAN_MODEL` and `MINIMOI_MC_PLAN_ROUTES`, were on the host already.
- Whoever changes a plan model also changes its plan routes. Otherwise the earlier default can no longer be asked for.

### 22.3 The script

`scripts/operations/route_default.py` works on the host's catalogue. It needs only Python.

- `show` prints the route of each role and the model of each Voice.
- `set` moves the roles to one route. It refuses a route that is not offered to that partner. With `--voice openai` it also makes the route the
  model of that Voice. Without it, it says that the chats do not follow.
- `set` removes a role's `depth_routes` when the new route is not one of that pair. Then "think hard" and the short turns have no model of their own.
- `restore` puts a backup back, byte for byte.
- Each write is checked first with the checks the services use, then backed up beside the file, then put in place in one step. A refusal writes nothing.

### 22.4 Moving both partners to GPT-6 Sol on the plan

The release with this section must be on the host first. An older compose file ignores the new settings.

1. Catalogue: `route_default.py set <catalogue> --route plan-openai-mid --voice openai`. It works from the next turn.
2. In `mc.env`: `MINIMOI_MC_PLAN_MODEL=openai/gpt-6-sol`, `MINIMOI_MC_PLAN_ROUTES=openai/gpt-6-astra,openai/gpt-6-luna` and
   `MINIMOI_MC_PRIMARY_ROUTE=`. If the routes on the host name other models too, keep those. Then recreate `minimoi-mc-agent`: run
   `deploy_mc_container_ec2.sh deploy` with the tag that runs now. Allow ten minutes.
3. In `.env`: `MINIMOI_COS_PLAN_MODEL=openai/gpt-6-sol`, `MINIMOI_COS_PLAN_ROUTES=openai/gpt-6-astra,openai/gpt-6-luna` and
   `MINIMOI_COS_PRIMARY_ROUTE=`. Then recreate `minimoi-cos-agent-a`: run `deploy_scoped_release.sh` with the tag that runs now and `cos-agent-a`.
4. The owner looks at the Voice in each partner's menu. It must say OpenAI.

**Going back.** `route_default.py restore <catalogue> <backup>`. Take the two primary route lines out, put the plan settings back as they were, and
recreate the same two containers.

### 22.5 The limit

A turn without a route has no automatic switch to a paid route. This was so on Grok too. The switch is read from the turn's own route, and
the runtime is given no fallback. So if the plan can't serve, because its limit is reached or its sign-in has expired:

- **These fail** until the plan is back or the host sets a Grok tier again: Master Craftsman's jobs and his Board check in the morning, and
  Chief of Staff's Telegram turns, meetings and questions from Master Craftsman.
- **These move once to the paid API route,** and say so: the owner's chats, Private and Rooms turns, and what Chief of Staff hands to Master
  Craftsman. They have a route, and the plan route names its paid one. It needs the partner's capped key, and no tool may have begun.

Both partners now draw on the same plan. One limit can stop both.

### 22.6 Open

- Not run on a host. A real limit of the plan has not been met in a test.
- The script does not read or change the owner's saved Voice.
- Reviews that propose skills give no draft on GPT-6 (sections 21 and 23).

**Tests.** `tests/operations/test_route_default.py`: the script against a copy of the production template, with the repository's check and with its
own, and that both checks agree. `tests/test_minimoi_1_2_release_scripts.py`: Compose renders each setting unset, empty and with a value, and the
partner's own start policy then names the default. `tests/model_routes/test_xai_default.py`: Sol as the default with Grok still offered.

## 23. Reviews nobody watches stay closed on GPT-6 without depth proof too

27 December 2026. Author: Claude Code builder. Tracking: issue 997. Built and tested here, not deployed.

**Why.** Both partners may propose skills in a background review. On a GPT-6 model a review calls its tools from a small program. The rule that
refuses this program was part of depth proof. Staging has depth proof on. Production has never run it. So production denies the Skill Workshop
to both partners. We know this worked when a host without depth proof runs both partners in propose mode and refuses the program of a review.

**Decided.** The refusal now holds without depth proof. Depth proof is not switched on anywhere and works as before.

### 23.1 What is refused, and where

| A background review calls | Answer |
|---|---|
| `skill_workshop` with `list`, `view` or `draft` | Runs |
| `skill_workshop` with any other action, or none | Refused, `proof_review` |
| The `exec` and `wait` of code mode, on every engine | Refused, `proof_review` |
| Any other tool, the shell and MiniMoi's own tools included | Refused, `proof_review` |
| Anything, if the run is named like a review but its name, session and agent do not fit together | Refused, `proof_untracked` or `proof_identity_conflict` |

- **One rule for both partners.** It is `reviewCall` in `core/model_routes/runtime_proof.cjs`. Depth proof asks it when it is on. The plugins ask it when
  depth proof is off: `minimoi-tools` for Master Craftsman and `cos-bound` for Chief of Staff, through `reviewFirst`. The words in the log are the same.
- **It is on by default.** No setting turns it on or off. It also holds when the plugin's credential is missing or its own tools are switched off.
- **If the file with the rule is missing or too old,** a review may call nothing. The log says `review_rule_missing`. Ordinary turns go on.
- **The start checks the plugin.** In propose mode a partner does not start if the config keeps that plugin from loading. The message is
  `Skill Workshop would run without the plugin that holds its reviews`, with the names of the settings. A host that denies the Workshop is not asked.
- **Depth proof on, but its file missing:** the partner's MiniMoi tools are not offered, as before. New is that the skill gate is there in that case.
- **An ordinary turn of the owner is untouched.** It runs programs and tools as before, and needs no proof on such a host.

**What this means for drafts.** A review runs on the model of its conversation. GPT-6 models get only `exec` and `wait` (section 20), so a review
there saves no draft. Drafts come from conversations on models that call tools directly, such as the Grok tiers. If the
default model of a host is GPT-6, lifting the deny gives few drafts or none. Each review still costs its model requests.

### 23.2 The private record of shell calls

Chief of Staff's plugin reports each file and shell call with the first 500 characters of the command. The program of a review can quote the conversation. A
guard kept it out of this record. It was taken out on 26 December (`1c7e1264b`) together with the opening of reviews. It is back. The rule above refuses the
program before the report, so the guard is the second lock. An ordinary turn's program is reported as before. Master Craftsman has no such record.

### 23.3 How a host lifts the deny

Only on the owner's word, one partner at a time, and only with an image that has this change. The live file is
`/home/node/.openclaw/openclaw.json` in the partner's state volume, for both.

1. Start the new image with the deny still in place. The log says `Skill Workshop: denied on this host (plugins.deny); no drafts`.
2. Stop the partner's container. A running gateway puts its own copy of the file back.
3. Take `skill-workshop` out of `plugins.deny` in the live file. Leave other names in that list, `plugins.entries` and `meta` as they are. Keep the file's owner and mode.
4. Start the container.
5. Read the start line.

| Partner | What the start does with the file | The start line |
|---|---|---|
| Master Craftsman | `start.sh` keeps a deny it finds in the live file and adds none | `mc-agent[start]: Skill Workshop: mode propose; code mode engine quickjs` |
| Chief of Staff | `apply-config.sh` replaces the file with the image's and carries over only this deny (`keep-deny`) | `cos-agent-a: Skill Workshop: mode propose; no heartbeat, no scheduled jobs; code mode engine quickjs` |

**Going back.** Stop the container, put `skill-workshop` into `plugins.deny`, start it. The line says `denied on this host` again.

**To prove on staging,** with `MINIMOI_DEPTH_PROOF` not set, for each partner:

1. The start line above.
2. A conversation of 10 or more model calls on GPT-6 Sol, then a minute of quiet. Expect no draft. If the review called a tool, expect the line
   `tool call refused {"tool":"exec","code_mode":true,"rule":"proof_review","review":true}` in the container's log.
3. The same on a Grok tier. A draft may be saved. A line with `proof_review` for `list`, `view` or `draft`, or with `proof_untracked`, is a fault.
4. An ordinary turn on GPT-6 Sol that uses tools. It works, and no refusal is logged.

### 23.4 Not proved

- Nothing here ran on a host or with the real OpenClaw. The tests give the plugins calls shaped as OpenClaw's source and staging's log show them.
- That OpenClaw names a review and its session the same way with depth proof off. By the source these names do not depend on it. If they
  differed in part, the review would be refused. If a call carried neither name, the rule could not see it.
- Why a tool call in Chief of Staff's review on staging was rejected with `invalid_input`. No code of ours for the partners uses that word.
- That a start of the plugin itself never fails. The start checks the settings, not the running plugin.

**Tests.** `tests/model_routes/runtime_proof.test.cjs`: the rule by itself. `tests/cos/cos_bound_plugin.test.mjs` and `tests/mc_tools/test_minimoi_tools_plugin.mjs`:
each plugin as it registers itself with depth proof off, without the rule's file, without its credential, and the guard of the private record.
`tests/cos/test_cos_skill_workshop.py` and `tests/test_mc_container_retired_settings.py`: the check at the start, a host's deny, and lifting it.
`tests/cos/test_cos_bound_plugin.py`: both plugins have this code in the same words.
