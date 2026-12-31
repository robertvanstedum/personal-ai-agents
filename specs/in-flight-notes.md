```
Initiative:   INIT-2026-0026 · MiniMoi 1.3 · tracker #966, a separate enhancement outside the 1.3 release path
Serves:       SPEC_CONFER_INFLIGHT_NOTES_v0.8_2026-12-23.md, version 0.8, written by Codex after its review of 23 December 2026
Purpose:      Says in English what is built so that a line the owner sends while a partner is writing shows at once as his message and is answered when the reply ends, by one rule on both leads, on any model, with no new tie to the agent runtime.
Departs:      None from v0.8 in what the owner gets. Section 12 lists where the two leads reach the same rule by different means.
Supersedes:   None
Status:       draft · the corrections of v0.8 and of Codex's re-review are built; second re-review requested · Claude Code · 23 December 2026
```

# In-flight notes · build spec

This is the build spec for tracker #966. It describes the code on branch `claude/inflight-notes-966`, cut from the 1.3 staging branch `grok/mm13-staging` at `f58ecc2d4`. Codex reviewed the branch at `c69f5be68` and asked for six corrections (`reviews/CODEX_966_CONFER_REVIEW_2026-12-23.md`, then spec v0.8). Codex re-reviewed commit `6668e4b6f` and held staging on three delivery faults; section 15 lists them and what was done. This text describes the branch with all of it. The architecture in v0.8 sections 3 and 5 is the target; this document says what exists today.

## 1. Today

How a line travels on each lead today, with this branch. Both switches are off by default.

```mermaid
flowchart TD
    O[Owner sends a line] --> S{Platform sorts the line<br/>before the button}
    S -->|answer to a pending action| A[Approval path, at once]
    S -->|platform command| C{Button}
    S -->|conversation| V{Button}

    C -->|Send| H[Held, in order]
    C -->|Send now| F[Held first<br/>reply keeps running]
    V -->|Send, reply running| H
    V -->|Send now| I[Reply interrupted<br/>line answered next]

    H --> E[Reply ends]
    F --> E
    E --> Q{Store reads its own queue<br/>under one lock}
    Q -->|command at the front| P[Platform carries it out alone<br/>model not called]
    Q -->|conversation lines in a row<br/>switch on| J[One turn, lists every line id]
    Q -->|switch off| ONE[One turn per line]
    J --> M[Partner answers once]
    ONE --> M
    P --> N{Failed or unknown?}
    M --> N
    N -->|yes| Z[Pause kept in the store<br/>owner chooses]
    N -->|no| Q

    subgraph CoS[Chief of Staff store]
      Q1[Files: queue per owner,<br/>turns per conversation]
    end
    subgraph MC[Master Craftsman store]
      Q2[Postgres turn ledger,<br/>kept notes]
    end
    Q -.-> Q1
    Q -.-> Q2
```

## 2. Impact

| Module | Add, change, reuse or retire | What changes | Shared callers | How checked |
| --- | --- | --- | --- | --- |
| `domains/cos/history.py` | Change | The store claims a group from its own queue, head included, under the history lock. Every typed turn lists its lines. A pause is kept with the queue. Owner actions: retry, drop, send the rest. A command can be held first. | `chief_of_staff.py` only. Voice turns and `/chat` use `begin` without lines and are unchanged. | `tests/cos/test_held_lines.py`, `test_history*.py`, `test_send_now.py` |
| `domains/cos/chief_of_staff.py` | Change | The line is sorted before Send now is applied. The sort travels to the turn service. A held command is checked against the queue and removed only after it succeeded. A failure pauses. New route `/ui/queue/resume`. | The page; the signed-writes gate | `tests/cos/test_held_lines.py`, `test_cos_signed_writes_gate.py`, `test_send_now.py` |
| `domains/cos/confer_service.py` | Change | A turn marked conversation skips note, reminder, `/new` and carry parsing. | `chief_of_staff.py` | `test_held_lines.py` (the "Save a note" case) |
| `domains/cos/held_lines.py` | Change | Followers are chosen from queue items, and the page's offer can only shorten the group. | `chief_of_staff.py` | `test_held_lines.py` |
| `domains/cos/templates/cos_ui.html`, `static/calm-confer.css` | Change | Held sends say they come from the queue. A saved failure returned as HTTP 200 stops the loop. The pause is shown with its choices. Send now on a command shows the priority notice. | None | `tests/cos/cos_queue.test.cjs`, `tests/cos/browser_queue_recovery.py` |
| `contracts/cos/v1/conversation.schema.json` | Change | `lines` may hold one line; each line may carry `file_ids`. | Contract tests | `tests/cos_contracts` |
| `core/running_reply.py` | Change | The Boolean is replaced by accepted, declined and unknown, with block, record, release and settle steps. | Both leads call `offer` with no steps, so the answer is always "held". | `test_held_lines.py` with a fake adapter |
| `minimoi_portal/guild_ui/mc/turn_ledger.py`, `ledger_gate.py` | Change | A command can be held first without binding the running reply. Cancelling or expiring the head of a turn that was put back releases or expires its lines. Lines marked first are never joined. | `api.py`; Send now; the queue view | `test_mc_turn_queue_postgres.py` on Postgres 16, `test_mc_turn_queue_routes.py` |
| `minimoi_portal/guild_ui/mc/line_kind.py` | Change | `command(text)` is the sort for Send now. `alone(text)` marks a file request. Named send-card answers are recognised. | `api.py` | `test_mc_held_lines.py` |
| `minimoi_portal/guild_ui/mc/held_lines.py` | Change | `line_ids` and `first`. | `api.py` | `test_mc_held_lines.py` |
| `minimoi_portal/guild_ui/api.py` | Change | Send now sorts first, on the composer and on a held line. A command sent first is answered by the platform alone, streaming or not. A joined turn is never read as a file request. | The page; voice turns take the same functions with no first mark and are unchanged | `test_mc_send_now.py`, `test_mc_held_lines.py`, `test_mc_cost_probe.py` |
| `static/js/mc_queue.js`, `mc_queue_words.js` | Change | The chip for a command sent first, with no Send now on it. | None | `test_mc_queue_words_js.py` |
| Approval path, pending-action stores, voice, Spec 770 | Reuse | Not changed. | | Existing tests |
| `specs/in-flight-notes.md` | Change | This text. | | |

Nothing is retired. The corrections added no module.

## 3. The rule

The platform sorts each line before it looks at the button (v0.8 section 4, item 1).

| The line is | Send | Send now |
| --- | --- | --- |
| An answer to an item in the pending-action store | Approval path, at once | The same |
| Anything else the platform itself acts on (a command) | Held in order, carried out alone when its turn comes | Held first. The reply keeps running. The owner reads "This command will run first when the reply ends." The platform carries it out alone. The model never receives it. |
| Conversation | Held in order. Lines in a row are answered together where the switch is on. | The reply is interrupted and this line is answered next, alone. |

The sort is final. Joined words are never read again to decide anything: not as a command, a note, a reminder, a file request or an approval. A phrase that reads like an approval and matches nothing pending grants nothing.

## 4. What the owner sees

| Moment | Both leads |
| --- | --- |
| He sends a line while a reply is being written | It appears in the thread as his message, marked as held. |
| The reply ends | The held lines are answered in order with no further action from him. |
| He uses Send now on a command | The line moves to the front, marked "this command runs first when the reply ends". The reply is not stopped. |
| He uses Send now on conversation | The reply stops and the line is answered next. |
| A held line or its turn fails | Nothing behind it is sent. The pause is shown and stays after a reload, a restart and on another device. |
| He reloads | Each line shows as its own message, then the reply. |

Pause choices, on both leads: **Retry** is offered only when the failure is confirmed; after an unknown outcome the platform never sends the line again itself. The other choice leaves the failed line and sends the rest: **Send the rest** on Chief of Staff (**Drop it** when the failed line is a held command), **Continue** on Master Craftsman. A held line can be taken back at any time (**Take back**, **Cancel**).

## 5. Chief of Staff: how it is built

**The queue is the authority.** `History.begin(from_queue=True)` claims under the history lock. It refuses unless the head is in the queue, nothing is paused, no turn is pending, the lines are the consecutive front of the queue for that conversation, and each line's words and files match what was held. The page's offer can only shorten the group. Refusals: `queue_item_missing`, `held_paused`, `held_waiting`, `not_next`, `request_mismatch`, `not_joinable`. The page reads the queue again.

**The record.** Every typed turn given lines stores `lines`: request id, words, file names and file ids per line, in order. `history.line_ids(turn)` returns the ids for any turn. A single line whose request id is not a standard id keeps no list; its id is the turn's own.

**Crash windows.** The turn is appended first, then one write removes all its lines from the queue. If the process stops between the two, the next read (`History.held`) removes any queued line that a turn already lists. A replay of the head alone, of a follower alone, or of the group returns the recorded turn with no second model call.

**Classification through dispatch.** `_line_kind` sorts the line once. For a joined turn `_ui_turn` sets `operation` false and passes `conversation=True` to `ConferTurnService`, which then skips note, reminder, `/new` and carry parsing. "Save a note" followed by "buy milk" is one conversation turn with two ids and no note.

**Commands run at most once.** A held command has no turn, so its execution is recorded with the line. `command_begin` marks it started on disk before the platform acts. `command_end` settles it: carried out (it leaves the queue and its id is remembered, in one write), refused before anything was done (it stays first and may be retried), or unknown. A command found started and not settled was interrupted: it is refused `held_unknown`, the chat is paused as unknown, and the platform never runs it again. A timeout or any error other than the operation's own refusal is unknown. A repeat of a command already carried out runs nothing.

**Withdrawn stays withdrawn.** The id of a line he took back or dropped is remembered in the queue file (the newest 500). No page can hold it again, move it first, or send it as a fresh message under that id. He sends it again as a new message.

**Failure pause.** `History.fail` and crash recovery pause the lines behind a failed turn. A failure saved and returned as HTTP 200 counts. The pause lives in the queue file, so it holds across reloads, restarts and tabs, and it is per conversation. Reason `failed` means confirmed not delivered (`provider_unavailable`, `refused`, `spend_refused`, `operation_failed`); anything else is `unknown`. An owner stop pauses nothing.

**Owner recovery.** `POST /ui/queue/resume` with `retry`, `drop` or `send_rest`. Retry is refused while the outcome is unknown. Retrying a recorded turn holds its lines again under new ids that name the line they retry (`retry_of`); the failed turn stays in the record.

**Send now.** `_command_first` holds the command first (`queue_first`, or `queue_add(first=True)` from the composer) and answers at once. Nothing is interrupted and no turn is made. Send now on a held conversation line does not pass a pause, and every check that can refuse runs before the running reply is stopped.

## 6. Master Craftsman: how it is built

**The queue is the authority.** `TurnLedger.claim_queued` takes followers only if they are the very next waiting entries, in the offered order, same conversation, typed, without files, topic items, Send now or the first mark. Lines are kept notes and cannot change after they are held. A withdrawn head is refused; a skipped command or changed order leaves the head alone.

**The record.** `held_lines.line_ids(entry)` returns the kept-note ids of a turn's lines, one for a single line. A joined line is in state `joined` and names its turn.

**Every line accounted for.** A joined turn that is put back keeps its lines. If its head is then cancelled, the lines are held again, each by itself, and the cancelled entry lists none. If the head expires, its lines expire with it under their own ids.

**Classification through dispatch.** A joined turn is never tried as a platform command and never read as a file request. A line that asks for a file is never joined (`line_kind.alone`).

**Send now.** What waits in other chats never decides whether the reply stops (section 16). `_queue_turn` and `mc_turn_queue_now` sort with `line_kind.command`. A command gets the `first` mark and is ordered ahead; the running reply is not stopped. When its turn comes the platform carries it out and answers in its own words. If the platform finds nothing to act on, it says so itself (`_command_alone`). In neither case is the model called. This covers named answers to a proposal, a decision, a send card and a notice.

**Failure pause.** A failed or unknown turn sets the ledger's pause for the conversation, and dispatch is refused until the owner chooses.

**Retry.** `TurnLedger.retry_after` puts the failed turn back as waiting, first, with the lines it took, and lifts the pause, in one transaction. Only for a turn recorded `failed` whose pause says `failed`; an unknown outcome is refused. It goes through the existing Continue route with `retry: true`, so no route was added. The route also clears the portal's ten-minute "never dispatch this request twice" memory for that request, which is kept per process.

**When the kind of a held line cannot be read.** Send now on a held line reads the line's kind from the ledger and its kept note. If either cannot be read, nothing is promoted, no reply is stopped, and the owner is told to try again. The platform never falls back to "conversation".

**Database.** Migration `015_joined_lines.sql` adds the state `joined` (renumbered from 013 on 23 December: the staging line already uses 013 and 014 for the chat pair). It is applied nowhere. Without it each line is answered by itself and nothing is lost.

## 7. The switch

| Lead | Setting | Off means |
| --- | --- | --- |
| Chief of Staff | `MINIMOI_COS_HELD_LINES_TOGETHER` | Each held line is its own turn, in order |
| Master Craftsman | `MINIMOI_MC_HELD_LINES_TOGETHER` | The same |

Off unless exactly `1`. Both are off. The switch governs joining only. The sort before Send now, the queue checks, the record of lines and the failure pause are not behind it.

## 8. The optional ability: add a line to a running reply

`core/running_reply.py` names no runtime. `offer` asks an adapter only when the adapter has the ability, the turn is known, and the caller supplies all three steps: block, record, release. The adapter answers accepted, declined or unknown; an exception or anything else is unknown. Unknown returns `RECONCILE` and nothing is resent. `settle` resolves an unknown outcome before any retry. Both leads call `offer` with no steps, so no adapter is asked and every line is held. No live adapter was activated.

## 9. Spec 770

These corrections made no change to Spec 770 and need none. Rules 12 and 13 as amended on 23 December still describe the behaviour.

## 10. Checks

Run on the Mac on 23 December. No provider call, no deployment, no shared database.

| Check | Result |
| --- | --- |
| `tests/cos` and `tests/cos_contracts` | 2,641 passed, 8 failed. The 8 (seven in `test_agent_a_deploy_snapshot.py`, one in `test_voice_lookup_read_only.py`) failed the same way before this work. |
| `tests/guild/shop_floor` (`-k "not browser"`) | 4,509 passed, 5 failed, 2 files not loadable. The five and the two files failed the same way before this work: a missing module `native_coordination`, two route lists, one Rooms wording test, `test_mc_queue_recovery_js.py`. |
| Ledger on a throwaway Postgres 16, migrations 001 to 007, 009, 012, 013 | 64 passed, 1 failed: `test_two_workers_claiming_the_head_send_it_once`. The branch point's ledger code gives the same answer (run 8 times). |
| Page tests in node: `cos_queue`, `cos_stop`, `cos_history_navigation`, `cos_private_control` | Pass |
| Browser: `tests/cos/browser_queue_recovery.py` | 42 of 42. The four plain completion cases failed on the branch point because the test's chat records lacked `private` and `read_only`, which the page has required on reload since 21 December (`b34d15520`). The test was corrected; the page was right. |
| Browser: `tests/guild/shop_floor/browser_checks_mc_queue.py` | 22 of 22. Two cases expected the chip wording this build replaced and were corrected. Four new cases, at desktop and phone width: Retry after a confirmed failure, and a command sent with Send now held first while the reply goes on. Retry is shown hidden after an unknown outcome. |

## 11. Acceptance, v0.8 section 7

"Local" means proven by tests with stubbed models. Every item is pending on staging: nothing is deployed.

| # | Item | Local | Evidence |
| --- | --- | --- | --- |
| 1 | A line during a reply shows at once and is answered after | Pass | `test_held_lines.py`, `test_mc_held_lines.py`, page tests |
| 2 | Three lines, in order, nothing lost or doubled | Pass | Both held-line files; Postgres join tests |
| 3 | Send now on conversation interrupts | Pass | `test_send_now.py`, `test_mc_send_now.py` |
| 4 | Reload shows every line and reply | Pass on Chief of Staff (page test). Not browser-tested on Master Craftsman. | |
| 5 | Typed approval works; an ordinary line approves nothing | Pass | Both held-line files |
| 6 | Chat A leaves chat B alone | Pass | Pause isolation and queue tests |
| 7 | Two different models | Pending | Needs staging |
| 8 | Bindings list exists; nothing added | Pass | Tests that the modules name no runtime |
| 9 | A command among held lines goes alone | Pass | Both held-line files |
| 10 | A failed line holds the rest and the owner is told | Pass | Both; a failed middle command on each lead |
| 11 | Both leads the same in 1 to 10 | Pass locally, with the differences in section 12 | |
| 12 | Switch off: one reply per line | Pass | Both |
| 13 | Send now on a command, including named answers | Pass | Chief of Staff: three commands, composer and held line. Master Craftsman: seven commands while a reply streams, zero model calls. |
| 14 | Two lines that join into a command | Pass | "Save a note" and "buy milk" on Chief of Staff; four pairs on Master Craftsman, and one on the streaming path |
| 15 | Withdrawn head, skipped command, interrupted saving | Pass | Store tests on both; crash windows on Chief of Staff; requeue then cancel or expire on Postgres |
| 16 | Saved failure as HTTP 200, unknown delivery, retry, drop, send the rest, three adapter outcomes | Pass on both. Retry of a confirmed failure and refusal after an unknown outcome are tested on each lead, on Master Craftsman also on Postgres. | |

## 12. Where the leads still differ

1. **The store.** Files on Chief of Staff, the Postgres ledger on Master Craftsman. The shared service of v0.8 is separate work.
2. **Files.** Chief of Staff joins a line that has files. Master Craftsman sends it alone.
3. **Two commands sent first.** Chief of Staff orders them by when he pressed Send now. Master Craftsman orders them by when he first sent the lines.
4. **A request for Master Craftsman to carry, typed to Chief of Staff,** sorts as a command although the model takes part in carrying it.
5. **Retry.** Chief of Staff holds the failed lines again under new ids that name the lines they retry. Master Craftsman puts the same ledger entry back as waiting.
6. **Withdrawn lines.** Chief of Staff remembers withdrawn ids in the queue file. Master Craftsman's cancelled entry stays in the ledger in state `cancelled`, which no call can make wait again.

## 13. Open

1. **A command sent directly, with nothing held,** is not covered by the at-most-once record: that record belongs to held lines. Its own operation ids still make a note or reminder save once.
2. **Migration 015** is in no migration script (`scripts/operations/mc_prod_db_migrate.sh` also lacks 010 to 012). It must be applied on staging before Master Craftsman's switch has any effect.
3. **Old open tabs during a deploy** send held lines without the `from_queue` mark. The store's replay and settle rules still prevent a second answer, but such a tab does not get the new refusals.
4. **Browser coverage on Master Craftsman** now covers the Retry button and the chip of a command sent first. Not covered in a browser: what the page shows once that command is carried out, and a reload while lines are joined.
5. **Staging acceptance** for all sixteen items.
6. **Not started, by design:** the shared service, runtime replacement, portable memory, live steering, moving approval-bearing named answers to the pending-action store.

## 14. Process

Built under the adopted `development-method` and `document-header` processes. Code comments follow `code-comments`, which is a candidate rule. Review: Codex, 23 December, at `c69f5be68`: six corrections required. Codex, 23 December, at `6668e4b6f`: staging held on three blockers, plus retry on Master Craftsman and Send now during a pause; all addressed (section 15). Second re-review requested and not yet given.

## 15. Codex's re-review of `6668e4b6f`, and what was done

| Finding | Done | Test |
| --- | --- | --- |
| Chief of Staff could hold a withdrawn command again when a stale page sent Send now | Withdrawn ids are remembered; `queue_add`, `queue_first`, `begin` and `command_begin` refuse them | `test_a_withdrawn_command_is_not_held_again_by_a_stale_send_now`, `test_a_withdrawn_conversation_line_is_not_sent_by_a_stale_send_now` |
| Chief of Staff could run `/new` twice when the command could not be removed after it succeeded | Started-before, settled-after record on the held line; an unsettled command is unknown and never run again | `test_a_reset_that_succeeded_is_not_repeated_when_its_cleanup_failed` |
| A timeout while saving a note was offered for retry | Only the operation's own refusal is a confirmed failure; anything else is unknown | `test_a_command_that_timed_out_is_unknown_and_is_not_offered_for_retry` |
| Master Craftsman interrupted a reply when the kind of a held command could not be read | Nothing is promoted and nothing stopped; HTTP 503 | `test_send_now_on_a_held_line_whose_kind_cannot_be_read_changes_nothing` |
| Master Craftsman had no retry | `retry_after` on the ledger, the Continue route with `retry: true`, a Retry button shown only after a confirmed failure | `test_a_failed_turn_is_retried_first_with_its_lines_and_answered_once`, the Postgres test of the same name |
| Chief of Staff let Send now on a held line pass a pause | The pause is checked for Send now too, before anything is stopped | `test_send_now_on_a_held_line_does_not_pass_a_pause` |

A store refusal no longer sets a pause on Chief of Staff: only a line that was tried and could not be carried out does.

## 16. Send now while other chats have waiting lines (24 December 2026)

Why: on the 1.3 staging candidate, Send now on Master Craftsman did not stop the reply when any other chat had a line waiting. The stop was tied to the line's place in one list of all the owner's chats, and with one reply per chat switched on (`MC_RELAY_CHAT_PAIR`) a chat that is writing ranks last in that list.

**The rule, on both leads.** Send now on conversation stops the reply running in that chat, and the line is answered next in that chat, ahead of lines held there earlier. What waits in other chats does not matter.

- **The stop.** It goes to the one reply the line was bound to when it was sent (same owner, same chat, still running). The line's place in the queue only chooses the words the owner reads.
- **The place.** With split admission (with or without the pair) each chat has its own order, so the place is counted in the line's own chat. Without it one reply runs at a time for the owner, and the place is counted over all his lines.
- **Inside a chat,** a line sent ahead (Send now, a command sent first, a retry) is at the front. Under split admission the lines were taken strictly in the order sent; that departed from section 3 and is corrected.
- **Other chats** keep every line and their order. Send now does not stop their replies.

**Between chats** v0.8 does not set an order. The choice made here: Send now does not reserve a place. With the pair on, two chats may be answered at once; when both places are taken and one frees, the first chat to ask takes it. The page of the chat that was stopped asks within a few seconds of its reply ending. A reservation was rejected because a page that was closed after Send now would hold up every other chat.

**Chief of Staff** did not have the fault: `send_now.admission` finds the running reply by its chat and stops it without looking at any place in the queue. Nothing was changed there; tests now hold it to the rule.

Tests: `test_mc_send_now.py`, `test_mc_turn_queue_postgres.py`, `test_pair_on_split_postgres.py`, `test_split_admission_postgres.py`, `tests/cos/test_send_now.py`; 0, 1 and 5 lines waiting elsewhere.

## 17. A held message goes also when no page is open (31 December 2026)

Issue 1064, approved by the owner on 31 December 2026. Built by Claude Code, 31 December 2026. Master Craftsman only; Chief of Staff's half is section 18.

Why: a message held for Master Craftsman was sent only by an open page of his. With the page closed it waited until the owner came back.

**What was built.** The portal has a worker (`minimoi_portal/guild_ui/mc_queue_send.py`) that sends the first held message when its turn has come and no page has sent it. The answer is saved in the chat as always.

**An open page goes first.** It shows the answer as it is written. The worker sends a message only after it has itself seen that message able to go, at every look, for 8 seconds. It looks every 4 seconds, so a message leaves 8 to 12 seconds after its turn comes, plus up to 4 seconds to notice. The time is counted by the worker and starts again when the first message changes, was tried and put back, had to wait, or the portal restarted. No page change was needed: a page that loses the race drops its own attempt, shows that a reply is running, and shows the saved answer when it ends.

**Sent once.** The page's route and the worker call the same function (`api._send_waiting`), and the ledger's claim decides who sends. The order, one at a time per chat, the pause until Continue, Cancel until the claim, held lines answered together, and both kinds of refusal are the ledger's and unchanged. After a try that did not send it, the worker waits 15 seconds, then twice as long each time, up to 5 minutes.

**The owner's own turn.** It has the same context, tools and record as from the page; a test compares what Master Craftsman receives both ways. The worker passes what it established (`api.ServerTurn`: who the owner is, the name on his kept note, on the record) where a request would say it. It makes up no sign-in, token or cookie and calls no route.

**What it refuses.** The message stays in line for the page, with one log line of ids and a reason, when:

- the chat or the note is not on the record, or cannot be read;
- the line is not the owner's own typed message, or the owner this installation names is another;
- it is in a test chat whose test session would have ended, or where the test sign-in is closed;
- turns are switched off, or the reply could start work through a line that only a page's request can carry out (jobs or agent requests on, Master Craftsman's tools off).

**A restart.** What waits is found at the first look and sent once. A turn that was running becomes unknown and pauses its chat, as before.

**Cost.** One SELECT on one connection at each look, and no look while nothing waits: the ledger wakes the worker when something begins to wait. When all that waits is paused it looks every 30 seconds.

**The switch.** `MINIMOI_MC_QUEUE_SEND`, off by default, read as `MINIMOI_MC_WAKE` is. Off means no thread and nothing read. It needs the turn ledger and `MINIMOI_MC_TOOLS_PRINCIPAL`. It is in `docker-compose.staging.yml`, off unless the host sets it, and in no production file. No migration and no new right in the database.

**Known limits.**

1. Private is a state of one browser tab and is never sent to the server. A message held on the record and then left while the tab is set to Private is now sent by the server; that tab alone would have held it. Another tab on the record would already have sent it.
2. Signing out does not hold a message that was put in line while signed in. Cancel does.
3. An open page shows an answer the server started when it is saved, not word by word.
4. Each portal process looks after the messages it put in line itself, and after all that wait when it starts.
5. This covers Master Craftsman only. Chief of Staff's queue is separate code (`domains/cos/history.py`) with a switch of its own: section 18.

Tests: `test_mc_queue_send.py`, and `test_mc_queue_send_postgres.py` for the race between a page and two processes.

## 18. The same for Chief of Staff (31 December 2026)

Issue 1064, second half, approved by the owner on 31 December 2026. Built by Claude Code, 31 December 2026.

**What was built.** The CoS process (`minimoi-cos-scheduler`) has a worker, `domains/cos/queue_send.py`, with the rules of section 17: it sends the first held line of a chat after it has seen it able to go, at every look, for 8 seconds. It looks every 4 seconds. An open page goes first. A page that is open looks every 5 seconds whether a line it shows was sent elsewhere, and takes the row away; it shows a saved answer as it does for another device.

**Sent once.** Her store had what is needed: `History.begin`, and `command_begin` for a note, a reminder or /new, check a line and take it under the store's file lock, which every thread and process that opens the folder shares. Nothing was added there, no migration and no new right. One thing was corrected: a second sender that met a command still being carried out paused the chat as "unknown", and that pause stayed after the command had succeeded. It now goes when the command is recorded as carried out.

**The owner's own turn.** The page's route and the worker share `_take_send` and `_background_turn` in `chief_of_staff.py`. The worker passes the owner, his binding and the test mark explicitly, from the line that only his signed request can hold. It makes up no sign-in, signature or header and calls no route. A test compares what Chief of Staff receives both ways.

**What it refuses.** The line stays held for the page, with one log line of ids and a reason, when:

- the chat is private, read-only, missing or unreadable;
- the line or its chat belongs to a test session that would have ended (2 hours after the line was held), or this is not the staging standby;
- an attached file cannot be read;
- signed owner writes are not set up here, so no page could send either;
- her agent does not answer. The page would find out by failing, with the owner there to see it.

A held "yes" approves nothing, from the page or from the server: she takes an approval only when it is typed while the action waits (section 4).

**After a try that did not send it** the worker waits 15 seconds, then twice as long each time, up to 5 minutes. **After a restart** the first look finds what waits. A turn or command that was running stays unknown and is not sent again.

**Cost.** One small file at each look; a chat's turns are read only when they changed. No look while nothing is held; every 30 seconds when all of it waits for the owner.

**The switch.** `COS_QUEUE_SEND`, on only when exactly `1`, as her other switches. Off means no thread and nothing read. It needs the history and `COS_OWNER_PRINCIPAL`, which must be the id the portal signs for the owner: a line held under another id is never sent, and is logged once. It is in `docker-compose.staging.yml`, off unless the host sets it, and in no production file.

**Known limits.**

1. A command (a note, a reminder, /new) leaves no message in the chat, from the page or from the server. An open page only sees the row go.
2. Signing out does not hold a line that was held while signed in. Take back does.
3. An open page shows an answer the server started when it is saved, not word by word.
4. A line paused as "may or may not have been carried out" still needs the owner, as before. The server never tries it again.

Tests: `tests/cos/test_queue_send.py`, with her real store, and `tests/cos/cos_queue.test.cjs` for the page.
