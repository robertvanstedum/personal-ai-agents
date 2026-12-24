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
