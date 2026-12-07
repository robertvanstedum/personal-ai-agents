# Spec 841: Chief of Staff looks in the current records first, the Vault last

**Version:** 0.2 · **Date:** 7 December 2026 · **Author:** Claude Code · **Decision owner:** the owner
**Status:** Draft for review. It approves no build, Dev update, merge or release.
**Defect:** #841. Line references are to `main` at `d51fab21`.

Version 0.2 takes in the first independent review (Claude, 7 December): who receives the snapshot, live voice, which chats may use the Vault, how old a copy may be, what the Board can report, and what `cos_vault` has to add. Codex could not review: its plan is at its limit until 11 December.

## In plain words

Where the Vault is on for a Chief of Staff (CoS) chat, the platform searches it before every reply, and CoS cannot start until the search is done. The Vault holds old conversations. Actions, the Board, her own memory and the files hold what is true now, and she reaches them only if she then decides to look.

This spec turns that round. Current records come first and are already in her hands when she starts. The Vault becomes something she opens only when the rest does not answer.

## The owner's rule (7 December 2026)

> "first search should not be to vault. it should be to the Action or Board, in the Openclaw direct memory, in a quick file system look up, and then the vault. Vault can't be first point of entry. The grounded truth of system and the fresh openclaw memory need to be first and fast then we [dig] into more as needed"

## What happens today

| Step before the model is called | Where | Bound | Applies to |
|---|---|---|---|
| Operations status, over HTTP | `chief_of_staff.py`, `_build_system_prompt` | 3 s | every turn |
| What is waiting on the owner, from the portal | `owner_waiting_client.py` | 1 s connect, 4 s read | every turn, when on |
| **Vault search on the owner's words** | `vault_context.py`, `call_with_vault` | 8 s | every turn in a chat where it is on |

They run one after another.

After that, each lookup she chooses (`cos_actions`, `cos_board`, `memory_search`, a file read) costs at least one more model call. On 7 December a production model call averaged 3.3 s. **So a source is fast only if it is already in the turn.** An instruction to "look in Actions first" alone would fix the order and make replies slower.

**Not known yet, and settled by step 0:**
- Which production chats have the Vault on. The default is `guild-` only. `cos_prod.sh vault on` adds `owner`, which is the owner's first chat and Telegram. Chats started later (`cosc-…`) match neither.
- Whether the Guild's chat still runs through CoS (`MINIMOI_GUILD_CHAT=cos`). If so, it sends `guild-…` conversations down this path.
- How long the waiting list takes. It reads its sources one after another.
- How the roughly 14 s outside the model divides. The Vault is a suspect, not a finding.
- Whether `memory_search` returns anything useful. The config sets `memory.search.provider` to `none`.

## The order

| | Source | What it is | How she gets it |
|---|---|---|---|
| 0 | This conversation | What was just said | Already in the session |
| 1 | **Actions and the Board** | The current record of work and notes | A short snapshot in every owner turn; the tools for detail |
| 2 | **Her memory** | `cos_memory.md`, OpenClaw's memory, her recent chats | `cos_memory.md` is already in the turn; the rest by one memory lookup |
| 3 | **Files** | Planning Studio, documents, operational data, the career folder | One bounded search in the folder that fits |
| 4 | **The Vault** | Old conversations across all agents | A new tool, `cos_vault`, on demand |

## Rules

1. **Nothing searches the Vault before she starts.** The search on every turn is removed, not shortened.
2. **No lookup without a question.** A greeting, thanks or small talk is answered at once.
3. **Stop at the first source that answers.** She goes on only when the answer is missing or incomplete.
4. **Go straight to a source the question names.** "What's on the Board?" goes to the Board. "What did we say in October?" or "check the Vault" may go straight to the Vault. The order is for questions that name no source.
5. **Which record wins.** First, the official record for the subject: Actions for agreed work, the Board for notes, Planning Studio for an initiative. Then the one with the later date. Only if that does not settle it: Actions and the Board, memory, files, the Vault. She says so when a disagreement matters.
6. **The Vault is history, not status.** She never gives a Vault passage as the current state of anything without checking sources 1 to 3.
7. **A source that failed is not an empty source.** She says it could not be read. She does not say "nothing found", and does not quietly use the Vault instead.
8. **Existing routes stay.** Deployments and job health are Master Craftsman's. Changing public facts need a web search.

## What gets built

### A. A snapshot of Actions and the Board

**Who receives it.** It is added in `ConferTurnService.handle`, after the turn's scope and verified origin are known, not in `_build_system_prompt`, which rooms and voice sessions share.

| Turn | Snapshot |
|---|---|
| The owner's typed turn (`owner`) | Yes |
| A spoken question that voice passes to CoS | Yes, through the same turn |
| Telegram (`service:telegram`) | Yes |
| The opening instructions of a live voice session | No. They are capped at 24,000 bytes, and a snapshot would go stale during the call |
| Relayed by Master Craftsman (`service:mc`) | No |
| Guildhall meetings, closed rooms, unbound turns | No |

**What it holds**
- **Actions:** the number of open items for each holder (CoS, the owner, Master Craftsman), then up to 12 items with id, title, status, priority, holder and due date. Overdue and due soon come first, then priority, then newest.
- **Board:** up to 12 active notes, newest first. The Board reports only whether there are more, so the snapshot says "12 shown, there are more", never a total.
- At most 4,000 characters. Titles and notes are shortened first, with a mark. Then the lowest items are dropped, and it says how many Actions were left out. Counts are never cut.
- The time each part was read.
- Marked as data, not instructions, and placed after `CACHE_STABLE_END`, so it does not spoil caching.

**How it is read**
- Actions come from CoS's own store, in the same process.
- The Board needs a new read-only entry with its own deadline. The existing tool works only inside a bound call and may take over 7 seconds.
- A change made through CoS's tools clears the copy at once.

### B. `cos_vault`, a read-only tool
- One operation, `search`, with `query` (up to 200 characters). The existing client already turns "in May" into dates, so there are no date fields.
- It runs in `cos-scheduler` behind the existing tool listener and the turn's binding. The agent never holds the Vault token.
- It uses the existing Vault client and grant, so it can reach no record CoS's grant does not allow today.
- At most two searches per turn, 8 s each.
- **Which turns:** decided by the platform from the verified origin and the chat, never from what the model sends. See D4.
- **Private chats:** the platform finds the chat from the turn's binding, reads its record and marks the query private (#532). An unreadable record counts as private.
- **Citations:** the passages from both searches are kept for that turn only, used to check `[VAULT_SYNTHESIS]` text after the reply, then discarded. The tool's answer carries the citation rule (`SYNTHESIS_RULE`).
- A spoken lookup may use it, because it only reads: `search` is added to `READ_OPERATIONS`. `cos-meeting` and `cos-closed` do not get it.

### C. One paragraph in her instructions
The order and rules 2 to 7, in plain words, in `COS_AGENTS.md`. It replaces the scattered hints there and in the system prompt, including "read current evidence" and the note on searching earlier chats. It names the real places: `cos_memory.md`, OpenClaw's memory if step 0 shows it works, and `/minimoi/cos/conversations` for recent chats. It changes no manner or tone.

### D. A limit on everything before she starts
- **The operations status read is dropped.** It asks `localhost:8768`, which the production setup does not run in that container, and job health is Master Craftsman's.
- The waiting list and the Board are read together, not one after the other. The limit is **500 ms**, confirmed or changed from step 0's figures before it is built.
- A read that misses the limit finishes in the background. Its result may be used later only within its maximum age: **5 minutes for the Board, 2 minutes for the waiting list**. It always shows the time it was read. Older than that, it is named as not read in this turn.

### E. Timing for each step
The existing timing log gets a start and an end for each read before the turn and for each Vault search: names and milliseconds only, no text. The new names are added to `STAGES` in `timing.py`, which silently drops any it does not know, and each Vault search gets its own item.

## Targets

| What | Target |
|---|---|
| Vault searches before the agent starts | 0 |
| Vault searches on the fixed questions below that should not need it | 0 |
| Platform time before the agent is called | 500 ms at most on 95% of turns |
| "How many open actions do I have?" | No tool call; answered from the snapshot |
| Total reply time | Set after step 0. This spec does not promise that the order alone removes the 14 s |

## Steps

| Step | What | Waits on |
|---|---|---|
| 0 | Measure production: the Vault and Guild chat settings, the time of each step, whether `memory_search` works | The owner runs one read-only command |
| 1 | E, then B and C, and remove the search on every turn | Spec signed off |
| 2 | A and D | Step 1 reviewed |
| 3 | Dev check with the questions below, then production on the owner's word | Both reviewed, Dev's move to its new machine finished, and a working Vault on Dev |

Removing the search on every turn and adding the tool ship together, so CoS is never without the Vault.

If step 0 shows that the Guild's chat still runs through CoS, that path comes back to review before step 1.

If step 0 shows that most of the wait is elsewhere, this still ships, because the order is wrong in any case. The other cause gets its own defect.

## Tests

**Automated**
1. A greeting makes no Vault request and no tool call is forced.
2. No path calls the Vault before the agent starts: typed, spoken, Telegram.
3. `cos_vault` is refused outside a live turn, in meetings, on turns relayed by Master Craftsman, in any chat or channel D4 leaves out, and on the third call. A spoken lookup is allowed.
4. A private chat's query is marked private whatever the model sends. An unreadable record counts as private.
5. A citation the tool did not return in that turn is marked unsupported.
6. The snapshot keeps its counts when shortened, says when there is more, shows its age, and says when the Board could not be read. A copy past its maximum age is never used.
7. A note saved in one turn is in the next turn's snapshot.
8. Slow reads do not hold the turn past the limit.
9. Each row of the "who receives it" table, and a voice session's opening instructions stay within their cap.
10. Text in an Actions title or Board note that looks like an instruction stays marked as data.

**On Dev, by the owner's kind of question**

| Question | Should use |
|---|---|
| "Good morning!" | Nothing |
| "How many action items do you have?" | Snapshot |
| "What's the latest post-it note?" | Snapshot |
| "What did I tell you I prefer for reports?" | Memory |
| "Where does the consulting initiative stand?" | Planning Studio files |
| "What did we say about voice in October?" | Vault |
| Something recorded nowhere | All four, then "I can't find it" |

Each is run three times and the sources used are read from the log, not from what she says.

## Undo

Revert the change; the pipeline deploys the revert. No data is moved or changed.

## Not in this spec

- **Master Craftsman.** He already uses the Vault on demand. Whether he follows the same order is a follow-up.
- Changing what the Vault holds, its index or its speed.
- CoS's model, manner or reply length.
- The wait inside the agent runtime before it calls the model.

## Decisions for the owner

| | Question | Recommendation |
|---|---|---|
| D1 | Put a snapshot of Actions and the Board in every owner turn, or have her look them up each time? | Snapshot. It adds up to about 1,000 tokens per model call and saves a call of about 3 s whenever the question is about them. |
| D2 | May she open the Vault on her own when the first three do not answer, or must she ask first? | On her own. It only reads, and asking would add a round trip. |
| D3 | Give Guildhall meetings `cos_vault`? | No. Other people's words are in the room. |
| D4 | Which of the owner's chats may use the Vault? | All of the owner's own chats on the CoS page, typed or spoken, including ones started later. Telegram stays out, as decided on 17 October. Today's setting would leave later chats out and let Telegram in. |

## Reviewers' questions, answered in the first review

1. **Does anything still rely on the search on every turn?** Yes, possibly: the Guild's chat, if it still runs through CoS. Step 0 checks.
2. **Is the Board's time limit right?** Unproven. Step 0 measures it. A short-lived copy is enough; pushing changes is not needed.
3. **Is the order of trust right?** Not as first written. Rule 5 is changed.
4. **Could the snapshot reach the wrong place?** Yes, as first written: rooms, relayed turns and voice sessions. Section A now says who receives it.
