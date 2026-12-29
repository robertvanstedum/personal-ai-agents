```
Initiative:   INIT-2026-0038 · MiniMoi product · Pillar 1
Serves:       SPEC_CENTRAL_INFORMATION_FLOW_v0.2_2026-12-29.md (v0.2, approved to build by the owner on 29 December 2026; the approval record sits beside it in the initiative's handoffs)
Purpose:      What was built for steps A and 0 so that both partners are told what the development team did, and can recover each original whole; and how it was checked
Departs:      Three places, each in section 6: one shared record instead of three sources read per partner; the partners reach an original through a read tool they already have; attached texts are not carried yet
Supersedes:   None
Status:       built by Claude Code, 29 December 2026; tests in section 5; staging state in section 7; not on production
```

# The partners are told what the development team did: steps A and 0

**Intent.** The owner was the handoff between his agents: after talking with a builder he had to explain it to
Master Craftsman or Chief of Staff, or carry documents across. The exchanges between builders did reach
production, but cut to 600 characters, shown to Master Craftsman as a count or 240 characters, and not to Chief of
Staff at all. The goal is the owner's first acceptance test: he leaves a discussion with a development agent, opens
either partner, and continues without explaining. This build is mediation only: capture, keep whole, hand on. It
decides nothing about what a thing means.

## 1. Step A: an exchange is kept whole

| Where | Before | Now |
|---|---|---|
| The Mac's sync (`scripts/mc_host/supervision_sync.py`) | cut each ask and reply to 600 characters | when its job has `MINIMOI_SUPERVISION_EXCHANGE_TEXT=whole`: the whole text, its length and SHA-256 as measured on the Mac, the request's own links (work thread, conversation, origin, size of an attached text), and `cut` when what travels is not exactly the original |
| The host (`core/supervision/store.py`, migration `005_exchanges_whole.sql`) | refused a text over 600 characters, and with it the whole report | keeps up to 64,000 characters exactly as sent, with length, digest, `cut` and links. A row once stored cut is replaced by its whole copy once, and never changed after |
| Staging's sync (`install_supervision_sync_dev.sh`) | carried no exchanges | carries them, whole (`MINIMOI_SUPERVISION_EXCHANGES=1`) |

A sync without the setting behaves exactly as before, so production's sync and production's host are unchanged
until both are released. **Order on a host: migration 005 first, then the sync's setting.** An older host refuses a
report with a longer text, and everything else in that report with it.

When whole, the sync keeps its own list of what it sent (`exchanges-sent-whole.json`), so every exchange of the last
seven days goes once more, whole.

## 2. Step 0: one record, two readers

`core/occurrences/`, off unless `MINIMOI_OCCURRENCES=1`. Migration `core/occurrences/sql/001_occurrences.sql`.

**The record.** One row per occurrence, in the envelope of spec section 4: its number, its source and the source's
own id and revision, when it happened and when it arrived, a structural sort (message, note, file revision), who
wrote it and to whom, the body whole with its length and digest, a pointer to where the original lives, its
relations as the source gave them, and who may see it. A row is never edited. The same thing arriving twice is one
row.

| Source | Becomes an occurrence when | Body |
|---|---|---|
| Exchanges between agents | the Mac's sync reports them | the whole text |
| The agents' notes | the Mac's sync brings new lines of the register | the whole note; who wrote it and on whose word stay apart |
| The owner's working files | the working-files copy shows a file at a revision not seen before | none: the pointer is the path, and the working-files lookup opens it under its own grant check |
| The Mac's sync itself | every call | not an occurrence: the time it was last heard from |

What counts as news for a partner is decided by when a thing happened: a partner starts one day before its first
turn, and anything that happened earlier is history for it, openable but never handed, however late a source brings
it. Something written while the Mac was away is news when it arrives, with both times. The record is brought up to
what the host holds when the Mac's sync brings something, every half minute while it calls, and at the start of a
partner's turn.

**A partner's turn.** Before Master Craftsman or Chief of Staff answers the owner, the platform adds what arrived
since that partner last read (`core/occurrences/told.py`): what happened most recently first, while it fits in 3,600 characters, one line
per request with its replies. Each line gives the time it happened, the time it arrived when that was later, and
its reference (`o-<number>`). An excerpt says it is one and of how many characters. If more arrived than fits, the
block says how many were not shown. It also says when the Mac's sync last called in, and says SILENT when that is
more than five minutes ago, also on a turn with nothing new.

Four things stay apart, as spec section 6 asks: arrived (the record), handed (`occurrence_handed`, written only
after the partner answered that turn), opened (`occurrence_opened`), acted on (not here). A turn that fails moves
nothing.

**Reading an original whole** (`core/occurrences/reading.py`). Master Craftsman: `minimoi_agent_notes` with `note`
set to `o-<number>`; `start` reads a long one from that character. Chief of Staff: `cos_shared_lookup` with `open`
set to `o-<number>`; `offset` likewise. `o-unshown` lists what was not shown, twenty at a time, and that listing
counts as handed.

**Chief of Staff reads; she does not reach.** The owner granted read-only on 29 December. Nothing here lets her post
to a builder: Master Craftsman is still her route.

## 3. Where it attaches

| Partner | Where | Placed |
|---|---|---|
| Master Craftsman | `minimoi_portal/guild_ui/api.py`, `_agent_state`: beside the agents' status, marked when the answer is complete | after the owner's words |
| Chief of Staff | `domains/cos/chief_of_staff.py`, `_with_happened`: in front of her catch-up, settled with it | before the owner's words |
| Arrivals | `minimoi_portal/guild_ui/supervision.py`, `arrived`: after a report or a notes call from the Mac | |

No tool definition, rule or agent container changed.

## 4. Must not break

- A record that is off, missing or unreadable never stops a turn, a sync call or a tool: the partner answers without the block.
- Words written by an agent are quoted on one line and cannot write the platform's marks.
- A row a partner may not see never leaves the database for it: every read filters on `readers`.
- Nothing unseen is marked as handed.
- A sync without the new settings sends byte for byte what it sent before.

## 5. Tests

`tests/occurrences/test_occurrences.py` (24, no database) and `tests/occurrences/test_occurrences_postgres.py` (10,
on a disposable PostgreSQL). Run on 29 December: 34 passed. Also run and passed: the tests that touch the sync, the
supervision store, the note register, Chief of Staff's catch-up, turn service and tools, and Master Craftsman's tools
(1,560 passed, 563 skipped). One existing test,
`test_connection_alerts_postgres.py::test_migration_004_runs_again...`, fails when run after other files and passes
alone; it does not touch this change. The complete suite was not run.

## 6. Departures from spec v0.2

1. **One shared record, not three sources read by each partner.** Spec step 0 reads "from what the hosts already
   hold". Chief of Staff's service cannot reach the note register's folder, and three sources read separately give
   no arrival time for a note and no single place to stand. So the sources are written into one table and both
   partners read that. In step 2 the same producers post to the work-thread log instead; the reading side does not
   change.
2. **An original is reached through a read tool the partner already has.** A new tool needs a rules revision and a
   restart of both agent containers. The proper reader is the work-thread reader of step 2.
3. **An attached text is not carried.** A request may have a text file attached on the Mac (up to 64 KB). Only its
   size travels. A partner cannot recover it yet, and the record says an attachment exists.

Also not in this build: a clock on the server, so with the Mac silent a changed file joins the record only at a
partner's next turn; a file that was removed; the server posting silence as an occurrence of its own (step 4);
waking a partner between turns (step 5, not granted).

## 7. Operating it

| What | How |
|---|---|
| Switch on, per service | `MINIMOI_OCCURRENCES=1` on the portal and on Chief of Staff's scheduler, after both migrations |
| Switch off | remove the setting and restart that service. The tables stay; nothing reads them |
| Staging's sync on the Mac | `scripts/mc_host/install_supervision_sync_dev.sh` (keeps its token; rewrites its job with the two settings) |
| What a partner would be handed now, without handing it | `python -c "from core.occurrences import record, told; r = record(); print(told.compose('mc', r.waiting('mc'), r.sources(), __import__('datetime').datetime.now(__import__('datetime').timezone.utc))[0])"` inside the service |
| Go back on a host | the container that ran before this build; the migrations add columns and tables only and can stay. First take the two settings off the Mac's sync for that host, or the older portal refuses its reports |
