```
Initiative:   INIT-2026-0026, MiniMoi 1.3
Serves:       Not named: the author could not read the initiative's design file and version from this checkout. A question for the owner or Master Craftsman.
Purpose:      Set out the ways the owner and his agents could keep their shared actions, and record the path the owner picked after review.
Departs:      Files first: the list is kept in PostgreSQL. The owner gave his word on 25 December 2026 that status and coordination are a real need for it.
Supersedes:   Nothing. It put the desk design of draft pull request 980 (branch claude/guild-actions, file specs/guild-actions.md there) on hold.
Status:       closed. The owner picked path A. The home changed after Codex's review, from PostgreSQL to the partnership task service on files. The design is now specs/action-log.md   Claude Code   25 December 2026
```

# Action Log: which path

The owner asked on 25 December 2026 for a spec that Claude Chat and Codex review before a path is picked. Claude Chat reviewed it, and the owner picked. The pick is recorded first; the question and the paths follow as they were reviewed.

## The owner's pick

**Changed later the same day.** After Codex reviewed the home against the code, the owner deferred the storage choice to an architectural opinion, and Claude Chat and Codex both advised files first inside the partnership task service (home A3 below). The current design is in [action-log.md](action-log.md). What follows is the pick as first recorded.


**Path A, in PostgreSQL (home A2).** One Action Log for the whole installation. It belongs to no partner, and the other party to an action can be any agent.

His words on PostgreSQL, 25 December 2026: "we have Postgres now as unmovable part of solution. for this status coordination it is necessary I think. For curator files and other subject matter domains we should avoid needing the db for everything but it remains for key parts now, user rights and others included".

So the rule as he now states it: domain content, such as Curator's files, stays in files. The database is for the key shared parts: status, coordination and user rights.

Three additions, taken from Claude Chat's review on the owner's word:

1. **Carry the thread reference.** An action or note that belongs to a work thread carries that thread's reference, so it can be found from the thread. It is optional on the row and is never typed by hand.
2. **Move Chief of Staff's rows second.** First build the new list and prove it with new actions for both partners. Then move her rows, with the due-date reminders tested. Her current Actions list keeps working until then.
3. **Leave the helper question to use.** Start with actions the owner is a party to. Whether a helper's work for MC shows on the owner's list is decided later, from use.

**Still open before any build:** Codex checks home A2 against the code (question 7 below).

**Not picked:** paths B and C. Pull request 980 builds path C and is not merged. Its page, tool wiring and tests are reused for path A; its changes to the CoS store are dropped.

## The question

Where do the actions between the owner and his partner agents live, and who sees and works them?

## What the owner said

In his words, 25 December 2026:

- "the problem is I have no place to see everything"
- "it should be data like the build log ... these are actions and we close them or cancel over time"
- "I need to be able to work with mc or cos and have our own working list. However, allowing each to see the other and we share one list is not a bad idea if it supports collaboration."
- "it is more my list and I keep the action private to me and mc or for both to see, or for both to see and one responsible or both potentially able to work it. Then it's more like our daily scrum list."
- "mc and cos are different containers and now this is a link that will break if one is off line"
- "I am torn between wanting two independent domains but also needing to work together and for me to have a unified vision. Maybe it is ok that MiniMoi always has two partner agents but what about when a 3rd, 4th, 5th come on."

## What a path must do

| # | Need | Source |
| --- | --- | --- |
| 1 | The owner sees every action in one place | Owner |
| 2 | The owner and one partner can keep a working list between the two of them | Owner |
| 3 | An action can be private to one partner, or seen by several | Owner |
| 4 | An action can have one responsible partner, or be open for several to work | Owner |
| 5 | Actions are closed or cancelled over time, and the history stays | Owner |
| 6 | One partner's container being off does not stop the owner or the other partners | Owner |
| 7 | A third, fourth or fifth partner can join without a redesign | Owner |
| 8 | "Save this for later", said to a partner, lands where the owner sees it | The defect that started this work |
| 9 | Data as files; PostgreSQL only on real need | Standing rule |
| 10 | What one partner's surface gets, the other gets, or the difference is a conscious choice | Standing rule |
| 11 | The other party to an action can be any agent, not only CoS and MC | Claude Chat's review, from need 7 |

## What exists today

- **Chief of Staff's Actions.** Rows are files in the CoS store, one per action. Only the CoS scheduler container writes them. The record names who an action is with from a fixed set of three: the owner, CoS and Master Craftsman (MC).
- **The Build Log.** One data file on the Guild's data folder on the host. One store writes it under a file lock, with a journal and a receipt for each change. Today only the portal container has that folder mounted, and the portal does the writing.
- **MC.** No action list. He uses Board notes, which are stickies of 280 characters, and private working drafts that no page shows.
- **Pull request 980 (draft, not merged, not deployed).** It builds path C below.

## The paths

### Path A: one Action Log, as platform data

One list for the whole installation, kept the way the Build Log is kept: a data file on the host's data folder, written through one store with a lock, a journal and receipts. It belongs to no partner's domain.

- Each action says who sees it (one partner, several, or all) and who is responsible (one partner, several, or the owner).
- The owner has one page that shows everything, grouped by status or by date like the Build Log. Each partner's page is the same list filtered to that partner.
- Each partner has a tool to read, add, update and close. The tool shows a partner only what it may see.
- The other party is any agent, named by its id. A new partner or agent is a new name. No new list, page or store.
- CoS's existing rows move into the Action Log, and her Actions page becomes a view of it.

### Path B: each domain keeps its own list, and the owner gets one view over all of them

Each partner's domain owns its list and its store. CoS keeps hers as it is. MC gets one of his own. A new owner page reads every list and shows them together.

- The domains stay independent. A list is available whenever its own domain is up.
- The owner's page shows whatever lists it can reach, and says which it could not.
- An action lives in exactly one list. To share it with a second partner, it is handed over or copied, or the second partner is given read access to the first one's list.
- A new partner brings its own list, and the owner's page learns one more source.

### Path C: one list in the CoS store, with a desk on each row

What pull request 980 builds. The list stays in CoS's store. Each row has a desk, `cos` or `mc`. Both partners see every row. Only the desk's partner, and the owner, change or close it.

- Smallest change from today. It is built and tested.
- The Guild page and MC's tools need the CoS scheduler to be up.
- No private actions. No action worked by two partners.
- A third partner means another desk value in a store that belongs to CoS.

## How the paths compare

| Need | A: one Action Log | B: own lists, one view | C: CoS store with desks |
| --- | --- | --- | --- |
| 1. Owner sees everything in one place | Yes | Yes, read together; changes go to each list | Yes, with a filter set to both |
| 2. Working list with one partner | Yes, as a filter | Yes, natively | Yes, as a filter |
| 3. Private to one partner, or seen by several | Yes. Private is a filter in the tool, not a lock on the files | Private by default. Seen by several needs extra work | No. Everything is seen by both |
| 4. One responsible, or several can work it | Yes | One list, so one owner. Several needs extra work | One desk only |
| 5. Close or cancel, history kept | Yes | Yes | Yes |
| 6. One partner off does not stop the rest | Yes. It needs the store's host process, not a partner | Yes for the other lists | No. All of it needs the CoS scheduler |
| 7. Third to fifth partner | A new name | A new list and a new source for the owner's page | A new desk value in CoS's store |
| 8. "Save this for later" lands where the owner sees it | Yes | Yes | Yes |
| 9. Files first | Yes | Yes | Yes |
| 10. Same for both partners | Yes, by construction | Only if each list is built the same way | Mostly. CoS owns the store, MC is a guest |
| 11. Any agent as the other party | Yes, if agents are named by id from the start | Only agents that have their own list | No. The record names a fixed set of three |
| Work from here | Middle. New store and a move of CoS's rows. The page, tool wiring and tests in pull request 980 mostly carry over | Largest. A second store and tool, plus the owner's page over both | None. Built |

## Where the list could sit under path A

Claude Chat asked whether the list should sit in the database the work threads use, which both partners reach, instead of a data file only the portal has mounted. Checked against the code on 25 December 2026:

- **The work-thread record is in PostgreSQL.** The portal reads and writes it, acting for the owner, MC and the builder agents. The database itself leaves out threads a reader is not on.
- **CoS does not use work threads today.** By the owner's earlier decision she reaches the agents only through MC. So "both partners already reach it for work threads" is not exact.
- **Both partners' containers do reach the same PostgreSQL server.** The production compose file makes the portal, the CoS bot and the CoS scheduler all depend on it, and the CoS app opens its own connection to it.
- **There is also a third home.** The partnership task service runs in its own container. The portal and the CoS scheduler already call it over HTTP, each with its own seat token, and helper agents call it too. It keeps its records in files through one writer with a journal. MC's working drafts already live there.

| | A1: a data file, as the Build Log | A2: a table in PostgreSQL, as work threads | A3: the partnership task service |
| --- | --- | --- | --- |
| Who can reach it today | The portal only. CoS needs a new mount or a call through the portal | The portal and both CoS containers | The portal, the CoS scheduler and the helpers |
| What must be up | The portal | PostgreSQL, which the portal and CoS already need | The task service's container, plus the caller |
| Belongs to a partner | No | No | No |
| Private actions | Hidden by the tools and pages only | Can be enforced by the database, as it is for threads | Enforced by the service, by seat and scope |
| Any agent as the other party | A name in the file | A name in a row; thread membership is the model | A seat; the model exists |
| Files first | Yes | No. It needs the owner's word as a real need | Yes |
| New work | A store like the Build Log's, and a way in for CoS | A table, its access rules and a migration | A new record type and its commands in an existing service |

None of the three has been built or tried for this list. Which containers have which database rights was read from the compose files, not tested on a host.

## What is not known

1. **Which home path A uses** (A1, A2 or A3 above). Under A1, CoS's tool would reach the file through the portal or through a new mount with the same file lock, and neither has been tried. Under A2, the database role each partner's container uses, and what it may read, has not been checked on a host.
2. **Whether the file lock holds across containers on the production host.** The Build Log's own notes say it holds on Linux and not across the virtual machine on the Mac.
3. **What moving CoS's rows costs.** Her rows carry revisions, receipts and reminders tied to the CoS store. A move must keep the history and the due-date reminders working.
4. **How much "private" should mean.** On this installation the partners are trusted and see the owner's material. A private action would be hidden by the tools and the pages. It would not be locked away from a container that can read the files. Whether that is enough is the owner's call.
5. **Which agents the owner will keep actions with.** Claude Chat's review says the list should take any agent from the start. Whether a helper that takes work from MC, not from the owner, appears on the owner's list is still open.

## Questions for the reviewers

1. Is a shared list of actions platform data, like the Build Log, or does it belong to a domain?
2. Does path A give up anything about domain independence that matters in practice, given that it removes the dependency on a partner's container?
3. Under path B, is there a clean way to have an action seen and worked by two partners, or does that need defeat the path?
4. Is there a fourth path that keeps each domain's list and still gives a truly shared action?
5. Which of the unknowns must be settled before the owner picks, and which can wait for the build?
6. Is "private by filter, not by lock" acceptable for this installation, and does it stay acceptable when a second installation is linked?
7. **For Codex:** of A1, A2 and A3, which home is right? Check the table above against the code, in particular what each partner's container can reach and with what rights, and whether a PostgreSQL table is a real need under the files-first rule.

## The author's view

This is Claude Code's opinion, not a decision.

Path A fits what the owner described: his list, one place, per-action choices of who sees and who works, and room for more partners. It also removes the dependency he objected to. The cost is redoing the storage part of pull request 980 and moving CoS's rows.

Among the homes, A2 looks strongest. It adds no new thing that must be up, both partners' containers already reach it, and the database can enforce who sees a private action, which settles unknown 4. It departs from files first, so it needs the owner's word. A3 is the alternative if he wants to stay with files. A1 is the weakest, because CoS cannot reach the file today.

Path B protects independence best and serves a shared scrum list worst. Path C is the cheapest and meets the fewest of the needs stated since it was built.

## What happens to the work already done

- Pull request 980 stays a draft and is not merged while this question is open.
- If path A is picked, its page, tool wiring, signature check and tests are reused, and the storage is rebuilt.
- If path B is picked, MC's tools and page are reused over a new MC list, and the changes to the CoS store are dropped.
- If path C is picked, it is ready for review as it stands.

## Cross review

Asked for by the owner: Claude Chat and Codex.

| Reviewer | Date | What was reviewed | Verdict | What changed here |
| --- | --- | --- | --- | --- |
| Claude Chat | 25 December 2026 | First a summary only, then this file in full at commit 4e7e56d3d. It read no code and not `guild-actions.md` | Path A in PostgreSQL (A2). It adds nothing new that must be up, makes a private action a real lock, and sits where the record of work already is. Three additions: carry the thread reference; move CoS's rows second; leave the helper question to use | After the first review: need 11, agents named by id, and the section on where the list could sit. After the second: the owner's pick and the three additions recorded above. The review is kept in the planning folder under INIT-2026-0026, handoffs, `REVIEW_CLAUDE_CHAT_ACTION_LOG_OPTIONS_2026-12-25.md` |
| Codex | Not yet | To check: home A2 against the code | | |

Claude Chat also proposed a rule for the owner to accept or change: shared data never lives inside one partner's container. It is recorded here as proposed, not adopted.
