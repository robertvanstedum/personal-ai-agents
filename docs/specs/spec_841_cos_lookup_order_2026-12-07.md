# Spec 841: Chief of Staff looks in the current records first, the Vault last

**Version:** 0.1 · **Date:** 7 December 2026 · **Author:** Claude Code · **Decision owner:** the owner
**Status:** Draft for review. It approves no build, Dev update, merge or release.
**Defect:** #841. Line references are to `main` at `d51fab21`.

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
- Which production chats have the Vault on. The default is `guild-` only; the host's setting can add others.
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
5. **The newer record wins.** If sources disagree, Actions and the Board win over memory, memory over files, and files over the Vault. She says so when it matters. A file that is itself the official record for its subject, such as a Planning Studio initiative, wins over memory.
6. **The Vault is history, not status.** She never gives a Vault passage as the current state of anything without checking sources 1 to 3.
7. **A source that failed is not an empty source.** She says it could not be read. She does not say "nothing found", and does not quietly use the Vault instead.
8. **Existing routes stay.** Deployments and job health are Master Craftsman's. Changing public facts need a web search.

## What gets built

### A. A snapshot of Actions and the Board in every owner turn
- Open Actions: number, title, status, priority, who has it, due date. Board: active notes, newest first.
- At most 12 of each and 4,000 characters in total. If there are more, it gives the total and says the tool has the rest. It never looks complete when it is not.
- It carries the time it was read.
- Actions are read from CoS's own store in the same process. The Board is read through its existing signed read, with at most 300 ms. If that fails, the last good copy is used if it is under 5 minutes old, with its age. Otherwise the snapshot says the Board could not be read.
- A change made through CoS's tools refreshes the copy at once.
- The text is marked as data, not instructions.
- It goes after the stable part of the prompt (`CACHE_STABLE_END`), so it does not spoil caching.
- Owner turns only. Guildhall rooms and closed rooms never receive it.

### B. `cos_vault`, a read-only tool
- One operation, `search`, with `query` (up to 200 characters) and optional `after` and `before` dates.
- It runs in `cos-scheduler` behind the existing tool listener and the turn's binding. The agent never holds the Vault token.
- It uses the existing Vault client and grant. It can reach nothing CoS cannot reach today, and the setting that limits which chats may ask still applies.
- At most two searches per turn, 8 s each.
- **Private chats:** the platform decides from the chat's own record and marks the query private, as today (#532). An unreadable record counts as private. The model cannot set this.
- **Off-record turns** are refused, as today.
- **Citations:** the check on `[VAULT_SYNTHESIS]` text stays. It uses the passages the tool returned in that turn.
- A spoken lookup may use it, because it only reads. `cos-meeting` and `cos-closed` do not get it.

### C. One paragraph in her instructions
The order and rules 2 to 7, in plain words, in `COS_AGENTS.md`. It replaces scattered hints about where to look. It changes no manner or tone.

### D. A limit on everything before she starts
- The reads before a turn (operations status, waiting list, Board) run together, not one after another, and share **500 ms**.
- A read that misses the limit is named as not read in that turn. It finishes in the background and is ready for the next one.

### E. Timing for each step
The existing timing log gets a start and an end for each read before the turn and for each Vault search: names and milliseconds only, no text.

## Targets

| What | Target |
|---|---|
| Vault searches on turns that did not need one | 0 |
| Platform time before the agent is called | 500 ms at most on 95% of turns |
| "How many open actions do I have?" | No tool call; answered from the snapshot |
| Total reply time | Set after step 0. This spec does not promise that the order alone removes the 14 s |

## Steps

| Step | What | Waits on |
|---|---|---|
| 0 | Measure production: the Vault setting, the time of each step, whether `memory_search` works | The owner runs one read-only command |
| 1 | E, then B and C, and remove the search on every turn | Spec signed off |
| 2 | A and D | Step 1 reviewed |
| 3 | Dev check with the questions below, then production on the owner's word | Both reviewed, and Dev's move to its new machine finished |

Removing the search on every turn and adding the tool ship together, so CoS is never without the Vault.

If step 0 shows that most of the wait is elsewhere, this still ships, because the order is wrong in any case. The other cause gets its own defect.

## Tests

**Automated**
1. A greeting makes no Vault request and no tool call is forced.
2. No path calls the Vault before the agent starts: typed, spoken, Telegram.
3. `cos_vault` is refused outside a live turn, in meetings, off the record, in a chat the setting leaves out, and on the third call.
4. A private chat's query is marked private whatever the model sends. An unreadable record counts as private.
5. A citation the tool did not return in that turn is marked unsupported.
6. The snapshot states totals when shortened, shows its age, and says when the Board could not be read.
7. A note saved in one turn is in the next turn's snapshot.
8. Slow reads do not hold the turn past the limit.
9. Text in an Actions title or Board note that looks like an instruction stays marked as data.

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

## Questions for reviewers

1. Does anything still send `guild-…` conversations through `call_with_vault` and rely on the search on every turn? Guildhall rooms use `guildhall:…`, which the default `guild-` does not match.
2. Is 300 ms right for the signed Board read, or should the portal push changes instead?
3. Is rule 5's order of trust right where a file is newer than a memory?
4. Is there a way the snapshot could reach a room, a closed meeting or a message relayed by Master Craftsman?
