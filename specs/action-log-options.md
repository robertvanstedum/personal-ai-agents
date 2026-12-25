```
Initiative:   INIT-2026-0026, MiniMoi 1.3
Serves:       Not named: the author could not read the initiative's design file and version from this checkout. A question for the owner or Master Craftsman.
Purpose:      Set out the ways the owner and his partner agents could keep their shared actions, so Claude Chat and Codex can review them and the owner can pick one before more is built.
Departs:      None. This file decides nothing.
Supersedes:   Nothing. It puts the design in specs/guild-actions.md on hold until a path is picked.
Status:       draft for review; no path picked   Claude Code   25 December 2026
```

# Action Log: which path

This file asks a question. It does not answer it. The owner asked on 25 December 2026 for a spec that Claude Chat and Codex review before a path is picked.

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
- A new partner is a new name in the list of partners. No new list, page or store.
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
| Work from here | Middle. New store and a move of CoS's rows. The page, tool wiring and tests in pull request 980 mostly carry over | Largest. A second store and tool, plus the owner's page over both | None. Built |

## What is not known

1. **How each partner's container reaches a platform data file.** Today only the portal mounts the Guild data folder. Under path A, CoS's tool would reach the Action Log either through the portal or through a new mount with the same file lock. Neither has been tried.
2. **Whether the file lock holds across containers on the production host.** The Build Log's own notes say it holds on Linux and not across the virtual machine on the Mac.
3. **What moving CoS's rows costs.** Her rows carry revisions, receipts and reminders tied to the CoS store. A move must keep the history and the due-date reminders working.
4. **How much "private" should mean.** On this installation the partners are trusted and see the owner's material. A private action would be hidden by the tools and the pages. It would not be locked away from a container that can read the files. Whether that is enough is the owner's call.
5. **Whether later partners are the same kind of thing as CoS and MC.** If a later partner is a helper that takes work from MC rather than a partner the owner works with directly, it may not need a place on this list at all.

## Questions for the reviewers

1. Is a shared list of actions platform data, like the Build Log, or does it belong to a domain?
2. Does path A give up anything about domain independence that matters in practice, given that it removes the dependency on a partner's container?
3. Under path B, is there a clean way to have an action seen and worked by two partners, or does that need defeat the path?
4. Is there a fourth path that keeps each domain's list and still gives a truly shared action?
5. Which of the unknowns must be settled before the owner picks, and which can wait for the build?
6. Is "private by filter, not by lock" acceptable for this installation, and does it stay acceptable when a second installation is linked?

## The author's view

This is Claude Code's opinion, not a decision.

Path A fits what the owner described: his list, one place, per-action choices of who sees and who works, and room for more partners. It also removes the dependency he objected to. The cost is redoing the storage part of pull request 980 and moving CoS's rows.

Path B protects independence best and serves a shared scrum list worst. Path C is the cheapest and meets the fewest of the needs stated since it was built.

## What happens to the work already done

- Pull request 980 stays a draft and is not merged while this question is open.
- If path A is picked, its page, tool wiring, signature check and tests are reused, and the storage is rebuilt.
- If path B is picked, MC's tools and page are reused over a new MC list, and the changes to the CoS store are dropped.
- If path C is picked, it is ready for review as it stands.

## Cross review

None yet. Asked for by the owner: Claude Chat and Codex. Each review is recorded here with the reviewer, the verdict and what changed.
