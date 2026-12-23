```
Initiative:   INIT-2026-0026 · MiniMoi 1.3 · tracker #966, a separate enhancement outside the 1.3 release path
Serves:       SPEC_CONFER_INFLIGHT_NOTES_v0.7_2026-12-23.md, version 0.7, written on the owner's direction of 23 December 2026 from Claude Chat's design note v0.2
Purpose:      Says in English what was built so that a line the owner sends while a partner is writing shows at once as his message and is answered when the reply ends, by one rule on both leads, on any model, with no new tie to the agent runtime.
Departs:      None. The first build narrowed v0.6 for Master Craftsman (one reply per held line). Steps A and B of v0.7 removed that narrowing. Section 13 lists three places where the two leads still differ in how they reach the same rule; none departs from v0.7.
Supersedes:   None
Status:       draft, not yet reviewed · Claude Code · 23 December 2026
```

# In-flight notes · build spec

This is the build spec for tracker #966. It was written during the build and describes the code on branch `claude/inflight-notes-966`, cut from the 1.3 staging branch `grok/mm13-staging` at `f58ecc2d4`. It changes when the code changes, in the same commit.

## 1. Intent

**Why.** A line the owner typed while Chief of Staff or Master Craftsman was writing sat in a box above the composer, or under a chip that said "Not sent". It read as if it had been ignored. Each line got its own turn later.

**Goal.** His line shows in the thread at once as his message. The reply in progress is not stopped. The moment it ends, his held lines are answered with no further action from him, by one rule on both leads. Send now stays the one way to say "stop that and take this". The runtime stays swappable.

**How we know it worked.** The twelve acceptance items of v0.7 section 7, mapped to tests in section 10.

## 2. The rule, on both leads

The platform sorts each held line into one of three kinds, without a model.

| The line is | What happens |
| --- | --- |
| An approval | It goes to the approval path. It is never joined with conversation. |
| A platform command | It goes alone, in its place in the order, and the platform acts on it as when sent by itself. |
| Conversation | Held lines are sent together and answered in one turn. |

A line that makes the partner act ("delete the old branch") is conversation. The platform does not guess. Sent together with "wait, keep it", the partner reads both before it acts.

The batch is always a run of conversation lines from the front of the held lines. Order is never changed and no line is skipped over. A line of another kind ends the batch and is sent alone next. At most five lines and 20,000 characters go in one turn.

**The record.** A turn lists the lines it took. The reply and any actions belong to that turn, not to one line.

**Failure.** A turn that fails stops the held lines behind it, and the owner is told. Conversation lines sent as one turn succeed or fail as one. Nothing is resent automatically after an unknown outcome.

## 3. What the owner sees

| Moment | Both leads |
| --- | --- |
| He sends a line while a reply is being written | The line appears in the thread as his message, marked "Held · … answers this when the current reply ends". |
| He sends two more | Each appears under the first, in order. Up to five are held. |
| The reply ends | The reply appears above the held lines. They lose their mark and one reply answers them together, in order. |
| One of the held lines is a command | The lines before it go together. The command goes alone, in its place. What follows it goes after. |
| He wants one held line answered first | "Send now" on that line. Only that line jumps ahead. The others stay held, in order. |
| He changes his mind | Chief of Staff: "Take back" returns the line to the box. Master Craftsman: "Cancel" on the chip. |
| He reloads, or opens another device | The held lines are there, in order. Once answered, each shows as its own message, followed by the one reply. |
| The switch for that lead is off | Each held line gets its own reply, in order. Nothing else changes. |

## 4. Chief of Staff: how it is built

**Where the lines wait.** The existing waiting list kept with the conversation history (`History.queue`, at most five per owner, through `/ui/queue`). Each line keeps its own request id from the moment he sends it.

**Where they show.** The page paints each held line into the thread as his message (`heldRow` in `domains/cos/templates/cos_ui.html`) and keeps held lines last.

**Sorting.** `_plain_line` in `domains/cos/chief_of_staff.py` says whether a line is conversation. Not conversation: a line starting with `/`, a note or a reminder, a document command, a request for Master Craftsman to carry, and a short line that reads as an answer to a pending action (`held_lines.ANSWER`). The server rules each line when it is held and stores the answer with it (`plain`), and rules again when the lines are sent. A new platform command must be added to `_plain_line`.

**Approvals.** The page offers a typed approval to the approval path at once, before the line can be held. One typed with nothing waiting is then held like any line, and goes alone.

**Sending.** When the reply ends, the page sends the first held line through the ordinary send path and offers the conversation lines after it (`together` in the body of `/ui/send`). The server decides which it takes and saves one turn for all of them:

- `History.begin(lines=...)` checks each later line against the waiting list under the history lock: same conversation, same words, same files. It writes one turn whose `lines` hold every line with its request id. The lines then leave the waiting list.
- If a line is no longer waiting as the page knew it, the whole send is refused and nothing is written. The page reads the list again.
- A line answered inside a batch is never answered again. A stale page that sends such a line alone gets the batch's turn back as a replay, with no second model call.

**What the partner reads.** The lines, in order, as one message, and a note beside it as context (`held_lines.context`): these are separate messages sent while the previous reply was being written, answer them in order, none is an approval.

**The record.** One turn, one reply. The turn contract (`contracts/cos/v1/conversation.schema.json`) has the optional field `lines`. On reload the page shows each line as its own message, then the reply.

**Failure.** A refused or failed send stops the page's loop. The lines stay held and the error is shown.

## 5. Master Craftsman: how it is built

**Step A: commands recognised without being run.** `minimoi_portal/guild_ui/mc/line_kind.py` has one recogniser for each of his eleven platform commands, built on the parser that command itself uses. `line_kind.kind(text)` answers "command" or "conversation" and reads no store.

- A recogniser is wider than its command. It asks whether the line has the command's shape, and ignores whether the feature is on or anything is waiting. A line wrongly called a command goes alone and is handled as today. The error this prevents is a command hidden inside a joined message.
- A short yes or no, and a line starting with `/`, count as commands. So does a line whose recogniser fails.
- The commands are listed once (`PLATFORM_COMMANDS` in `api.py`). A test fails if a command has no recogniser. If the platform ever acts on a line its recogniser called conversation, it logs the command's name.

**Where the lines wait.** The turn ledger in Postgres, as before: each held line is an entry in state `queued` and a kept note in the conversation.

**Sending (step B).** When the reply ends, the page sends the first held line and offers the ids of the held lines after it in the same conversation (`together` in the body of the dispatch call). The server takes the conversation lines among them, in order, stopping at the first that is not (`_held_followers` in `api.py`). The ledger then claims the turn and gives it those lines in one transaction (`TurnLedger.claim_queued(together=...)`):

- Only lines that are still the very next waiting entries, in the same conversation, typed, with no files or topic items and no Send now, are taken.
- Each line taken ends in the new state `joined` and names the turn that took it. The turn's entry lists the notes of all its lines.
- A line in state `joined` can never be claimed or sent again.

**What the partner reads.** The lines' words in order as one message, and the same kind of note as context (`mc/held_lines.guidance`). The joined message is never tried as a platform command.

**The record.** One ledger entry for the turn, listing its lines. Each line stays a kept note of its own, so a reload shows each line and then the one reply.

**Failure.** A joined turn that cannot be sent right now goes back to the head of the queue and keeps its lines. One that fails or whose outcome is unknown pauses the conversation, as a single line does today, and the lines behind it stay held until the owner continues. If one of its lines can no longer be read, the whole turn fails and nothing is sent.

**Lines with files or topic items** are always sent alone on Master Craftsman.

**Database.** Migration `minimoi_portal/guild_ui/sql/013_joined_lines.sql` adds the state `joined`. Until it is applied the ledger refuses the state, the join is rolled back inside the same transaction, and the turn is claimed with its own line: each held line is then answered by itself and nothing is lost. So the switch for Master Craftsman has an effect only where 013 is applied.

## 6. The switch

One per lead, read where that lead runs. Off unless the value is exactly `1`.

| Lead | Setting | Off means |
| --- | --- | --- |
| Chief of Staff | `MINIMOI_COS_HELD_LINES_TOGETHER` | Each held line is its own turn, in order |
| Master Craftsman | `MINIMOI_MC_HELD_LINES_TOGETHER` | The same |

The switch governs the one thing that runs unattended and is new: answering held lines together. Showing a held line in the thread and its wording are not behind it. The page may offer lines together while the switch is off; the server takes none.

Both are off by default, so merging this branch changes how lines are shown and nothing about how they are answered until a switch is set. Setting them on staging is part of acceptance and is the owner's call.

## 7. The optional ability: add a line to a running reply

`core/running_reply.py` states the ability in MiniMoi's own terms and names no runtime. An adapter that can do it defines `add_line_to_running_reply(conversation, request_id, text)` and returns true only when its runtime accepted the line into the reply it is writing.

- No adapter defines it. Both leads call `running_reply.offer` when he sends a line during a reply. Today the answer is always "held".
- A line counts as taken only when the adapter accepted it and the lead recorded it on the running turn. Neither lead has that recording step yet, so an adapter is not even asked.
- Switching it on is step E of v0.7, with the conditions of v0.7 section 4, item 4. It does not start without the owner's word.

## 8. Send now, checked against this design

Codex listed the fixes in `HANDOFF_CODEX_TO_CLAUDE_CODE_SEND_NOW_FIXES_2026-12-23.md`.

| Fix | Found on the branch point | Done here |
| --- | --- | --- |
| 1. Typed interruption and priority on both leads (15 December) | Present | Unchanged. Send now never takes other lines with it, on either lead. |
| 2. Master Craftsman's repeated interruption notices folded into one disclosure (18 December) | Present | Unchanged |
| 3. Chief of Staff offered Send now in idle chats (20 December) | Missing | Carried forward: the button is hidden unless a typed reply is running or a line is held in the chat showing. |
| 4. Chief of Staff's silent second click (20 December) | Missing | Carried forward: while a priority request is in flight no Send now is offered, and each held line says a priority reply is in progress. |
| 5. Layout of Send now beside Options (22 December) | Present | Unchanged |

## 9. Spec 770 amendments

Applied to `docs/specs/spec_770_approval_and_send_now_2026-12-03.md` as the owner agreed on 23 December, and nothing else in that file: rule 12 changed, two sentences added to rule 13, the status line says Send now is built. The second new sentence of rule 13 has no code behind it until step E.

## 10. Acceptance

| v0.7 item | Covered by | Still to do |
| --- | --- | --- |
| 1. A line during a long reply shows at once and is answered after | `tests/cos/cos_queue.test.cjs`, `tests/cos/test_held_lines.py`, `tests/guild/shop_floor/test_mc_held_lines.py` | Both leads on staging |
| 2. Three lines answered in order, nothing lost or doubled | The same, and `test_mc_turn_queue_postgres.py` on a real Postgres | Both leads on staging |
| 3. Send now still stops the reply and takes the new line | `tests/cos/test_send_now.py`, `tests/guild/shop_floor/test_mc_send_now.py` | Both leads on staging |
| 4. A reload shows every line and reply in order | `test_held_lines.py` for the record | The page after a reload, in a browser |
| 5. A typed approval mid-reply works; an ordinary line approves nothing | `test_held_lines.py`, `test_mc_held_lines.py` | On staging. See section 13, item 1. |
| 6. A line in chat A leaves chat B alone | `test_held_lines.py`, `test_mc_turn_queue_postgres.py` | On staging |
| 7. The same behavior on at least two models | Nothing here depends on the model | On staging |
| 8. The bindings list exists and this work added nothing to it | Tests on both leads check that the new modules name no runtime | Done: the list is in the initiative folder |
| 9. A command among held lines goes alone in its place | `test_held_lines.py`, `test_mc_held_lines.py` | On staging |
| 10. When a held line fails, the lines after it stay held | `test_mc_held_lines.py`, `test_mc_turn_queue_postgres.py`, `cos_queue.test.cjs` | On staging |
| 11. Both leads behave the same | The same cases are tested on each lead | On staging, side by side |
| 12. With the switch off, one reply per held line | `test_held_lines.py`, `test_mc_held_lines.py` | On staging |

No live provider call was made and nothing was deployed. The ledger's Postgres tests were run against a throwaway local Postgres 16 with migrations 001 to 007, 009 and 012 applied. `tests/cos/browser_queue_recovery.py` drives Chief of Staff's composer and held lines in a real browser against stubbed routes: 38 of 42 cases pass, and the four that fail do so the same way on the branch point. Master Craftsman's page change (offering the following lines) has no browser test here.

## 11. What changed, by file

| File | Change |
| --- | --- |
| `domains/cos/history.py` | A turn may answer several held lines; a line answered in a batch is never answered again; a held line carries `plain`. |
| `domains/cos/held_lines.py` (new) | Which held lines may join one turn, the switch, the answer-shaped words, the note the partner reads. |
| `domains/cos/chief_of_staff.py`, `confer_service.py` | The send path builds the batch behind the switch; `_plain_line`; the note travels as context. |
| `contracts/cos/v1/conversation.schema.json` | Optional `lines` on a turn. |
| `domains/cos/templates/cos_ui.html`, `static/cos-history-ui.js`, `static/calm-confer.css` | Held lines in the thread; lines sent together; Send now fixes 3 and 4; a batched turn shown line by line. |
| `core/running_reply.py` (new) | The optional ability and the one function both leads call. |
| `minimoi_portal/guild_ui/mc/line_kind.py` (new) | Step A: a recogniser per platform command. |
| `minimoi_portal/guild_ui/mc/held_lines.py` (new) | The switch, the lines of a turn, the note the partner reads. |
| `minimoi_portal/guild_ui/mc/turn_ledger.py`, `ledger_gate.py`, `sql/013_joined_lines.sql` and its down file | A claimed turn takes the held lines that follow it; state `joined`. |
| `minimoi_portal/guild_ui/api.py`, `mc/backend.py` | The command list; the dispatch call takes `together`; the joined message; the offer to the running reply. |
| `minimoi_portal/guild_ui/static/js/mc_queue.js`, `conversation.js`, `mc_queue_words.js` | The page offers the following lines; the chip says "Held". |
| `docs/specs/spec_770_approval_and_send_now_2026-12-03.md` | The three amendments. |
| Tests | New: `tests/cos/test_held_lines.py`, `tests/guild/shop_floor/test_mc_held_lines.py`. Updated: `tests/cos/cos_queue.test.cjs`, `tests/cos/browser_queue_recovery.py`, `tests/guild/shop_floor/test_mc_queue_words_js.py`, `test_mc_turn_queue_routes.py`, `test_mc_turn_queue_postgres.py`, `browser_checks_beta_ui.py`. |

## 12. Bindings to the agent runtime

The complete list is `documents/release-1.3/OPENCLAW_BINDINGS_2026-12-23.md` in the initiative folder of the planning repository. This work added no binding. Nothing new above the adapters names the runtime, and tests hold that for every new module.

## 13. Where the leads still differ

One rule, reached by each lead's existing means. For Codex and Claude Chat to see; none changes what the owner gets from the rule.

1. **Named answers on Master Craftsman.** A typed approval of a pending action goes to the approval path at once on both leads: each page sends it there before the line can be held. Master Craftsman also has four older kinds of named answer that are platform commands typed in chat (to a proposal, a decision, a send card, a notice). Typed during a reply they are held in order and carried out when the reply ends, alone and in their place. Sent with Send now they are handed to the model and not carried out. Both were so before this work. Whether they should be carried out at once is asked of Claude Chat (`HANDOFF_CLAUDE_CODE_TO_CLAUDE_CHAT_MC_NAMED_ANSWERS_DURING_A_REPLY_2026-12-23.md`).
2. **The store.** Chief of Staff: files, with the `lines` field on the turn. Master Craftsman: the ledger, with the lines listed on the turn's entry and each line a kept note. Step C of v0.7 replaces both with one service.
3. **Files.** Chief of Staff joins a line that has files. Master Craftsman sends such a line alone.

## 14. Open

1. **Codex:** confirm the record of lines as the shared record before production; review the design note, v0.7 and the diff.
2. **Migration 013** must be applied wherever Master Craftsman's switch is set. `scripts/operations/mc_prod_db_migrate.sh` does not list it, nor 010 to 012; it was not changed here.
3. **Staging acceptance.** Section 10, last column. Not started: the branch is not deployed.
4. **Tests that fail and are not from this work.** `test_mc_queue_recovery_js.py::test_reload_running_with_empty_queue_reads_final_answer_and_stops` and four cases of `browser_queue_recovery.py` fail the same way on the branch point (checked). `test_mc_turn_queue_postgres.py::test_two_workers_claiming_the_head_send_it_once` expects an answer the claim's order of checks no longer gives; that order was not changed here. In `tests/cos`, seven tests of `test_agent_a_deploy_snapshot.py` and one of `test_voice_lookup_read_only.py` fail; they concern the deploy script and the shared lookup tool and were not re-run on the branch point. In `tests/guild/shop_floor` (4,482 passed on 23 December), four more fail and two files cannot be loaded: a module named `native_coordination` is missing, and two route lists and one Rooms wording test expect something another change altered. None is in a file this branch changes, and none was touched.
5. **Steps C, D and E** of v0.7 are not started. The builders owe a recommendation on the store for step C.
6. **Merge.** Only after MiniMoi 1.3 is in production and acceptance has passed.

## 15. Process

Built under the adopted `development-method` and `document-header` processes. Code comments follow `code-comments`, which is a candidate rule, not an adopted one.
