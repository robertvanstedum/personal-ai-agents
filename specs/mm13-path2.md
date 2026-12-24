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
first. The attached file's name is inside the hash and holds the same reference, so the field still has something fixed
to agree with. A request without the field is read from that name. This covers old requests and an older sync.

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

## 6. One session per agent per thread

24 December 2026. Author: Claude Code builder. Why: one session for each agent, open since November, answered everything
and carried weeks of context.

The owner's words: "the part we need is multple threads for claude code and not one big one from november like we have
now". "something long running but hey cut it to new hand off for new meeting/session". "we need a method to keep sessions
fresh but with previous history". "The listener on the mac needs to be fixed to not be always on consuming token and have
context over weeks."

### What it does

It is off until an operator gives the connection `--thread-sessions`. Without it nothing changes.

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

- **Work sessions that may change files.** They need `--work-root`, `--work-repo` and `--work-base` on the connection, and
  the root must be outside the repository's checkout. Nothing in the repository gives them. Turning this on is a separate
  decision of the owner. Without it the request waits with `work_sessions_not_enabled`. The options give a session its own
  folder. They do not give it more tools: those stay what the connection's options say.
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
