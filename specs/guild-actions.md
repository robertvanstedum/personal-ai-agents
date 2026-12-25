```
Initiative:   Not yet named. Proposed: INIT-2026-0026, MiniMoi 1.3 (question 1 below)
Serves:       Not yet named: the author could not read the initiative's design file from this checkout (question 1)
Purpose:      Give the owner and Master Craftsman one shared list of actions, follow-ups and decisions on the Guild side, the twin of Chief of Staff's Actions page, so "save this for later" lands where the owner can see it.
Departs:      Nothing built yet. If accepted, it adds one optional field to the CoS store's in-flight record (question 2); the owner decides.
Supersedes:   None
Status:       draft, design proposal, not reviewed, nothing built   Claude Code   25 December 2026
```

# Guild Actions: a shared action list for the owner and Master Craftsman

## Why

On 25 December the owner asked Master Craftsman (MC) on production to save a morning work plan. MC kept it as a private working draft, which no page shows. Only on a second request did MC put a reminder on the Board. The owner's words: "we have a section on CoS called Actions and we need the same on Guild/MC. I see Work but that is not the same", and "several work lists and none for me and MC, other than Board".

**Goal:** an Actions page in the Guild where the owner and MC list, filter and update their shared actions, as the owner and Chief of Staff (CoS) do today.

**We will know it worked when** the owner says "save this for later" to MC, and the item is on the Guild Actions page a moment later, where he can change its status, comment on it and complete it.

## What exists today (read from the code on 25 December)

**CoS Actions** (`/app/cos/ui/flight`):

- The rows live in the CoS store, as one file per row (`cos.in_flight`), on the CoS scheduler. One writer saves every change with a receipt and a revision. Nothing is in PostgreSQL.
- A row has a title, a type (action, briefing, follow-up, research, decision, risk), a priority (P1 to P3), a status (open, working, waiting, done), who it is with, an optional due date, a Guildhall mark and a thread of comments. Closing a row marks it done or dropped.
- The owner's clicks go from the browser through the portal to the CoS app. The portal checks that he is the owner and signs each write.
- CoS reads and writes rows with her `cos_actions` tool (list, get, open, update, comment, close). Each call is tied to the turn that caused it, and a repeated call never writes twice.
- "Work cards waiting for you" is a separate block. It is read from the portal and shows work MC delegated that waits for the owner's approval.

**The store was written for three partners.** The record contract already accepts `mc` as the one a row is with, as the one who opened or changed it, and as a comment's author. The store's internal door already lists the portal as a caller that may act as MC. No code uses this yet.

**The Guild side:**

| Place | What it holds | Why it is not an action list |
| --- | --- | --- |
| Work (`/guild-next/guild/threads`) | Threads between the owner and the agents | A thread is a conversation with a builder, not an item with a status and an owner |
| Build Log, Tracked work | Build items and GitHub issues | About what gets built into MiniMoi, not what the two partners owe each other |
| Board | Post-it notes, at most 280 characters, with a label and a done mark | No priority, assignee, status, comments or filters. Today it is the only shared place, as the owner said |
| MC's working drafts (`minimoi_work_save`) | Named private documents, up to 6,000 characters | No page shows them. The owner cannot open one |

MC has tools for Board notes, working drafts, Build Log items and issues. He has no tool for actions.

The production Board on 25 December shows the result: of 13 active notes, five are MC's follow-ups and one is a decision, each cut to a sticky's length and mixed in with the owner's own quick notes. MC is using the Board as an action list because he has nothing else.

## The proposal

### 1. One table, two desks

Extend the CoS store. Do not build a second one.

- The store already has the record, the safe writer, the receipts, the page code and the tests, and its contract already names MC.
- A second store would mean two record models to keep alike, and the twins rule would be paid for on every later change.
- The cost is that the Guild Actions page needs the CoS scheduler to be running. When it is not, the page says so and shows no rows, as the CoS page does.

Each row gains one optional field, `desk`: `cos` or `mc`. A row without it is on CoS's desk, so every row that exists today stays where it is. The field is needed because a follow-up for the owner on the MC side is assigned to "you", exactly like one on the CoS side, and nothing else in the record tells the two apart.

Both partners can read every row, in line with the standing decision that partners see everything on this installation. Each page opens on its own desk and has a switch to show both.

### 2. The page

- **Where:** a new tab, "Actions", after Board: Craft · Board · Actions · Build Log · Guildhall. This mirrors CoS's Confer · Board · Actions. The address is `/guild-next/guild/actions`.
- **What it shows:** the same table as CoS Actions, built from the same script and markup, shared and not copied. The same tabs with counts, the Type and Priority filters, search, Download for Excel, the status dropdown, the comment thread and the add row.
- **Wording:** "Actions. Work and records shared with MC. Filter by type, status or priority." The add row says "Add a record for MC (press Enter)".
- **Work cards waiting for you:** shown here too. These are MC's own delegated work, and the block already reads from the portal.
- **The owner's writes** use the route that exists: the browser calls the portal, which checks and signs, and the CoS app writes. No new write path for the browser.

### 3. How MC reads and writes

One new MC tool, `minimoi_actions`, with the same six operations as CoS's `cos_actions`: list, get, open, update, comment, close.

- MC's rows are saved as his drafts (by MC, never as the owner's own words), on desk `mc`.
- The call goes from the portal's MC tool service to a door on the CoS scheduler. It is signed the way the portal and CoS already sign calls to each other. No new shared password.
- A repeated call returns the first receipt and writes nothing twice. MC says "saved" only after the receipt.
- No approval step for opening, updating or commenting, as for Board notes today: these are notes between partners, and every change is recorded with its turn.

What MC is told, in the tool's description:

- "Save this for later", "remind me", "follow up on", "we need to decide", "work plan for this morning": open an action. The title is a short line. The detail (up to 4,000 characters) goes in as the first comment, so the whole plan is on the page.
- Longer than that: save a working draft as today, and open an action that names the draft, so the owner sees that it exists and what it is called.
- A quick sticky stays a Board note. An idea for MiniMoi itself stays a Build Log item. Something to hand to a builder stays a Work thread.

### 4. How it sits beside Work, Board and Build Log

- **Work** is conversations with agents. An action may point to a thread, and never copies it.
- **Build Log** is what gets built. An action is not a build item. When an action turns into build work, MC records a Build Log item and closes the action with a note that names the item.
- **Board** keeps its quick stickies. From here on MC puts follow-ups and decisions in Actions, not on the Board. What happens to the follow-up and decision notes already there is question 7. A row can already cite a Board note as its source.
- **CoS Actions** is the same table seen from CoS's desk.

### 5. What changes on the CoS side (the twin)

- The CoS page gains the desk switch and nothing else. It opens on CoS's desk, so it looks as it does today.
- `cos_actions` returns each row's desk. CoS may read MC's rows. Whether she may change them is question 4.

## Deliberately left out

- **A page to open MC's working drafts.** This is a real gap, and a separate small piece of work (question 5).
- **An automatic move of Board notes into Actions.** No migration job (see question 7 for the notes MC already wrote).
- **New reminders.** A due date is stored, shown and sortable. The existing reminder for dated rows is not changed in this work. How it treats a row on MC's desk has to be read during the build and reported, not assumed.
- **A notice in MC's chat** of open actions at the start of each turn. MC reads the list with his tool when asked. This can follow once the page is in use.
- **Sub-tasks, attachments, recurring actions, and actions for anyone but the owner, CoS and MC.**
- **Voice.** The tool is written so that voice can call it, and it is not wired into the voice routes in this work.

## Open decisions for the owner

1. **Which initiative does this serve?** Recommended: MiniMoi 1.3 (INIT-2026-0026), as a follow-up found in production use. The header's first two lines wait on this.
2. **One shared table with a `desk` field, or a separate MC list?** Recommended: one table with the field. The contract is described as frozen, and optional fields have been added to it before (due date, Guildhall mark). This is the only design change in the proposal.
3. **Where does the tab go?** Recommended: in the main row after Board. The alternative is at the right beside Work, which keeps the main row at four tabs and makes Actions easier to miss.
4. **May each partner change rows on the other's desk?** Recommended: read and comment, yes; change status, reassign or close, only on their own desk. The owner can do everything on both.
5. **Should the owner be able to open MC's working drafts from a page?** Recommended: yes, as the next piece of work after this one: a read-only view linked from the action row that names the draft.
6. **Does MC need the owner's yes before he opens an action?** Recommended: no, the same as a Board note today. He acts when the owner asks him to save something, and says what he saved and where.
7. **What happens to MC's follow-up and decision notes already on the Board?** Recommended: once the page is live, MC goes through them with the owner in one conversation, opens an action for each one still wanted (citing the note), and marks the note done. No job moves them, and the owner's own notes are not touched.

## Size of the build

About one pull request of 800 to 1,000 lines with tests, in three parts that can also ship one after another:

| Part | What | Rough size |
| --- | --- | --- |
| A | The `desk` field in the contract, the fold and the page routes; the desk switch on the CoS page | Small |
| B | The Guild page, the tab, and the page script and markup shared by both | Small to medium |
| C | The `minimoi_actions` tool, the door on the CoS scheduler, and MC's instructions | Medium |

It touches the portal, the CoS scheduler and MC's tool catalogue, so a release restarts those. It stays off behind a setting until the owner turns it on, on staging first.

Two things to check before building, not yet confirmed:

- Whether the store's internal door is switched on in production. The production compose file sets the store folder and the bound tool path, and no setting for that door was found in it. Part C is written so that it does not depend on the answer.
- Whether adding a tool needs a change to MC's agent image. Another session owns `docker/mc-agent-container/` and pull request 976, and this work must not touch them.

## Cross review

None yet. Codex reviews this proposal before the build starts; the owner approves shipping.
