```
Initiative:   INIT-2026-0026 · MiniMoi 1.3
Serves:       BUILD_SPEC_1.3.md v1.3; the listener spec v0.3; the owner's decisions on the three flows, 24 December 2026
Purpose:      What path 2 (work between agents through a work thread) contains, why, and how it was checked
Departs:      Nothing
Supersedes:   None
Status:       draft, built by Claude Code, 24 December 2026; not yet tested by Codex
```

# MiniMoi 1.3 path 2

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
