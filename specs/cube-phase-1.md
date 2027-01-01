# The cube, Phase 1: what was built

INIT-2026-0038, Pillar 2. This is the build specification of what exists in the code. The design is the planning document
Architecture: Intelligent Partnership v0.3; the interfaces are CONTRACTS_P2_CUBE. It grows as each slice lands.
Nothing here is switched on on any host.

## Slice 1 · Who wrote it

**Why.** The Mac's sync is one authenticated caller that carries items several sessions wrote. Its token says who
delivered an item. The author was whatever the item said.

**What.** A writer signs an item with its own Ed25519 key as it writes it. A host holds public keys only and checks the
signature as the item enters the record.

| Part | Where |
|---|---|
| Sign, check, public-key registry | `core/caller_identity/seals.py` |
| What is signed for a note | `core/caller_identity/items.py`: its words, id, time, author, who said it, purpose, topic, reference, what it replaces |
| Where keys are found | `core/caller_identity/keys.py`: `MINIMOI_CALLER_KEYS_FILE` (public), `MINIMOI_CALLER_KEY_<CALLER>` or the Mac's Keychain (private). `MINIMOI_CALLER` says which caller a session is: the Keychain is asked for that one only |
| Signing a note | `scripts/mc_notes.py add`. A note that should be signed and cannot be is still written, unsigned, and stderr says why |
| Signing an ask or a reply | `core/agent_requests/ledger.py` `_sealed`: its words, ids, time, author, recipient, kind, work thread |
| Carrying it | `scripts/mc_host/supervision_sync.py`, only with `MINIMOI_SUPERVISION_SEALS=1` and whole exchanges |
| Checking | `core/occurrences/told.py` `note_judge` and `exchange_judge`; `Occurrences.ingest_notes` and `ingest_exchanges` |
| Kept beside the record | `core/occurrences/sql/002_callers.sql`: `guild.occurrence_callers`, `guild.intake_refused` |
| Making a key | `scripts/operations/caller_keys.py` |

| Answer | Meaning |
|---|---|
| verified | Signed by the caller the item names as author |
| relayed | Signed by another known caller, which vouches for delivery only |
| claimed | Not signed. The author is what the item says |
| refused | Signed wrongly, by a caller that may not write this source, or unsigned after that author's `sealed_from`. Not taken in; counted in `guild.intake_refused`, without its words |

**Switching on, in this order.** 1. Apply migration 002. 2. Make a key per writer. 3. Put the public-key file on the host
and set `MINIMOI_CALLER_KEYS_FILE` for the portal and Chief of Staff's scheduler. 4. On the Mac set it, with
`MINIMOI_CALLER`, in each tool's own configuration. 5. Tell the sync to carry seals, after the host runs this code: an
older door refuses the whole report. 6. When
`guild.occurrence_callers` shows a writer verified, add its `sealed_from`. Off: unset the setting.
With the setting on and the file unusable, or 002 missing, notes wait and nothing is taken in unchecked.

**Chief of Staff's writes.** `POST /event` was the one write route with no caller identity. It now takes only Guild's
Design/Dev agent, signed with its own key (`COS_EVENT_ASSERTION_KEY_FILE`, on both sides, with `COS_OWNER_ASSERTION_ENV`).
With no key it is closed and that agent writes its notice to the agenda file. `POST /chat` already needed a signature.

**Limits.**
- Sessions under one account on one workstation can read each other's keys: attribution, not isolation.
- An unsigned item dated before `sealed_from` is a claim, so a backdated forgery shows as unchecked, never as verified.
- `said_by` is signed by the writer; it is still the writer's word for what someone said.
- Signing needs the `cryptography` package in the Python that runs `scripts/mc_notes.py`.
- The partners are not yet shown the answer. That belongs to `where` and `read` (slice 3).

## Slice 2 · What happens on the server records itself

**Why.** Releases, jobs, backups and guarded actions reached a partner only by a live look-up. With the Mac asleep and no
session open, nothing recorded them.

`core/occurrences/producers.py`, run by one thread of the portal (`minimoi_portal/guild_ui/cube.py`) every 30 seconds.

| Producer | Reads | Becomes news |
|---|---|---|
| release | The deploy's status file; on staging, the delivery record | Each finished deploy, passed or failed; each promotion and rollback |
| job | Every host's watchdog report | A job that comes to need action, and its return |
| backup | The same reports | Never. Each completed backup is kept and can be opened; a failing one is a job's news |
| guard | The work threads' guard | An effect done, failed, lapsed, or with no confirmed result |

Each is read apart. One that cannot be read is logged, is not marked as heard from, and stops no other.

`Occurrences.ingest` is the one call for a single item. Its receipt says `recorded`, `same` or `held`. An item that comes
again and differs in its words, author, recipient, time, links or readers is held in `guild.intake_held`; the first stays.
Migration `003_producers.sql` widens two lists of 001 and adds two tables.

**Switching on.** Migration 003, then `MINIMOI_CUBE_PRODUCERS=1` on the portal, with `MINIMOI_OCCURRENCES=1`.

**Limits.** Exchanges, notes and files keep their own intake; a note whose id comes back with other words is still skipped,
not held. The guard's record has no time of its own for a result, so the time is this record's. The guard is asked about
the 40 most recent works.

## Slices 2b and 5 · What is owed, and whether all is well

`core/cube/`. One pass every five minutes, in the portal and in the supervisor; a database lock lets one through, so the
status goes on when either is down. Migration `004_obligations_and_status.sql`. Migration `008_exchange_request.sql` adds the
index the comparison needs at volume (staging: 11.2 s without it, 0.06 s with it, against a limit of 8 s). Switches: `MINIMOI_CUBE_OBLIGATIONS=1`,
`MINIMOI_CUBE_STATUS=1`.

**Owed.** Every ask in the record is followed. It is closed only by an entry on that same request, dated after the ask: a
result from who owes it (`met`), a cancel from who asked (`withdrawn`), a cancel from anyone else (`closed_without_result`).
A receipt or progress closes nothing. `agent_requests.py ask --review-by +4h` says when proof is wanted; it is signed with
the ask, and the sync carries it only with `MINIMOI_SUPERVISION_SEALS=1`. Past it, the ask is overdue. An ask without one
is reported as missing terms and does not count as missed work. `met` says proof arrived, not that the work is good.

**Well.** Yes only when every input was read, is fresh and passes. A known failure is a no, even beside something
unreadable. Anything else is "cannot say".

| Input | Passes when |
|---|---|
| verifier | It ran in the last 15 minutes and nothing is overdue |
| effects | No action has gone 15 minutes without a confirmed result, in every approval system |
| sources | Every required source was heard from within its bound |
| backup | No backup job of this host is failing, and one completed in the last 36 hours |
| owner_route | The warning route was tested in the last day (slice 6) |

**Limits.**
- Today the answer is "cannot say" at best: the task service's record is in a database this process has no login for, and
  the warning route is slice 6.
- Acceptance has columns and no writer yet: the ledger has no entry that means "I accept these terms".
- One edition of terms per ask: a ledger request cannot be changed. The key allows more.
- A request relayed from the host to the Mac is made anew there and loses its review time.

## Slice 6 · Who is told when it is not well

`core/cube/warn.py`, right after each pass, in the process that made it. Migration `005_warnings.sql`. Switch:
`MINIMOI_CUBE_NOTIFY=1`.

| State | Partners | Owner |
|---|---|---|
| Known fault | At once, in the record both read | At once, one message per incident |
| Cannot say | After 30 minutes | By the outside service, 60 minutes after the last "well" |
| Well again | The end of any incident they were told of | Nothing |

- The outside service hears "well" at the check's address, and otherwise a line at `/log`. The `/fail` route is never used:
  it pages at once. The address is stored under the name `cube-status` where `core/jobs/deadman.py` looks. None is stored.
  The 60 minutes are set at that service.
- A message is recorded before it is sent. No clear answer stays `unknown` and is never resent. A refusal, where nothing
  went, is tried again after 15 minutes, eight times at most.
- The route is tested once a day between 14:00 and 24:00 UTC, with a message that says it is a test.
- Off production every message goes to the test file (`core/owner_telegram.py`).

**Limits.** Partners read it at their next turn; nothing wakes them. An ask past its review time counts as a known fault,
so it reaches the owner at once.

## Slice 7 · Stop

`core/stop.py` (one file, so the runner bundles can carry it); the command is `scripts/operations/stop.py`. One JSON file on the host, named by `MINIMOI_STOP_FILE`,
is the authority. It needs no database, survives a reboot, and is read again each time something asks.

A stop names the whole installation, one piece of work, or one seat (an agent or a runner). It is asked:

| Where | What it bars |
|---|---|
| `ReceiptStore.claim` and `dispatch` | A partner action, at its claim and again as it goes out |
| The delegation dispatcher's `claim` and new effects | A delegated job, and each effect a running job starts |
| `work_threads.effect_claim` and `effect_start` | A merge, when it is handed out and again just before it runs |
| The work threads' pass | Asks to the builders. With a stop of the whole installation, none goes out |

The dispatcher leaves stopped work and stopped agents out when it picks the next job, in both protocol versions and in a
hand-over, so a stopped item never stands before other work. It asks once more with the item in hand.

A claim asked again after a lost reply answers as before: the runner never launches it, it reconciles it, and reconciling
ends an item that is stopped.

A stop also ends running delegated jobs: their runner is told so when it asks. Results, reconciling, cancelling and status
stay open.

**When even that fails.** If the file can be neither written nor moved, the command says NOT STOPPED and what to do by hand.
An unreadable file is reported as "not known", never as stopped or as clear.

**Fails closed.** A file that is missing or not understood bars all new work, and ends none that is running. A stop that
cannot be written, on a full disk for one, moves the file aside, which has the same effect, and says so.

**Never says "stopped" too early.** `stop.standing` says "cancellation pending" while anything sent out has no result.

**Switching on.** `stop.py --file F create`, mount the FOLDER that holds it read-only (a mounted single file would not see
a replaced one), then `MINIMOI_STOP_FILE` on the portal, Master Craftsman's tools and the delegation authority.

**Limits.**
- An ask a builder already holds is not recalled.
- A merge that has started cannot be called back, and `standing` names merges as not read.
- Supervision decisions and the task service do not ask yet. Neither carries out an effect itself.
- One file is the only authority. There is no copy in the database, so the two can never disagree.

**Who wrote it, as partners see it.** Beside each checked item: signed by its writer; passed on by a named sender, writer
not proved; or unsigned, writer not proved. An item with no mark was not checked. The same in the block on a turn, in the
list of what was not shown, and when one item is opened.

## Slice 3 · Where things stand, and opening an original

**`where`** (`core/cube/where.py`, `MINIMOI_CUBE_WHERE`). In front of what both partners already get at the start of a turn:
whether this installation is well and since when it was checked, what is waiting for a result with what is overdue first,
then what happened since they last read, as before. Up to 1,200 characters in front of the 3,600 there were.

- One function for both partners, reached through `told.turn`, so neither has its own version.
- **Unknown is never silence.** A part that cannot be read is named as not read. With the whole record out of reach the
  partner is told that, where before it was told nothing. A check older than 15 minutes counts as unknown, and the list
  of what is owed is then not repeated.
- What a partner may not see leaves no line, count or reference. Both the obligation and the ask itself are checked.
- **The status is judged again for each reader** (`status.for_reader`; Codex's review of 30 December). The pass looks at
  every row. What a partner hears counts and names only rows they may see. A failure they may not see becomes "cannot be
  said", never a number, a name or a yes. The comparison of what is owed and the status are each dated on their own, and
  either one too old, or dated more than two minutes ahead, is unknown.
- Only an answered turn moves the partner's place. A preview never does.

**`o-open`** lists everything waiting for a result, twenty at a time. It works in the two read tools the partners already
have: `minimoi_agent_notes` (note) and `cos_shared_lookup` (open).

**`read`** is `o-<number>` in those same tools, as before. Added: migration `006` records each opening, with who, which,
which part, and served, absent or denied. A partner is not told absent from denied. Nothing is served unless it is recorded.

**Limits.**
- A partner who is told "this part cannot be said in full here" learns that something exists they may not see, though not
  what, whose or how many. The alternative is to let a known failure pass as well.
- `owner_words`: the owner's message chooses up to three entries of the last 14 days that share at least two of its less
  common words, as whole words, and enough of them to matter; newer ones weigh more. So a clearance given on another request stands beside the question. Word for word only, English
  and other languages alike: another wording is not found. What stands only in a file is not found either: the record holds a file's
  revision, not its words. Quoting one never marks it as handed over. What an attached file
  says chooses nothing. Limit of 600 ms; past it the part is named as not read.
- Only typed turns were tested. Whether a voice turn should carry this block is open.


## Slice 4 · The turn record

`core/cube/turns.py`, migration `007`, `MINIMOI_CUBE_TURNS`. One row for each partner turn: when, which model was asked for,
which one the evidence says answered, what the record handed over, and how the turn ended (answered, cut off, stopped, failed).

- **No second copy of a conversation.** The owner's words are not kept. The reply is kept as a length and a fingerprint, so
  deleting a chat leaves none of its words here. This is narrower than contracts section 8, on purpose.
- What the record handed over is kept whole for 30 days, then only its fingerprint, and the row says so. Rows go after 12
  months. Clearing out happens when a turn is written; with the switch off nothing is written and nothing is cleared.
- Only a saved, ordinary chat has rows. The write itself decides (`turns.filed`), from the chat's saved record read again
  after the turn. No row for a Private, test, unfiled, off-record or imported chat, for a turn without a saved chat, or
  for a chat whose record cannot be read.
- An unknown model is empty, never filled in with the one asked for.
- It runs after the turn on its own thread. It cannot fail or delay one. A process that dies in that moment loses the row.

**Limits.**
- A turn is kept only when the record gave it a block. With `where` on that is every turn; without it, only turns with news.
- The other blocks a turn carries (Board, files, what was said elsewhere, initiative evidence) are not listed, so a turn
  cannot be replayed from its row.

### What the tools did, and what the answer names (migration `011`)

- One row for each tool call of a kept turn: tool, operation, names of the arguments, the references opened, how it ended,
  how long, and the length and fingerprint of the result. **Never what was asked or what came back.** Contracts section 8
  asked for the arguments and results themselves. Narrower on purpose: a deleted chat leaves no second copy. Goes after 30 days.
- The calls wait in the memory of the process until the turn ends, because only then is it known whether the chat may be
  kept. At most 200 turns and 200 calls each. A restart in between loses them.
- `turn_cited`: the references the answer itself names. No claim that these are all that influenced it.
- `guidance_revisions` holds a fingerprint of the platform's own fixed sentences in the block. `role_revision` stays empty:
  neither partner's agent reports which role it runs, and a setting is no evidence. That needs the next agent image.

## Slice 8 · Judgments and outcomes

`core/cube/judgments.py`, migration `010`, `MINIMOI_CUBE_JUDGMENTS`. A note whose writer marks it as a decision, an
assessment or a lesson becomes a judgment, linked to what it rests on and to what came of it.

- The writer marks it (`scripts/mc_notes.py add --kind decision --grounds r-…,n-…`, and `--outcome-of n-…` later). Nothing is
  guessed from words. Grounds are note or request ids; an o-number differs per host and is refused.
- `o-judgments` lists what still stands, ten at a time, in both partners' read tools. One that was replaced drops out and
  stays openable. The turn's picture says how many there are.
- Nothing is copied: the row names the note. A ground or outcome a partner may not see counts as "cannot be opened here".
- **Limit:** notes written before this carry no mark, so the list starts empty. It says that this is not "none was made".

## Notes, exchanges and files over the one receipt path

What comes in again under the same name with anything else in it (writer, time, words, relations, a file's hash) is kept in
`guild.intake_held`, and the first stays. Before, it was skipped without a word.

## The task service in the status

The guard's turn asks the task service once a minute how many effects have no confirmed result and how old the oldest is
(`GET /v1/effects/unconfirmed`, migration `009`). A reading older than its limit, or one that did not cover everything, is
"cannot say". The seat that asks needs the read scopes; without them it stays "cannot say".

## Slice 9 · Hardening and the drilled restore

`core/restore.py`, migration `012`, `MINIMOI_GRANT_WITNESS_FILE`. How each protection holds, the test that attacks it and
what it does not cover: `docs/HARDENING.md`. The drill is a real dump and restore in `tests/cube/test_restore.py`; the
attacks are in `tests/cube/test_probes.py`.

## Acceptance of a request (1 January 2027)

`agent_requests.py accept R --as X [--by +4h] ["text"]`. It writes an ordinary progress report whose first line is fixed: `Accepted this
request.` or `Accepted this request; result by 20270101T180000Z.` The Mac's sync, older readers and the writer's seal therefore carry it
unchanged. `core/cube/obligations.py` keeps the first acceptance of the party that owes the result. A promised time becomes the review time
only where the ask set none. A receipt stays what it was: a pickup.

## Entries of the handoff files (1 January 2027)

`core/occurrences/handoffs.py`, migration `013`, `MINIMOI_CUBE_HANDOFFS`. Each dated `###` entry of an initiative's `handoffs/*.md` of the last
14 days is an entry of the record, read once a minute from the verified copy. Both partners find it by asking about it. It is never handed
as news, because the file's new revision already is. Readers are the partners who hold read on the planning files at that moment.
