# Spec 841: Chief of Staff looks in the current records first, the Vault last

**Version:** 0.6 · **Date:** 7 December 2026 · **Author:** Claude Code · **Decision owner:** the owner
**Status:** Reviewed and decided; ready to build in the steps below. It approves no merge, Dev update or release.
**Defect:** #841. Code facts are from `main` at `d51fab21`.

Version 0.3 took in Grok's review and the second Claude review, and became simpler: nothing is fetched while the owner waits. Version 0.4 settles the details both asked for before building. The design is unchanged.

Version 0.5 changes section A on the owner's word of 7 December: Actions and the Board no longer come with every message. Chief of Staff catches up once a day and then hears only what changed.

Version 0.6 follows the first staging check: the catch-up stays in the chat that received it (section A). It also adds the cross review.

## Cross review

Grok reviewed through its command line, against the code, unless the table says otherwise. All on 7 December 2026.

| What | Reviewer | Verdict | What changed |
|---|---|---|---|
| This spec, before building | Grok, and a second Claude review | Points raised | Versions 0.3 and 0.4 |
| Step 1, the Vault on demand (#847) | Grok | Signed off with changes | The lookup order is for the owner's own chats, not meetings |
| Step 2, first version (#850) | Grok | Signed off | Replaced when the owner changed D1 |
| Step 2, rebuilt | Grok | Needs changes | Overlapping messages, earlier comments, items opened and closed in between, clock-change Sundays, unreadable chats |
| Step 2, those fixes | Grok, three rounds | Needs changes, then no verdict given, then signed off | What the owner did to an item is told even when CoS then changes or closes it |
| Step 2, the design | A Grok review the owner supplied | No redesign needed | Two clarifications, answered in #850 |
| The catch-up staying in its chat | Grok | Signed off | Nothing |

Accepted, not fixed: when the owner edits a Board note and CoS then marks it done, the edit is not told. The note is off the Board, and CoS needed its current version to do that.

## In plain words

Where the Vault is on for a Chief of Staff (CoS) chat, the platform searches it before every reply, and CoS cannot start until the search is done. The Vault holds old conversations. Actions, the Board, CoS's own memory and the files hold what is true now, and CoS reaches them only if it then decides to look.

This spec turns that round. CoS catches up on the current records once a day, and then hears what changed. The Vault is something it opens only when the rest does not answer.

## The owner's rule (7 December 2026)

> "first search should not be to vault. it should be to the Action or Board, in the Openclaw direct memory, in a quick file system look up, and then the vault. Vault can't be first point of entry. The grounded truth of system and the fresh openclaw memory need to be first and fast then we [dig] into more as needed"

## What happens today

These run one after another, on every turn, before the agent is called:

| Step | Where | Can take |
|---|---|---|
| Operations status, over HTTP from `localhost:8768` | `chief_of_staff.py`, `_build_system_prompt` | up to 3 s |
| Old build log, a database query | `chief_of_staff.py`, `_read_build_state` | no limit set |
| What is waiting on the owner, from the portal, when on | `owner_waiting_client.py` | up to 1 s to connect, 4 s to read |
| **Vault search on the owner's words**, in chats where it is on | `vault_context.py`, `call_with_vault` | up to 8 s |

After that, each lookup CoS chooses costs at least one more model call. On 7 December a production model call averaged 3.3 s. **So a source is fast only if it is already in the turn.**

## The order

| | Source | How CoS gets it |
|---|---|---|
| 0 | This conversation | Already in the session |
| 1 | **Actions and the Board** | A catch-up with the first message of the day, then what changed (section A); the live list with one tool call |
| 2 | **Its memory** | `cos_memory.md` is already in the turn. OpenClaw's `memory_search` if step 0 shows it works. Recent chats are searched in `/minimoi/cos/conversations` |
| 3 | **Files** | One search in the folder that fits the subject |
| 4 | **The Vault** | A new tool, `cos_vault`, on demand |

## Rules

**The platform makes sure of these:**
1. Nothing searches the Vault before the agent starts.
2. No turn waits for the Board or the waiting list.
3. `cos_vault` works only on the turns in section B.

**CoS is instructed to follow these, and the Dev check measures them:**

4. No lookup without a question. A greeting, thanks or small talk is answered at once.
5. Stop at the first source that answers.
6. Go straight to a source the question names. "What did we say in October?" may go straight to the Vault.
7. If sources disagree: the official record for the subject wins (Actions for agreed work, the Board for notes, Planning Studio for an initiative), then the later date, then the order above.
8. The Vault is history. A Vault passage is never given as the current state of anything.
9. A source that could not be read is not an empty source. CoS says which one.
10. Deployments and job health stay with Master Craftsman, and changing public facts still need a web search.

## What gets built

### A. Keeping up with Actions and the Board

The owner, 7 December: "I don't expect a coworker to read the full action log before every time [I] speak to him."

| Message | What it brings |
|---|---|
| The first of the day | The whole picture below, once, whichever chat it is in. The day starts at 04:00 in `America/Chicago`, so a late evening is not a new morning |
| Later, something changed | Only the changes since the last message, once, at most 1,500 characters. CoS's own changes are left out |
| Later, nothing changed | Nothing |

- Asked about Actions or the Board, CoS looks at the live list. `cos_actions` gains `list` with `open_only`: the count, who has them and the items in the page's order, in one call.
- What CoS has been told is kept in one file beside the tool bindings, so a restart does not repeat the morning. It is saved after CoS has answered: a message that failed leaves its news for the next one.
- The text goes with the owner's message, not with the system text. The agent's session keeps messages and drops system text: on staging CoS named an action from the catch-up and took it back one message later, because its source was gone. The text says when it was read. The page and the chat's record keep only the owner's words.
- Only what CoS itself set on an item counts as known to it. What someone else did to the same item is still told, closed items included (for two days).
- A source that cannot be read is named in the day's first message, then left out until it can be. Its catch-up comes then.
- A staging UAT chat brings nothing and uses nothing up.

It is added in `ConferTurnService.handle`, once the turn's scope and verified origin are known. It is not added in `_build_system_prompt`, which rooms and voice sessions share.

| Turn | Can bring it |
|---|---|
| Typed by the owner on the CoS page (origin `owner`) | Yes |
| A question that direct voice passes to CoS (origin `owner`) | Yes |
| Telegram (`service:telegram`) | Yes |
| Relayed by Master Craftsman (`service:mc`) | No |
| Guildhall meetings and closed rooms | No |
| Unbound turns, including managed voice, which sends no binding | No |
| A live voice session's opening instructions | No: they are capped at 24,000 bytes and would go stale during the call |

**Actions**
- Read from CoS's own store, through `in_flight.rows_payload`. So the list and count match the Actions page: `closed_at` is empty, sorted by priority, then last moved.
- The number of open items, in all and for each value of `with` (`robert`, `cos`, `mc`).
- Then the first 12: id, title, status, priority, `with`, due date, and "overdue" when the day has passed in `America/Chicago`, by the same rule as the Actions page.

**Board**
- The scheduler keeps a copy of the newest 12 active notes. Section C's "Background copies" says how.
- A turn uses the copy as it is and never waits. The copy shows the time it was read.
- With no usable copy, the day's first message says the Board is not loaded and to use `cos_board`.
- The Board reports only whether there are more notes, so the text says "there are more", never a total.
- Its reader uses the Board's existing signing key and `notes.read` only. It is a new entry, because `CosBoardTool.serve` requires a bound call.

**Both**
- At most 4,000 characters. Long titles and notes are shortened with a mark, then the last items are dropped with a line saying so. Counts are never cut.
- Marked as data, not instructions. Kept out of the system text, so it does not spoil caching.

### B. `cos_vault`, a read-only tool

- One operation, `search`, with `query`, at most 200 characters.
- The tool's description tells CoS to write a period as "in October 2026". The existing client (`date_window`) turns that into dates. It does not understand "last week" or a bare "October".
- It runs in `cos-scheduler`, through `consumer.retrieve` and CoS's existing grant. The agent never holds the token.
- At most two searches per turn, 8 s each.

**Which turns.** The platform decides, from the turn's binding and never from the model:
- the origin is `owner`, and the turn is not a meeting;
- the chat is the `conversation_id` in the resolved binding's `source_ref` (`cosc-…`). It is never `audience`, which for the first chat is the session name `owner`. With no `source_ref`, the call is refused;
- that chat is not marked `uat`;
- if that chat is Private, or its record cannot be read, the query is marked private (#532).

This replaces `MINIMOI_VAULT_ASK_CONVERSATIONS`. The setting and `cos_prod.sh vault on|off` are retired. The Vault URL and token still turn the whole thing off when empty.

**Where it is registered.** In `LIMITS` and `READ_OPERATIONS`, with its own branch in the listener before the Actions one, which today takes anything left over. In the plugin: a `VAULT_SPEC` in the `offered` list, `BOUND`, the names given to `registerTool`, and the tool list in `openclaw.plugin.json`. In `openclaw.json`, allowed for `cos-agent-a` and denied for `cos-meeting` and `cos-closed`.

**Citations.** Each search's result is kept whole under the turn's id. A citation is supported if either search supports it, so neither search's `adjacent` passage is lost. After the reply, `[VAULT_SYNTHESIS]` text is checked and the platform's copy is discarded. The tool's answer carries `SYNTHESIS_RULE`. As today, text outside those marks is not checked.

### C. What is removed, and the background copies

- The Vault search in `call_with_vault`.
- The operations status read. Production runs nothing on that port in that container, and job health is Master Craftsman's.
- The old build log query. CoS's own instructions call it a legacy reference. The words "the build-state snapshot below" go from the system prompt. The path to the current build log stays.
- The wait for the portal's part of the waiting list. CoS's own saved items are still read fresh.

**Background copies.** There are two, each with its own reader, key and state: the Board, and the portal's part of the waiting list (the existing signed request in `owner_waiting_client.py`). The same small rules apply to both:
1. A reader refreshes its copy every 60 s. Only one refresh per copy runs at a time.
2. Only a successful read replaces the copy and its time. A failed read leaves both as they were.
3. A copy over 5 minutes old is not used. For the waiting list the turn says so; for the Board, section A says when.
4. The time shown is that copy's own, not the newest time after merging with CoS's own items.
5. A `cos_board` change discards the Board copy at once, also when the Board's reply was lost and the change may have been made. A refresh that began before the change is not kept, and another runs after it.
6. With `MINIMOI_OWNER_WAITING` off, the waiting list has no reader and the turn says nothing about it, as today.

### D. Instructions

One paragraph in `COS_AGENTS.md` with the order and rules 4 to 10, and the folder for each subject: Planning Studio for initiatives, the career folder for résumé and career, `/minimoi/data/guild/build_queue.json` for the build log, `/minimoi/docs` for documents. Existing paths are kept. Manner and tone do not change.

### E. Timing

- **Before the agent:** the existing `context_start`, `context_end`, `gateway_request_start` and `gateway_request_end` stages already cover this. No new stages are added.
- **Each Vault search:** the tool listener writes its own log line with the turn's id, the result code and the milliseconds. It does not use `VoiceTiming`, which belongs to another object and drops repeated stages.
- No words from the owner, CoS or the Vault are logged.

## Targets

| What | Target |
|---|---|
| Vault searches before the agent starts | 0 |
| Platform time before the agent is called | 200 ms at most on 95% of turns |
| "How many open actions do I have?" | At most one tool call, and the same number as the Actions page |
| Questions below that should not need the Vault | No Vault search in at least 9 of 10 runs |
| Total reply time | Set after step 0 |

**What gets slower:** a question that really needs the Vault, by about one model call. The day's first message carries up to about 1,000 more tokens. A question about Actions or the Board later in the day takes one lookup, about 3 s.

**What this does not promise:** that it removes the 14 s now spent outside the model. The Vault may not be on in the owner's current chat at all.

## Steps

| Step | What | Waits on |
|---|---|---|
| 0 | Measure production: the settings `MINIMOI_VAULT_ASK_CONVERSATIONS`, `MINIMOI_GUILD_CHAT` and `MINIMOI_OWNER_WAITING`, and the time of each stage for a few messages. On Dev: whether `memory_search` finds a known fact | The owner runs one read-only command for production |
| 1 | B, the Vault part of C, D and E, together, so CoS is never without the Vault | Spec signed off, owner's decisions, step 0 |
| 2 | A and the rest of C | Step 1 reviewed |
| 3 | Dev check, then production on the owner's word | Both reviewed, Dev on its new machine, a working Vault on Dev |

The Guild's chat can run through CoS (`MINIMOI_GUILD_CHAT=cos`), and those turns would lose the Vault. If step 0 finds it in use, that path comes back to review before step 1.

If most of the 14 s is elsewhere, this still ships, and the other cause gets its own defect.

## Tests

**Automated**
1. No Vault request happens before the agent is called: typed, direct voice, managed voice, Telegram, relayed, meeting.
2. Each row of both tables in section A.
3. `cos_vault` is refused for Telegram, relayed turns, meetings, unbound turns, UAT chats and a third call. It is allowed for a direct voice lookup.
4. In the owner's first chat, whose session is named `owner`, the real chat record decides whether the query is private.
5. A private chat's query is marked private whatever the model sends. So is one whose record cannot be read.
6. Citations from two searches are both accepted, each search's adjacent passage included. One the tool did not return is marked unsupported.
7. The Actions count and order match `rows_payload`, including after a change on the Actions page.
8. With the Board and portal not answering, a turn starts without waiting. A copy over 5 minutes old or missing is never used, and a failed read never makes a copy look newer.
9. After a verified `cos_board` change the old copy is never used, even if the next refresh fails or one was already running.
10. Text that looks like an instruction in a title or note stays inside the data marks.
11. The agent is really offered `cos_vault`, and `cos-meeting` and `cos-closed` are not.
12. An item due today is not overdue until midnight in Chicago.

**On Dev:** each question ten times, sources read from the log, not from what CoS says.

| Question | Should use |
|---|---|
| "Good morning!" | Nothing |
| "How many action items do you have?" | The day's catch-up, or one `cos_actions` call |
| "What's the latest post-it note?" | The day's catch-up, or one `cos_board` call |
| "What did I tell you I prefer for reports?" | Memory |
| "Where does the consulting initiative stand?" | Planning Studio |
| "What did we say about voice in October?" | The Vault |
| Something recorded nowhere | Memory, files and the Vault, then "I can't find it" |

## Undo

Revert the change; the pipeline deploys the revert. No data is moved or changed.

## Not in this spec

- Master Craftsman, who already uses the Vault on demand. Whether he follows the same order is a follow-up.
- What the Vault holds, its index or its speed.
- CoS's model, manner or reply length.
- The wait inside the agent runtime before it calls the model.

## Decisions for the owner

**Decided on 7 December 2026: the owner accepted all five recommendations, and later that day replaced D1.**

| | Question | Recommendation |
|---|---|---|
| D1 | Should Actions and the Board come with every message? | Yes, both. Grok advised leaving the Board out because waiting for it would slow replies. With a background copy nothing waits, and it keeps to the owner's rule. **Replaced by the owner the same day:** once a day, then only what changed (section A). |
| D2 | May CoS open the Vault on its own when the first three do not answer? | Yes. It only reads. |
| D3 | Should Guildhall meetings get the Vault? | No. Other people's words are in the room. |
| D4 | Which chats may use the Vault? | All of the owner's own chats on the CoS page, typed or through direct voice. Telegram cannot search it, as decided on 17 October. |
| D5 | Telegram and the owner's first CoS chat are one conversation, so something found in the Vault there can come up later on Telegram. Accept that? | Yes. It is the owner's own Telegram, and replies based on the Vault already stay in that conversation. The alternative is to give Telegram its own history, which breaks continuity. |
