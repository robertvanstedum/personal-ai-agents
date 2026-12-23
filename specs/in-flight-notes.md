```
Initiative:   INIT-2026-0026 · MiniMoi 1.3 · tracker #966, a separate enhancement outside the 1.3 release path
Serves:       SPEC_CONFER_INFLIGHT_NOTES_v0.6_2026-12-23.md, version 0.6, signed by the owner on 23 December 2026
Purpose:      Says in English what was built so that a line the owner sends while a partner is writing shows at once as his message and is answered when the reply ends, on any model, with no new tie to the agent runtime.
Departs:      Narrows v0.6 section 3 item 2 for Master Craftsman only: his held lines are answered in order with one reply each, not together (section 5). Not yet ruled by the owner. Built this way by Claude Code under the owner's instruction of 23 December to decide and not stop; it is for his ruling at review.
Supersedes:   None
Status:       draft, not yet reviewed · Claude Code · 23 December 2026
```

# In-flight notes · build spec

This is the build spec for tracker #966. It was written during the build and describes the code on branch `claude/inflight-notes-966`, cut from the 1.3 staging branch `grok/mm13-staging` at `f58ecc2d4`. It changes when the code changes, in the same commit.

## 1. Intent

**Why.** A line the owner typed while Chief of Staff or Master Craftsman was writing sat in a box above the composer, or under a chip that said "Not sent". It read as if it had been ignored. He had to wait, and each line got its own turn later.

**Goal.** His line shows in the thread at once as his message. The reply in progress is not stopped. The moment it ends, the held line is answered with no further action from him. Send now stays the one way to say "stop that and take this". The runtime stays swappable.

**How we know it worked.** The eight acceptance items of v0.6 section 6, mapped to tests in section 9.

## 2. What the owner sees

| Moment | Chief of Staff | Master Craftsman |
| --- | --- | --- |
| He sends a line while a reply is being written | The line appears in the thread as his message, last, marked "Held · CoS answers this when the current reply ends". | The line appears in the thread as his message, with "Held · MC answers this when the current reply ends". |
| He sends two more | Each appears under the first, in order. Up to five are held. | Each appears in order. The second says "Held · 2nd in line · answered after the current reply". Up to five are held. |
| The reply ends | The reply appears above the held lines. The held lines lose their mark and are answered. | The same. |
| Several plain lines were held | One reply answers them together, in order. | Each gets its own reply, in order (section 5). |
| One of the held lines is a command (`/new`, a note, a reminder, a document command, a request for Master Craftsman to carry) | The plain lines before it go together. The command goes alone, in its place. What follows it goes after. | Every line goes alone, so every command is handled as today. |
| He wants one held line answered first | "Send now" on that line. Only that line jumps ahead. The others stay held, in order. | The same. |
| He changes his mind | "Take back" puts the line back in the box and removes it from the thread. | "Cancel" on the chip, as before. |
| He reloads, or opens another device | The held lines are there, in order. After they are answered, each shows as its own message, followed by the reply. | The same. |

A held line is never an approval. A typed approval ("approved", "yes" when the action is the last thing shown) is not held: it goes to the approval path at once, while the reply runs, as before.

## 3. Chief of Staff: how it is built

**Where the lines wait.** Held lines use the existing waiting list kept with the conversation history (`History.queue`, at most five per owner, read and written through `/ui/queue`). Each line keeps its own request id from the moment he sends it. Nothing new is stored elsewhere.

**Where they show.** The page paints each held line into the thread as a message of his (`heldRow` in `domains/cos/templates/cos_ui.html`) and keeps the held lines last, so whatever is said before they are answered appears above them. The box above the composer now holds only a draft to recover and the retry for a waiting list that could not be read.

**How they are sent.** When the reply ends, the page sends the first held line through the ordinary send path and offers the lines after it (`together` in the body of `/ui/send`). The server decides which of them it takes (section 4) and saves one turn for all of them:

- `History.begin(lines=...)` checks each later line against the waiting list under the history lock: same conversation, same words, same files. It writes one turn whose `lines` hold every line with its request id, and whose `user_text` is the lines joined by a blank line. The lines then leave the waiting list.
- If a line is no longer waiting as the page knew it, the whole send is refused and nothing is written. The page reads the waiting list again and sends what is there.
- A line answered inside a batch is never answered again. A stale page, or a crash before the waiting list was cleaned, that sends such a line on its own gets the batch's turn back as a replay. No second model call is made.

**What the partner reads.** The lines, in order, as one message, and a short note beside it (`held_lines.context`) saying that these are separate messages sent while the previous reply was being written, to be answered in order, and that none is an approval. The note travels as context, never as the owner's words.

**What the record shows.** One turn with one reply. On reload the page shows each line of that turn as its own message, then the reply. The turn contract (`contracts/cos/v1/conversation.schema.json`) gains the optional field `lines`. Turns without it are unchanged.

**What did not change.** Stop, Send now, approvals, separation between chats, the recall log, and how a single message is sent.

## 4. Which lines go together

Only lines the platform would hand to Chief of Staff as ordinary conversation. The rule is `_plain_line` in `domains/cos/chief_of_staff.py`. A line is not plain when it starts with `/`, is a note or a reminder, is a document command, or asks Master Craftsman to carry a request to an agent. The server rules each line when it is held and stores the answer with it (`plain`), so the page knows which lines will go together. The server rules again when the lines are sent.

The batch is always a run of lines from the front of the waiting list. Order is never changed and no line is skipped over. A line that is not plain ends the batch. It is sent alone next, so the same code acts on it as when he sends it by itself. The batch also ends before the joined words would pass 20,000 characters, at five lines, and at a line whose file cannot be read.

A new platform command for Chief of Staff must be added to `_plain_line`. Otherwise it would reach her as conversation whenever it was typed as a later line during a running reply.

## 5. Master Craftsman: what is built, and what is narrowed

**Built.** A line sent during a reply was already saved as his note and shown in the thread. Its chip now says it is held and when it will be answered, and no longer says "Not sent". When the reply ends, the page sends the held lines in order with no action from him, as it did before. Nothing is lost or doubled.

**Narrowed.** v0.6 section 3 item 2 says several held lines are handed to the partner together. On Master Craftsman each held line is still its own turn with its own reply.

**Why.** Before a line reaches Master Craftsman, the platform checks it against eleven of its own commands (send cards, Board, notes and reminders, lessons, decisions, jobs and others). Each of those functions recognises its command and acts in one step. There is no way to ask "is this line a command?" without running it. Joining lines would hide a command from the platform, and the model would answer it instead of the platform acting on it. Sending each line alone keeps every command working exactly as today.

**What it would take.** Split each Master Craftsman command into "recognise" and "act", as Chief of Staff's already are. Then the rule of section 4 applies to both leads and the same batch can be built on the turn ledger. This is separate work for the owner to schedule.

The narrowing is marked in the code where it happens (`mc_queue.js`, above `pump`).

## 6. The optional ability: add a line to a running reply

`core/running_reply.py` states the ability in MiniMoi's own terms and names no runtime. An adapter that can do it defines `add_line_to_running_reply(conversation, request_id, text)` and returns true only when its runtime accepted the line into the reply it is writing.

- No adapter defines it. Both leads call `running_reply.offer` when he sends a line during a reply (Chief of Staff in `/ui/queue`, Master Craftsman in `_queue_turn`). Today the answer is always "held".
- A line counts as taken only when the adapter accepted it and the lead recorded it on the running turn. Neither lead has that recording step yet, so an adapter is not even asked. This prevents a line being answered twice.
- Switching the ability on for one runtime or model later needs that recording step for the lead concerned, and nothing on the page or in the rules. v0.5 holds what it takes on the current runtime.

Where the ability is off, refused or fails, section 3 or 5 applies. That is what happens everywhere today.

## 7. Send now, checked against this design

Codex listed the fixes in `HANDOFF_CODEX_TO_CLAUDE_CODE_SEND_NOW_FIXES_2026-12-23.md`. Each was checked on this branch.

| Fix | Found on the branch point | Done here |
| --- | --- | --- |
| 1. Typed interruption and priority on both leads (15 December) | Present. `tests/cos/test_send_now.py` and `tests/guild/shop_floor/test_mc_send_now.py` pass. | Nothing changed. Send now never takes other lines with it. |
| 2. Master Craftsman's repeated interruption notices folded into one disclosure (18 December) | Present in `mc_queue.js`. | Nothing changed. |
| 3. Chief of Staff offered Send now in idle chats (20 December) | Missing: the button was always shown. | Carried forward. The button is hidden unless a typed reply is running or a line is held in the chat showing. |
| 4. Chief of Staff's silent second click (20 December) | Missing: a held line offered Send now while the handler refused the click. | Carried forward. While a priority request is in flight no Send now is offered anywhere, and each held line says a priority reply is in progress, here or in another chat. The controls return when it settles, confirmed or not. |
| 5. Layout of Send now beside Options (22 December) | Present. | Nothing changed. |

Fixes 3 and 4 were rebuilt on the new held-line display, not applied as the old patches.

## 8. Spec 770 amendments

Applied to `docs/specs/spec_770_approval_and_send_now_2026-12-03.md` as v0.6 section 5 signed them, and nothing else in that file:

- **Rule 12** now reads: an ordinary Send during a typed reply is kept at once and offered to the running reply. If the runtime cannot take it, it is held and sent when the reply ends. It never stops the reply. Send now keeps its interrupt and priority.
- **Rule 13** keeps every word and gains two sentences: one reply may answer more than one of the owner's messages; a reply the runtime ended early to take the owner's message is not shown as stopped.
- **The status line** says Send now is built.

The second new sentence of rule 13 has no code behind it yet. It applies when an adapter switches the ability of section 6 on.

## 9. Acceptance

| v0.6 item | Covered by | Still to do |
| --- | --- | --- |
| 1. A line during a long reply shows at once, the reply finishes, the line is answered | `tests/cos/cos_queue.test.cjs`, `tests/cos/test_held_lines.py`, `tests/guild/shop_floor/test_mc_held_lines.py` | Both leads on staging |
| 2. Three lines, answered in order, nothing lost or doubled | The same three files | Both leads on staging |
| 3. Send now still stops the reply and takes the new line | `tests/cos/test_send_now.py`, `tests/guild/shop_floor/test_mc_send_now.py`, the Send now cases in `cos_queue.test.cjs` | Both leads on staging, including a second held correction |
| 4. A reload shows every line and reply in order | `test_held_lines.py` for the record | The page after a reload, in a browser |
| 5. A typed approval mid-reply works; an ordinary line approves nothing | `test_held_lines.py`, `test_mc_held_lines.py` | A typed approval mid-reply on staging |
| 6. A line in chat A leaves chat B alone | `test_held_lines.py` (a line from another chat is refused), the existing chat-scoped queue tests | On staging |
| 7. The same behavior on at least two models | Nothing here depends on the model | On staging |
| 8. The bindings list exists and this work added nothing to it | `test_held_lines.py` checks that no adapter defines the ability and that the new modules name no runtime | The list is in the initiative folder (section 11) |

No live provider call was made and nothing was deployed. `tests/cos/browser_queue_recovery.py` drives the composer and the held lines in a real browser against stubbed routes. It was updated for the new display and run: 38 of 42 cases pass. The four that fail (the two cases with no held line, at both widths) fail the same way on the branch point, at the reload step.

## 10. What changed, by file

| File | Change |
| --- | --- |
| `domains/cos/history.py` | A turn may answer several held lines (`begin(lines=...)`); a line answered in a batch is never answered again; a held line carries `plain`. |
| `domains/cos/held_lines.py` (new) | Which held lines may join one turn, and the note the partner reads. |
| `domains/cos/chief_of_staff.py` | The send path builds the batch; `_plain_line`; `/ui/queue` rules each line and offers it to the running reply. |
| `domains/cos/confer_service.py` | The note for a batch travels with the owner's message as context. |
| `contracts/cos/v1/conversation.schema.json` | Optional `lines` on a turn. |
| `domains/cos/templates/cos_ui.html`, `static/cos-history-ui.js`, `static/calm-confer.css` | Held lines in the thread; lines sent together; Send now fixes 3 and 4; a batched turn shown line by line. |
| `core/running_reply.py` (new) | The optional ability and the one function both leads call. |
| `minimoi_portal/guild_ui/api.py`, `mc/backend.py` | Master Craftsman offers a held line to the running reply; the ability is described on his adapter contract. |
| `minimoi_portal/guild_ui/static/js/mc_queue_words.js`, `mc_queue.js` | The chip says "Held"; the narrowing is marked. |
| `docs/specs/spec_770_approval_and_send_now_2026-12-03.md` | The three amendments of section 8. |
| Tests | `tests/cos/test_held_lines.py` and `tests/guild/shop_floor/test_mc_held_lines.py` (new); `tests/cos/cos_queue.test.cjs`, `tests/cos/browser_queue_recovery.py`, `tests/guild/shop_floor/test_mc_queue_words_js.py`, `tests/guild/shop_floor/browser_checks_beta_ui.py` (updated). |

## 11. Bindings to the agent runtime

The complete list is kept in the planning repository, in the initiative folder, as `documents/release-1.3/OPENCLAW_BINDINGS_2026-12-23.md`. It is a list only. Removing bindings is separate work for the owner to schedule.

This work added no binding. Nothing new above the adapters names the runtime. The two new modules name none, and a test holds that.

## 12. Open

1. **The owner's ruling on section 5.** Accept one reply per held line on Master Craftsman for now, or schedule the split of his commands first.
2. **Not behind a switch.** Held lines in the thread and lines answered together are on wherever this code runs, including production once merged. Send now keeps its own staging-only switch.
3. **Staging acceptance.** Section 9, last column. Not started: this branch has not been deployed.
4. **Review.** Codex reviews the diff. Two things to hold it to, from the 23 December handoff: no new tie to the runtime above the adapters, and the acceptance items that touch the record, approvals and chat separation.
5. **Tests that fail and are not from this work.** `tests/guild/shop_floor/test_mc_queue_recovery_js.py::test_reload_running_with_empty_queue_reads_final_answer_and_stops` fails on the branch point without this change (checked): it expects the ledger to be read without a conversation id. In the full `tests/cos` run of 23 December (2,378 passed), eight more fail: seven in `test_agent_a_deploy_snapshot.py` and one in `test_voice_lookup_read_only.py`. They concern the deploy script and the shared lookup tool, which this branch does not change; they were not re-run on the branch point. Four cases of `tests/cos/browser_queue_recovery.py` fail on the branch point too (checked; section 9). None was touched here.
6. **Merge.** Only after MiniMoi 1.3 is in production and acceptance has passed.

## 13. Process

Built under the adopted `development-method` and `document-header` processes. Code comments follow `code-comments`, which is a candidate rule, not an adopted one.
