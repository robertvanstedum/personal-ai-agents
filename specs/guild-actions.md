```
Initiative:   INIT-2026-0026, MiniMoi 1.3 (the owner accepted this recommendation on 25 December 2026)
Serves:       Not named: the author could not read the initiative's design file and version from this checkout. A question for the owner or Master Craftsman, not a settled line.
Purpose:      Give the owner and Master Craftsman one shared list of actions, follow-ups and decisions on the Guild side, the twin of Chief of Staff's Actions page, so "save this for later" lands where the owner can see it.
Departs:      Adds one optional field, desk, to the CoS store's in-flight record, which was described as frozen; the owner decided on 25 December 2026 ("Build as recommended").
Supersedes:   The design proposal in this file at commit 4a3f1e215
Status:       not picked. Built, not merged, not deployed. On 25 December 2026 the owner picked one Action Log in PostgreSQL instead; see specs/action-log-options.md   Claude Code   25 December 2026
```

# Guild Actions: a shared action list for the owner and Master Craftsman

**On hold.** After this was built, the owner asked for more than it does: one place to see every action, actions private to one partner or worked by several, no dependence on one partner's container, and room for more partners. The paths are set out in [action-log-options.md](action-log-options.md) for review. This file describes path C there. Nothing in it is merged or deployed.

This is the intent and the build spec in one file. The first part says why and what was decided. The second part says what was built and how. It was written in the same change as the code.

## Why

On 25 December the owner asked Master Craftsman (MC) on production to save a morning work plan. MC kept it as a private working draft, which no page shows. Only on a second request did MC put a reminder on the Board. The owner's words: "we have a section on CoS called Actions and we need the same on Guild/MC. I see Work but that is not the same", and "several work lists and none for me and MC, other than Board".

**Goal:** an Actions page in the Guild where the owner and MC list, filter and update their shared actions, as the owner and Chief of Staff (CoS) do today.

**We will know it worked when** the owner says "save this for later" to MC, and the item is on the Guild Actions page a moment later, where he can change its status, comment on it and complete it.

## What existed before this work

**CoS Actions** (`/app/cos/ui/flight`):

- The rows live in the CoS store, as one file per row (`cos.in_flight`), on the CoS scheduler. One writer saves every change with a receipt and a revision. Nothing is in PostgreSQL.
- A row has a title, a type (action, briefing, follow-up, research, decision, risk), a priority (P1 to P3), a status (open, working, waiting, done), who it is with, an optional due date, a Guildhall mark and a thread of comments. Closing a row marks it done or dropped.
- The owner's clicks go from the browser through the portal to the CoS app. The portal checks that he is the owner and signs each write.
- CoS reads and writes rows with her `cos_actions` tool. Each call is tied to the turn that caused it, and a repeated call never writes twice.
- "Work cards waiting for you" is a separate block. It is read from the portal and shows work MC delegated that waits for the owner's approval.

**The store was written for three partners.** The record contract already accepted `mc` as the one a row is with, as the one who opened or changed it, and as a comment's author. No code used this.

**The Guild side:**

| Place | What it holds | Why it is not an action list |
| --- | --- | --- |
| Work (`/guild-next/guild/threads`) | Threads between the owner and the agents | A thread is a conversation with a builder, not an item with a status and an owner |
| Build Log, Tracked work | Build items and GitHub issues | About what gets built into MiniMoi, not what the two partners owe each other |
| Board | Post-it notes, at most 280 characters, with a label and a done mark | No priority, assignee, status, comments or filters |
| MC's working drafts (`minimoi_work_save`) | Named private documents, up to 6,000 characters | No page shows them. The owner cannot open one |

The production Board on 25 December showed the result: of 13 active notes, five were MC's follow-ups and one was a decision, each cut to a sticky's length and mixed in with the owner's own quick notes. MC was using the Board as an action list because he had nothing else.

## Decisions

The owner accepted all seven recommendations on 25 December 2026.

1. **Initiative:** MiniMoi 1.3 (INIT-2026-0026).
2. **One shared table with a `desk` field,** not a separate MC list.
3. **The tab sits in the main row after Board.**
4. **Each partner reads and comments on every row, and changes or closes only rows on its own desk.** The owner can do everything on both.
5. **A page to open MC's working drafts** is the next piece of work, not part of this one.
6. **MC needs no approval to open an action,** the same as a Board note.
7. **MC's follow-up and decision notes already on the Board** are gone through by MC with the owner once the page is live. No job moves them.

## What was built

### One table, two desks

- A row may carry `desk`: `cos` or `mc`. A row without it is on CoS's desk, so every existing row stays where it is, and CoS's rows are still written without the field.
- The contract change is in `contracts/cos/v1/store-records.schema.json`, with a line in that folder's change log and two fixtures.
- The owner's page routes (`domains/cos/in_flight.py`) accept `desk` when a row is opened or updated, so he can also move a row from one desk to the other. Every row the page reads now says its desk.

### The Guild page

- Address: `/guild-next/guild/actions`. Tab: Craft · Board · **Actions** · Build Log · Guildhall, and a link in the phone menu.
- Off unless the portal has `MINIMOI_GUILD_ACTIONS=1`. Off, the address answers 404 and the tab is not drawn.
- Owner only, by the same guard as every Guild page.
- The page holds no rows and has no routes of its own for them. It loads CoS's own table script from the CoS app and points it at the routes that already existed: the rows at `/app/cos/ui/api/in-flight`, the work cards at `/app/cos/work-cards`. One script serves both pages, so they cannot drift apart.
- It opens on MC's desk and adds new rows there. A Desk filter shows CoS's desk or both.
- Files: `minimoi_portal/guild_ui/actions_page.py`, `templates/guild_floor/actions.html`, `static/css/actions.css`.

### The CoS page (the twin)

- It gains the same Desk filter and opens on CoS's desk, so it looks as it did.
- One fix to the shared styles that shows on both pages: the status and assignee dropdowns in a row's side panel were clipped and showed no words.

### MC's tools

Two tools, not the one the proposal named, because MC's tool policy gives each tool one level of authority and reading is a lower level than writing.

| Tool | Level | What it does |
| --- | --- | --- |
| `minimoi_actions_read` | 1, read only | Lists rows on his desk, CoS's or both; or returns one row with its comments and current revision |
| `minimoi_actions_write` | 2, no approval | Opens a row, updates one, comments on one, or closes one |

- The tools hold no rows and no key to the store. Each call goes from the portal's MC tool service to a new door on the CoS scheduler (`POST /internal/cos/v1/mc-actions`, `domains/cos/mc_actions.py`).
- The portal signs each call as MC with the key it already uses for MC's calls to CoS. No new secret. CoS allows that key to sign as MC for this one new path.
- The door writes every row as MC, on MC's desk, as his draft. The model cannot name another author or desk.
- A write is one recorded effect with a receipt. Its operation id comes from the owner's note and the exact request, so a retry opens no second row.
- MC says "saved" only when the door answered with the row. If the call could not be sent, a write is reported as unknown and a read as unreadable, never as "nothing is open".
- The tool's description tells MC when to use it: "save this for later", "remind me", "follow up on", "we need to decide", a work plan to come back to. The detail (up to 4,000 characters) goes in as the row's first comment. Anything longer is saved as a working draft, with a row that names it.
- The working-draft tool's description now says that no page shows a draft, and points to the actions tool.
- A dated row opened by MC is handed to the same reminder as CoS's dated rows, so it comes back to the owner on its day.
- Files: `core/mc_tools/actions.py`, and the registration of both tools in the catalogue, the plugin's tool list, the handler table and the example policy.

### CoS's tool

- `cos_actions` can now be served for a second actor, which is how MC's door uses it. For CoS nothing changes, except that each listed row says its desk, the list can be filtered by desk, and she is refused when she tries to change or close a row on MC's desk.

## Not done in this change, and why

These three things are needed before MC can use the tools on a live system. None is in this change.

1. **MC's runtime tool list** (`docker/mc-agent-container/openclaw.json`) does not name the two new tools. Another session owns that folder and an open pull request on it. Until the two names are added there, the tools exist on the server and MC's agent is not offered them.
2. **The production policy file** (`services/mc_operations/policy/mc-policy.prod.json`) is unchanged. A new production revision takes effect only with the owner's approval record on the host, and an unapproved revision would refuse every MC tool. The rules are in the example policy and are tested there. This follows how the Telegram tool was added.
3. **The switch** `MINIMOI_GUILD_ACTIONS=1` in the host's `.env`, read by the portal. The page works with the switch alone. The tools also need items 1 and 2.

## How it was checked

- Tests, all passing: the desk field and both actors in the store (`tests/cos/test_mc_actions.py`), the contract fixtures, the Guild page and its tab (`tests/guild/shop_floor/test_guild_actions_page.py`), and MC's tools end to end offline with the real signature, the real door and the real store writer (`tests/mc_tools/test_mc_actions_tools.py`).
- The Guild page was opened in a browser against the real page routes over a throwaway store: rows loaded, a record was added, a row's side panel opened, on a desktop and a phone width.
- Not checked: the page on staging or production, MC calling the tools through his agent, and the tools against PostgreSQL (the receipt store was stubbed in the tests).

## Deliberately left out

- **A page to open MC's working drafts** (decision 5).
- **A job that moves Board notes into Actions** (decision 7).
- **A notice in MC's chat** of open actions at the start of each turn. MC reads the list with his tool when asked.
- **Sub-tasks, attachments, recurring actions, and actions for anyone but the owner, CoS and MC.**
- **The Guildhall mark** from MC's tool. CoS's tool and the owner's page keep it.
- **Voice.** The tools are not wired into the voice routes.

## Cross review

None yet. The owner said to build on 25 December before any Codex review of the design. Whether that stands as his exception to the review rule is his to say. Codex reviews the build against this file before it ships; the owner approves shipping.
