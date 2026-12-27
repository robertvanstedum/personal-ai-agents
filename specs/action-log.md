```
Initiative:   INIT-2026-0026, MiniMoi 1.3 (a 1.3 follow-on that 1.4 inherits; the owner, 25 December 2026)
Serves:       The handoff from Claude Chat with the owner's decisions, revision 1, 25 December 2026, in the planning folder under INIT-2026-0026, handoffs: HANDOFF_CLAUDE_CHAT_TO_CLAUDE_CODE_AND_CODEX_ACTION_LOG_PATH_2026-12-25.md
Purpose:      One Action Log for the whole installation: the owner's list of actions and notes with any agent, kept by a service that no partner's container owns.
Departs:      None from the handoff. Storage stays files first.
Supersedes:   The pick recorded in specs/action-log-options.md (PostgreSQL), and the desk design of draft pull request 980 (branch claude/guild-actions)
Status:       built, off until switched on, not on production. The whole feature is built and tested offline: the store, both partners' tools, the owner's page on both sides, reminders and the production compose layer. Staging runs an earlier part, without Chief of Staff's tool and page. The parts added on 27 December 2026 are not deployed anywhere and not reviewed. Nothing is moved from the older list   Claude Code   27 December 2026
```

# Action Log

This is the intent and, as each step is built, the build spec. The parts marked **proposed** are Claude Code's design, now built as described, for Codex to check. Everything else is decided.

## Why

The owner found an inconsistency on production on 25 December 2026. Chief of Staff (CoS) has an Actions list. Master Craftsman (MC) has none, so "save this for later" went to a private draft no page shows. The owner had no one place to see everything.

**Goal:** one list of actions and notes between the owner and any agent, which he sees whole, and which works when any one partner is off.

**We will know it worked when:**

1. The owner says "save this for later" to MC or to CoS, is asked nothing, and the item is on his list a moment later.
2. He does the same with the other partner's container stopped, and it still works.
3. An action he keeps with one agent cannot be seen, counted or found by another.

## Decisions

| # | Decision | Whose |
| --- | --- | --- |
| 1 | Actions and notes are a platform feature, not a domain one. The other party can be any agent, named by its id | The owner |
| 2 | One list for the whole installation (path A in `action-log-options.md`) | The owner, after three reviews |
| 3 | It lives in the partnership task service, in files only that service reads | Codex's recommendation, adopted |
| 4 | Files first. The records are shaped so they can be loaded into the database later | The owner's standing principle |
| 5 | "Shared platform capabilities must remain available independently of any individual partner's runtime." | Adopted by the owner, in Codex's wording. It applies to all agents and all future builds |
| 6 | Every thing on the record has one stable id. The platform makes it once. Nobody types it. It is never reused. Things point to each other by id | The owner, revision 1 |
| 7 | Helpers can be a party from the start. In the owner's All view, every helper item shows. In his daily view, only helper items that need him or that he picked | The owner |
| 8 | "Save this for later" stays one sentence. The defaults apply and the owner is asked nothing | The owner |
| 9 | Naming an agent on an action sends no work and changes no other rule. CoS still reaches worker agents through MC | The handoff |
| 10 | CoS's existing rows do not move. Both partners start on an empty Action Log. This replaces the decision of 25 December, that her rows move second | The owner, 27 December 2026 |
| 11 | Pull request 980 stays on hold. The desk design is not merged | The owner |

**When to move the storage to PostgreSQL.** When one of these appears, and it will be said when it does: actions must be queried together with threads, tests and deployments; a second writer is needed; an edit, its receipt and its reminder cannot be kept together reliably in files.

## Step 1: is the service independent? Proved on staging

**It holds at run time.** On the staging host, 25 December 2026, about 10:00 to 10:10 UTC:

| Case | Task service | Signed-in read from the seat still able to call |
| --- | --- | --- |
| Everything up | Healthy | MC's seat and CoS's seat both answered |
| CoS scheduler off | Healthy | MC's seat answered |
| CoS scheduler off, service restarted | Healthy again in about 33 seconds | MC's seat answered |
| MC agent off | Healthy | CoS's seat and MC's seat both answered |
| MC agent off, service restarted | Healthy again in about 33 seconds | Both answered |
| Both off, service restarted | Healthy again in about 33 seconds | MC's seat answered |

MC's seat is held by the portal, not by MC's own container. So MC's seat keeps working with his container off, though MC himself is not answering then.

**Limits of the proof:**

- Reads only. No save was made with a partner off. That is part of Codex's acceptance list below.
- The portal was not restarted. Its compose definition declares a start-up dependency on the CoS scheduler, so a cold start of the portal with the scheduler off is not tested.
- The service was restarted, not created from nothing by compose. Its compose label shows no dependencies.
- Staging only.

**Where its files and secrets sit.** The handoff asked what else shares the service's data folder and its secrets. That was checked on staging and reported to the owner and to Codex. The detail is kept in the private review folder, not in this public file.

**Consequence for the build.** The Action Log gets a storage folder of its own, mounted by the task service and by nothing else, on staging and in the production compose file. Codex checks that as built.

One release fact: the production compose file starts the service from the same image as the CoS scheduler. It runs independently but is released with that image.

The evidence is in the private review folder as `STEP1_INDEPENDENCE_PROOF.md`.

## The four questions on every action

| Question | Field | Default |
| --- | --- | --- |
| Who can see it | `visible_to` | The owner and the agent it was made with |
| Who is accountable | `accountable` | The agent it was made with, or the owner if he took it on himself |
| Who can work on it | `workers` | The same as accountable |
| Who can close it | `closers` | The owner and whoever is accountable |

- Each is a list of agent ids. The owner is `owner`.
- Only the owner changes these lists. That is what "sharing is the owner's" means.
- An agent that is not in `visible_to` gets the same answer as for an action that does not exist. This holds for reading, searching, counting, comments, history, reminders and notifications.
- Adding a new agent to the installation gives it no access to anything already on the list.

## Proposed: the record shape

For Codex to check against the standing principle before any row exists. The shape is written down as a versioned schema in `contracts/action-log/v1/records.schema.json`. A test checks every stored record against it, and another loads the records into relational tables and rebuilds them unchanged.

**Five kinds of record, each with its own id made by the service:**

| Kind | Id | One record is | Points to |
| --- | --- | --- | --- |
| Action or note | `act-` + 32 hex | One file | Its work thread, by the thread reference, when it has one |
| Comment | `cmt-` + 32 hex | One appended line | Its action, by id |
| History entry | `his-` + 32 hex | One appended line | Its action and its receipt, by id |
| Reminder | `rem-` + 32 hex | One file | Its action, by id |
| Receipt | `rcp-` + 32 hex | One appended line | Its action and the operation, by id |

- An id is a type prefix and randomness, made once by the service. It holds nothing of the title, the content or who made it.
- The ids an operation made are saved with that operation in the same journal line. A retry of the operation is answered from that line: the same ids, no duplicate. The same operation sent again with different content is refused and overwrites nothing.
- A retry is answered only if the caller may still see the action.
- A row moved from CoS's list keeps its existing `IF-` id. Nothing that has an id is renumbered.

**An action or note (`schema_version` 1):**

| Field | Form |
| --- | --- |
| `schema_version` | Number |
| `id` | Text, as above |
| `installation` | Text: which installation it belongs to |
| `environment` | Text: `prod`, `staging` or `dev` |
| `type` | `action` or `note` |
| `kind` | `action`, `follow-up`, `decision`, `research`, `briefing` or `risk`; empty for a note |
| `title` | Text, up to 200 characters |
| `status` | `open`, `doing`, `waiting`, `done` or `cancelled` |
| `priority` | 1, 2 or 3 |
| `due` | A calendar day, or empty. It is a day, not an instant |
| `due_timezone` | The timezone whose calendar the day falls in, or empty when there is no day. Set by the service from its setting `PARTNERSHIP_ACTION_LOG_TIMEZONE` |
| `next_move` | One agent id: who has the next move |
| `made_by`, `party` | Agent ids: who opened it, and the agent on the other side from the owner |
| `visible_to`, `accountable`, `workers`, `closers` | Lists of agent ids |
| `owner_picked` | True or false: the owner put it in his daily view |
| `about_id` | For a note: the action it is about, or empty. The caller must be able to see that action. The link gives no access to it |
| `thread_ref` | The work thread's reference, or empty. Set by the platform, never typed |
| `source_ref` | An id for where it came from, such as the conversation turn, or empty |
| `revision` | Number, plus one on every change |
| `created_at`, `updated_at`, `closed_at` | UTC, ISO form |
| `outcome` | `done` or `cancelled`, or empty |
| `moved_from` | Empty, or the name of the old store for a row moved from CoS's list |

**How this meets the standing principle:** one record per action with a stable id; flat named fields; other things referenced by id; the four questions as lists of ids; history, comments and receipts as separate append-only entries; times in UTC ISO form; a version number on the shape. Each kind maps to one table, and each list of ids to one joining table.

**The long text** the owner gives with "save this for later" is the action's first comment, as on CoS's list today.

## Proposed: how it is reached

- One writer inside the task service, with the journal, as the service already does for its other records.
- One way in for everyone: the portal for the owner's pages, each partner's tool, and any agent with a seat. Nothing reads the files except the service.
- Who is calling comes from the caller's seat, never from what the caller sends.
- An owner action carries the portal's signature over that exact request, as other owner actions do.
- If the service cannot be reached, the caller is told the list is unavailable. A save that was not confirmed is never reported as saved.

## Proposed: reminders

Today a due-date reminder copies the action's title into CoS's store. That leaks a private title. It is fixed before any private action exists:

- A reminder is its own record and holds ids and a date only.
- When it is delivered, no title leaves the service. The owner gets a notice that an action is due and reads it on his Actions page. (Changed when delivery was built, below: the deliverer is not a party to any action, so it is given no title to look up.)
- It is cancelled when the action closes.
- A reminder that fails is reported separately from the save that made the action.

## The owner's views

| View | Shows |
| --- | --- |
| All | Everything, helper items included |
| Daily | Items where he has the next move or is accountable, and items he picked. A helper item shows only if it needs him or he picked it |
| By agent | The All view filtered to one agent |

An agent's own view shows only what it may see.

## Ids on today's records

Read from the code on 25 December 2026, not from a host.

| Kind | Own id today | What giving it one would take |
| --- | --- | --- |
| CoS's action rows | Yes, `IF-…`, made by the store | Nothing. Kept when the rows move |
| Comments on an action | No. They sit inside the row with a time, an author and the text | The service makes a random id for each when the rows move, and saves the mapping (the row's id and the comment's place in the row, to the new id) in the journal. A move that is interrupted and run again reads the mapping and makes no second id. Two comments with the same words stay two |
| Reminders | Yes, a random `rem-…` id of 12 characters; the schema accepts it as it is. Separately, the due-date job's retry key holds a short digest of the title's words | The reminder's id is kept when the rows move. The retry key with the digest stays private and is not carried into the new records |
| Receipts on CoS's rows | Yes, a random `rcpt-…` id | Kept when the rows move, on the receipt and on every history entry that points to it. The schema accepts it as it is |
| History entries on CoS's rows | Where an entry has an id, it is kept | Where one has none, the move gives it one through the same saved mapping |
| The agents' note register | Yes, `n-…` | Nothing |
| Board notes | Yes, a number from the database | Nothing |
| MC's working drafts | Yes, `wa-…`, made by the task service | Nothing. Its way of making ids is not copied for new records |

Codex corrected this table on 25 December 2026: the first version said reminders had no id of their own. They do.

## What is built

Everything is off until switched on. Production has none of it on. Staging runs the parts built up to 26 December 2026.

| Piece | Where |
| --- | --- |
| The store: journal, per-record files, ids, the four questions, reminders, views | `services/partnership_tasks/action_log.py` |
| The door: `POST /v1/action-log`, with `operation`, `arguments` and, for a write, `operation_id` | `services/partnership_tasks/http_api.py` |
| The client call | `services/partnership_tasks/client.py`, `TaskClient.action_log` |
| The seat permission `action_log` (`read`, `write`) | `services/partnership_tasks/auth.py`, `contracts/partnership/v1/evidence.schema.json` |
| The versioned shape of the records | `contracts/action-log/v1/records.schema.json` |
| The opt-in production compose layer: the folder for the service alone, and folders of its own for the worker | `docker-compose.action-log.yml` |
| The owner's Actions page and its routes, each call signed for the signed-in owner | `minimoi_portal/guild_ui/action_log_page.py`, `templates/guild_floor/action_log.html`, `static/js/action_log.js`, `static/css/action_log.css` |
| Master Craftsman's two tools, calling the service with his seat | `core/mc_tools/actions.py`, both `tools.json` copies, the example policy |
| Chief of Staff's tool, calling the service with her seat | `domains/cos/action_log_tool.py`, `domains/cos/tool_listener.py` |
| The same page in her Actions tab | `minimoi_portal/guild_ui/cos_actions.py`, `templates/guild_floor/cos_actions.html`, `static/js/cos_actions.js`, `domains/cos/static/cos-action-log.js` |
| The one setting everyone reads | `core/action_log_flag.py` |
| The production step that gives or takes the seats' permission | `scripts/operations/action_log_seats.py` |
| Tests | `tests/partnership/test_action_log.py`, `test_action_log_seats.py`, `tests/cos/test_action_log_tool.py`, `tests/guild/shop_floor/test_action_log_page.py`, `browser_checks_cos_actions.py` |

**Operations.** Reads: `list`, `get`, `reminders_due`. Writes: `open`, `update`, `comment`, `close`, `reopen`, `share`, `pick`. The deliverer alone has `reminders_waiting`, `reminder_sending`, `reminder_sent` and `reminder_cleared`; a party cannot mark a reminder sent.

**How the storage works.**

- The journal is the record. One line is one committed operation. The line holds the operation's receipt, its history entry, and any comment or reminder change, so they are saved together or not at all.
- One file per action and one per reminder are written after the line. If the service stops between the two, the files are rebuilt from the journal the next time it writes.
- A cut-off last line is ignored. A line that cannot be read makes the list unavailable; the service does not guess.

**How it is switched on.** The service answers `action_log_disabled` until two settings are given: the Action Log's folder (`PARTNERSHIP_ACTION_LOG_ROOT`) and a short name for the installation (`PARTNERSHIP_INSTALLATION`). The service refuses to start if the folder is inside or beside its task store. A seat can call only if its binding carries the `action_log` permission; the owner's signed-in session needs none.

**Differences from the proposal above, as built:**

- Times are UTC in the service's own ISO form, ending `+00:00`.
- A note can point to the action it is about (`about_id`).
- There is one reminder per action. A changed date is the same reminder, pending again.
- `reopen` exists and is the owner's only.

**Step 7, the reminder leak.** A new action's reminder holds ids and a date and never passes through CoS's store, so it cannot leak a title. The old reminder that copies a title belongs to CoS's older list. No new one is made while the Action Log is on. Delivery from the new records is built ("Reminder delivery", below) and carries no title.

**Step 8, the move of CoS's rows: retired.** The owner dropped the move on 27 December 2026 ("The move is dropped", below). This describes the tool that was built and rehearsed. Nothing runs it. `services/partnership_tasks/action_log_move.py` reads her list and her reminder file and writes only into the Action Log. It never writes to her store, so her list keeps working, and a rehearsal runs on copies.

The whole run is refused before anything is written when the source is not what a move may read: no row folder, rows with no journal, a reminder folder that is missing, empty of its file or unreadable, or due-date reminders for rows the store does not hold. A reminder file with nothing in it is a valid source. A caller with no reminder source must say so, and that is refused while any open row has a date. Her store keeps no list of the reminders it should have; in its place the report names each open, dated row for whose day the reminder file has no record, and the rehearsal command fails on it. (Added after Codex's review of dc87796f1.)

| Her record | In the Action Log |
| --- | --- |
| The row's id `IF-…` and its revision | Kept as they are. The move itself adds no revision |
| Each committed change in her journal | One history entry and one receipt. The receipt keeps its `rcpt-…` id. Her journal kept no field values, so the entry's list of changes is empty |
| Each comment, and a closing note | A comment with a new random id, made once, in the same journal line as its row. Two comments with the same words stay two |
| Each reminder her due-date job made for the row | A reminder with the same `rem-…` id. Pending stays pending; a failed one becomes pending; delivered becomes sent; withdrawn becomes cancelled; one that may have gone out becomes `uncertain` and is never sent. The reminder for the row's present date is the row's reminder from then on |
| Open, doing, waiting; done; dropped | The same; dropped is called cancelled |
| Who it is with, who opened it | Whose move it is, who made it. The owner and CoS can see it. MC can see it only where the row already names him or is marked for the three together |
| What has no field (the three-together mark, where a title's words came from, a reminder's message id) | The original row, its journal lines and its reminders are kept whole in `moved/cos.in_flight/<id>.json` inside the Action Log's folder. The row's history holds that file's digest |

- Her retry key, which holds a digest of the title's words, and the reminder's sentence are not carried into any new record. They exist only in the kept original, inside the Action Log's folder.
- A reminder the owner asked for in words is not an action. It stays in her store and is counted in the report.
- Running the move again changes nothing. A row already moved is skipped. A row she changed after its move is reported and not overwritten. A reminder caught in the middle of a send holds its row back until it settles.
- A run that stops part way leaves whole rows only, because a row and everything of it is one journal line. The next run moves the rest and makes no second id.
- `compare` checks her list against the Action Log row by row: ids, revisions, titles, dates, closures, comments, receipts, reminders and the count of delivered reminders. The command prints ids and counts, never a title, and refuses production.
- Decided by the owner, 25 December 2026: after the move MC sees a row only where it already names him (it is with him, he opened it or commented on it, or it is marked for the three together). He sees none of her other rows. The owner can change who sees any row afterwards.

**Reminder delivery.** `services/partnership_tasks/action_log_reminders.py`, run by the partnership worker once a minute. The worker is neither partner's container, so a due action comes back to the owner with CoS or MC off.

- The worker's seat gets one permission, `deliver`, which only a platform seat may hold and which goes with no other Action Log permission. With it the seat can ask which reminders are waiting and mark them. It gets ids and dates. It can read no action, no title and no list, and an agent's seat cannot ask what is waiting.
- A reminder waits from 09:00 of its day, in the calendar its date was kept in, while its action is open.
- The notice goes to the portal's existing notice door, the one that already tells the owner something waits on him. It says an action on his list is due on that day and to open Actions. It never carries a title. Decided by the owner, 25 December 2026, after weighing the title against it: the waiting list is shown on MC's side and goes on to Telegram, so a title there would show an action private to the owner and CoS.
- Three steps for each waiting reminder, in this order. First the worker tells the service that a notice is about to go out for that day (`reminder_sending`), and the service writes that day on the reminder (`notice`). Then the notice is raised. Then the worker tells the service it was sent (`reminder_sent`).
- Both marks name the day. Under the store's lock the service checks that this is still the action's reminder, still pending, the action still open, the day still that day and its hour come. Otherwise it answers `reminder_changed` and writes nothing. So a date moved while the notice goes out is never recorded as sent for the new date.
- The record comes before the notice, so no notice is out without a record of its day. Whenever that day no longer holds (the action closed, the date moved), the reminder is on the worker's withdraw list until the notice is withdrawn and the service is told (`reminder_cleared`). This holds across a stopped worker and a restart. A reminder with an old notice still out is not sent for its new day until the old notice is withdrawn.
- Only the deliverer marks. An agent or the owner asking to mark a reminder gets `not_found`.
- Delivery is not an edit: the action's revision does not change, so nobody's next save is refused because a reminder went out.
- No second notice: the door answers the same reminder and day with the notice that is already open, so a pass that stopped part way raises nothing new. One case remains: the owner dismisses the notice between its raising and the mark, and then sees it once more.
- If the door or the service cannot be reached, the reminder stays pending and the next pass tries again. Nothing is reported as sent that was not.
- A notice the door refused after the service recorded its day leaves a record with no notice. Withdrawing a notice that is not there is accepted by the door, so the record clears like any other.
- No action is announced twice. Nothing is moved, so an action is on one list only, and her due-date job works only on the older one.

**Step 5, the thread reference.** An action MC saves in a conversation carries the reference of that conversation's work thread, if it has one.

- The portal looks the thread up from the turn's own conversation. The model cannot send a reference: the tool has no such field.
- The portal signs that exact request as carrying its own conversation context. The task service accepts `thread_ref` only with that signature. Without it the answer is `thread_ref_is_set_by_the_platform`, for an agent's seat and for the owner's page alike, so nobody types one and nobody attaches a thread of their choosing.
- The signature uses the portal's existing key with an audience of its own. An owner signature is not accepted in its place, and it does not make anyone the owner.
- The link grants nothing. It is a reference on the record; reading the thread is decided by the thread store as before.
- If the thread store is away, or the portal has no signing key, the action is saved without the link. A retry made after the conversation got its thread is still the same request and returns the first result.
- An action from the owner's page or from CoS has no conversation thread behind it today, so it has no reference.

**Switching it on on staging.** `scripts/staging/action_log_enable.sh`, by hand, as root on the staging host. The script's header is the runbook.

1. Promote the commit with `promote_candidate.sh`, with `PORTAL_SET` and `SCHEDULER_SET` both `MINIMOI_ACTION_LOG=on`. The scheduler's setting is what gives Chief of Staff the Action Log. That builds the scheduler's image, which is also the task service's and its worker's.
2. From a checkout of the same commit: `AL_COMMIT=<full sha> AL_RELEASE=<name> bash scripts/staging/action_log_enable.sh`.
3. To undo: `AL_RELEASE=<that name> bash scripts/staging/action_log_enable.sh rollback`. It restores the seat records first, because the older service refuses records that name the new permission. The Action Log's folder is kept.

The folder is mounted with `clone_container.py --mount-own`, new with this step. It adds one writable folder for one container and refuses if any other container on the host, running or stopped, mounts that folder, one above it or one inside it. The step ends by saving, reading and closing one made-up action as MC and checking that CoS is refused alike for its id and for a made-up id.

**Chief of Staff's tool, `cos_actions`.** `domains/cos/action_log_tool.py`, served by her tool listener. Built 27 December 2026.

- One setting decides, `MINIMOI_ACTION_LOG`. On: her tool uses the Action Log through the same client as Master Craftsman's, with her own seat. Off: her tool uses her older list, as before.
- Her tool keeps its operations and field names. "Save this for later" is one `open` call and asks the owner nothing. The detail is saved in the same operation, as the first comment.
- The operation id is the call's own reference. A retry returns the first result.
- She sees only actions she is named on. An action kept with Master Craftsman gives her the same answer as one that does not exist. The same holds the other way.
- If the service does not answer a save, she is told it is not confirmed as saved, to say so to the owner, and to list before trying again. If it does not answer a read, she is told the list could not be read. Neither falls back to the older list.
- If the setting is on and her seat is not configured, her tool says it is unavailable. It does not fall back.
- Her daily catch-up reads a background copy of her actions in the Action Log, and names the time of the copy.
- A meeting can read and cannot change anything, as before.
- She saves actions, not notes: her tool has no field for the type. A note comes from the owner's page or from Master Craftsman.
- "The three of us should discuss this" is kept as a line in the detail. The reminder does not repeat it, because a reminder carries no words.

**What happens to her older list while the Action Log is on.** Her store refuses every change to it with `action_log_is_on`: from her tool, from an old open page, from the older internal routes and from jobs. Nothing is deleted. The rows can still be read on disk, and the list works again as it was when the setting is off.

**The owner's page on Chief of Staff's side.** `minimoi_portal/guild_ui/cos_actions.py`, shown inside her Actions tab. Built 27 December 2026.

- It is the Guild page. The list markup (`_action_log_view.html`), the script, the styles and the routes are shared. It has an address of its own (`/guild-next/cos-actions`), as her Board has, because only that page may be framed and only by the portal's own pages.
- It opens on his actions with Chief of Staff. He can choose All agents and see everything.
- The list is read again when the tab opens and when a chat reply lands.
- Work cards waiting for him stay above the list.
- With the setting off, her page is as it was.

**The move is dropped.** The owner decided on 27 December 2026: "existing actions don't need to move. I can close them now and we start fresh on both MC and CoS", and then "all canceled now for CoS so no risk anymore". So both partners start on an empty Action Log. No step on staging or production runs the move tool. The tool and its tests are kept, because the store can still read a moved row. Its description above is the record of what it does, not a step.

**Not built:**

- A thread reference for an action saved by Chief of Staff or from the owner's page.
- Work cards inside the list. They stay where they are.
- A backup job for the Action Log's folder. The backup and restore were proved by hand on staging. Which job takes the folder is still open.
- Any change on the production host.

## Switching it on on production

Only on the owner's word, with a ticket. Every step is by hand on the host, as root. Settings are named here and never printed.

**What must be true first**

1. The production release holds this code and runs with `MINIMOI_ACTION_LOG` unset. Nothing changes for anyone. The service must have the new code first, because older code refuses to start on seat records that name the new permission.
2. Master Craftsman's production policy, `services/mc_operations/policy/mc-policy.prod.json`, holds the two rules `actions_read_v1` and `actions_write_v1`. **It does not hold them today.** They are copied from the example policy in a reviewed change and arrive with his own release. The second rule lets him save without asking each time, so the owner approves that exact policy in his own words: `deploy_mc_container_ec2.sh approve-policy "<the owner's words>"`.
3. The owner knows that the worker stops sharing the service's folders. That is part of step 2 below.

**The steps, in order**

1. Make three folders, all owned by `root:root` with mode 0700. None may sit inside a folder that another container mounts, or contain one. Check with `docker inspect` before going on.

| Folder | Setting that names it | What goes in it |
| --- | --- | --- |
| The Action Log's own | `MINIMOI_ACTION_LOG_STATE` | Nothing. The service fills it |
| The worker's data | `MINIMOI_PARTNERSHIP_WORKER_STATE` | Nothing. The worker keeps its lock there |
| The worker's secrets | `MINIMOI_PARTNERSHIP_WORKER_SECRETS` | Copies of four files from the service's secrets folder, each `root:root` 0600: `drainer.token`, `notices.token`, `runner-seats.json` and `db.url`. Nothing else |

2. Copy `docker-compose.action-log.yml` from the release to `/opt/minimoi/`, mode 0644. From then on every release keeps it (`scripts/deploy.sh` and `scripts/operations/deploy_scoped_release.sh`). A later change to this file is copied by hand.
3. In `/opt/minimoi/.env`, set the three folder settings, `MINIMOI_INSTALLATION` (a short lowercase name for this installation, which is written on every record and is not changed later) and `MINIMOI_ACTION_LOG_TIMEZONE` (the owner's calendar). Leave `MINIMOI_ACTION_LOG` unset.
4. Render the release's compose files together with `config -q`. It must pass before anything restarts.
5. Recreate `partnership-tasks` and `partnership-worker`. Check that the service is healthy and the worker is running, that only the service mounts the Action Log's folder, and that the worker mounts neither the service's data nor its secrets.
6. Give the seats the permission: `python3 -B scripts/operations/action_log_seats.py on --bindings <the service's bindings.json> --environment prod`. Master Craftsman's and Chief of Staff's seats get `read` and `write`. The worker's seat gets `deliver`. Restart `partnership-tasks` and check that it is healthy.
7. Switch on his policy: `docker exec minimoi-portal python3 -m minimoi_portal.guild_ui.mc_tools_wiring activate-policy`.
8. Set `MINIMOI_ACTION_LOG` to `on` in `/opt/minimoi/.env` and recreate `cos-scheduler` and `portal`. This is the moment both partners and both pages change. `cos-agent-a` needs no restart for the setting; its tool text arrives with the release.

**How to check**

- `/guild/actions` opens for the owner and is empty. Chief of Staff's Actions tab shows the same list, open on his actions with her.
- The owner says "save this for later" to each partner once. Both items are on his list. Each partner lists only its own.
- He closes both.
- One action due today brings one notice within two minutes, with no title in it, and closing the action takes the notice back.
- The worker's log shows no line that says action log reminders failed.

**How to go back**

1. Set `MINIMOI_ACTION_LOG` to `off` and recreate `cos-scheduler` and `portal`. Chief of Staff's older list works again at once. This is enough for most problems.
2. To take it out whole, or before going back to older code: run `action_log_seats.py off` with the same arguments and restart `partnership-tasks`. This comes first, because older code refuses records that name the permission.
3. Move `/opt/minimoi/docker-compose.action-log.yml` away and recreate `partnership-tasks` and `partnership-worker`. The worker shares the service's folders again, as it does today.
4. Keep the Action Log's folder. It holds what the owner saved. Actions saved there do not appear on the older list.

**When a secret is replaced.** The worker has copies. A new `drainer.token`, `notices.token`, `runner-seats.json` or `db.url` is written to both folders. The binding script writes only the service's folder.

## The build order

From the handoff. Each step is added to this file when it is built.

1. Prove the service is independent. **Done on staging**, with the limits above.
2. Build the Action Log in the service, in its own folder. **Built. On staging.**
3. The four questions on every action. **Built. On staging.**
4. Any agent as the other party, by id. **Built. On staging.**
5. The thread reference. **Built for an action MC saves in a conversation. Not for CoS or the owner's page.**
6. The record shape, confirmed against the standing principle. **Built. The one defect Codex found in it is fixed.**
7. Fix the reminder leak before any private action exists. **Done for every action in the Action Log.**
8. ~~Prove with new actions for both partners, then move CoS's rows.~~ **The move is dropped by the owner, 27 December 2026.** In its place: CoS's tool and page use the Action Log. **Built, offline. Not deployed.**
9. The production compose layer, with separate folders for the service and its worker. **Built. Not tried on a host.**
10. Switch it on on staging with both partners, then on production on the owner's word. **Not done.**

## Acceptance

Codex's proofs, from its review of 25 December 2026, section "Proof before moving existing actions", are the acceptance for this work. In short:

- A dated action private to the owner and MC is saved with CoS off, retried after a lost answer, and gives one id, one history entry, one pending reminder and a receipt the owner can see. The same in reverse. The owner can read, close and cancel with either partner off.
- A second agent cannot learn a private title through search, totals, a direct id, a link or a notification.
- Read-only access is granted, then permission to work. Two claims race, one party is removed, an old request is retried. There is one current revision, no answer to an agent without access, and no duplicate send. A third agent is exercised.
- A backup of the Action Log's folder is restored.

Added on 27 December 2026, with the owner's words "I want mc to have the same action list of follow up as cos does with me.":

- The owner says "save this for later" to CoS in her chat. It is on his list, on both pages, and MC cannot see it. The same with MC, and CoS cannot see it. Shown offline with the real door and store; not yet with her model on staging.
- While it is on, nothing new reaches CoS's older list. With it off, her tool and page are as before.
- With the service stopped, CoS says the item is not confirmed as saved, and it is on neither list.

No longer part of acceptance: the move of CoS's rows. It was rehearsed twice on staging and is dropped.

## What is reused from pull request 980

The Guild page and its tab, the shared table script, MC's two tools and their registration, the signed call from the portal, and the tests' structure. Dropped: the `desk` field, the changes to the CoS store, and the door on the CoS scheduler.

## Not yet known

1. Whether the production host can give the service a folder that nothing else mounts. Checked on staging only.
2. Whether a helper's seat, as it exists today, can be given action permissions without widening what else it may do.
3. Settled: how the reminder is delivered to the owner. See "Reminder delivery" under "What is built".
4. Whether the service's release should be separated from the CoS scheduler's image.
5. Settled: when CoS's tool starts writing to the Action Log. It starts the moment `MINIMOI_ACTION_LOG` is on for the host, with no move. She never has two lists: while it is on, the older one takes nothing. Codex still checks this.
6. Settled: how the platform sets `thread_ref`. See step 5 under "What is built". Codex's point, that a caller must not be able to name an unrelated thread, is covered by tests at the store, at the door and in MC's tool.

## Cross review

| Reviewer | Date | What was reviewed | Verdict | What changed here |
| --- | --- | --- | --- | --- |
| Claude Chat | 25 December 2026 | The options spec, in full | Path A | The handoff this file serves |
| Codex | 25 December 2026 | The options spec and the desk design, against the code. No host | Path A, in the task service first, with one writer on a service-only path | The home, the independence test, the four questions, the reminder fix and the acceptance list |
| Codex | 25 December 2026 | The step 1 evidence, checked by Codex itself on staging during the run, and the id inventory | Pass for the service being available and answering signed-in reads with each partner off and both off, cold starts included. Not a verdict on writes, isolation, the record shape or the move | Ids are random and saved with their operation, not derived. The inventory is corrected: reminders have ids, history entries are listed. A due date names its calendar. A note can point to its action. The shape is a versioned schema with a load-into-tables test. The helper views have their own test |
| Codex | 25 December 2026 | The versioned schema and the mount plan, before any action is saved on a host. The store and page tests, run by Codex | Read independence accepted. The mount design accepted for a proof with a made-up marker, after the real mounts are inspected. One defect: the schema refused the ids that CoS's reminders and receipts have today. No approval of the pull request, live data or production | The schema takes the existing reminder and receipt ids unchanged, with a test; new ids are made as before. The table round trip now covers receipts, reminders and the complete history. The proof expects 403 for a seat with no permission and 404 for a permitted seat that is not on the action, each the same for a real and a made-up id, and checks logs and notifications for the title |
| Claude Code (own check, for Codex to verify) | 25 December 2026 | A made-up marker action on staging, on a side copy of the service at commit `0fc069861`, under the test lock | Passed. Save, retry and conflicting retry; 404 for a permitted seat not on the action and 403 for a seat without the permission, each identical for a real and a made-up id; sharing with a helper and taking it off; no copy of the marker outside the Action Log's folder or in any log; the record back after a restart. Everything was removed afterwards | Not proved: the live service itself, a save with a partner off, backup and restore, reminder delivery. The detail is in the private review folder |
| Claude Code (own check, for Codex to verify) | 25 December 2026 | The move rehearsed on the Mac with made-up rows built by CoS's own store, tool, due-date job and reminder file | Passed: 7 tests. Ids, revisions, receipts and reminders are kept on every relation; a run stopped twice ends the same with no second id; two identical comments stay two; a moved reminder and a delivered one keep their ids and are not sent again; her store is byte-for-byte unchanged | The schema gains the history operation `move` and the reminder state `uncertain`. No real row has been moved |
| Claude Code (own check, for Codex to verify) | 25 December 2026 | Reminder delivery, offline: the store's three delivery operations, the seat rule and the worker's pass | Passed: 6 tests. One notice at the hour, no title, no partner involved; nothing twice after a stopped pass; a closed or moved action takes its notice back; the deliverer's seat can read nothing but ids and dates | The reminder record gains `notice`; history gains `reminder_cleared`; marking a reminder sent no longer adds a revision. Not run on a host |
| Claude Code (own check, for Codex to verify) | 25 December 2026 | The thread reference, offline | Passed: 3 tests. No seat and no page can attach a thread without the portal's signature over that exact request; a signature for another thread, another key or the owner's audience is refused; MC's tool takes the thread from the turn's conversation and has no field for the model to name one | `thread_ref` is left out of the retry comparison, so a retry after the thread appears is the same request |
| Codex | 25 December 2026 | Pull request 984 at dc87796f1: five checks, offline, with two experiments of its own (`REVIEW_CODEX_PR_984_ACTION_LOG_dc87796f1_2026-12-25.md`, kept privately) | Passed: the legacy ids, the staging marker proof (limited to the side copy), the thread reference. Changes required: the move accepted a missing reminder folder and reported no difference; a date moved while a notice went out was marked sent for the new date; a notice stayed open when the worker stopped and the action then closed; an agent's seat could mark a reminder sent | The move refuses a missing, unreadable or foreign source before writing, and names open dated rows with no reminder. Delivery marks name the day and are checked under the lock; the day is recorded before the notice; only the deliverer marks. Four tests added from its reproductions. Steps 5 and 7 and question 6 reworded |
| Claude Code (own check, for Codex to verify) | 25 December 2026 (26 December UTC) | Staging, with the task service, worker, portal and scheduler at `6afc3821d` and Master Craftsman's container at `29fc19643`. Case L1 of the staging tests, and one made-up action due the same day | Passed. L1 (run `20261226T003009Z-l1`): Master Craftsman saved an action in one message and named its id, the owner's list held exactly one row made by him and visible to the owner and him, he read it back in a second conversation, and the owner's page closed it. Reminder: the worker raised one notice within 30 seconds, raised none on the next pass, and withdrew it within 60 seconds of the action closing. Not shown: a work thread on a saved action (the test conversation had none), his older conversations, a save with a partner off, a restore | Two things were missing on the first two runs and are now part of switching it on: his container's allow-list names both tools (`docker/mc-agent-container/openclaw.json`), and the installed policy holds `actions_read_v1` and `actions_write_v1`, added with `scripts/staging/mc_policy_add.py` on the owner's word (the write is a standing rule) |
| Codex | 25 December 2026 | Pull request 984 at `5a29066e7`, offline | Fixes confirmed locally: 72 tests passed. No merge or production approval. Before a live move it asks for proof on the intended folder: each partner offline in turn, save and read back, reminders without duplicates, a backup restore, and reconciliation of moved records | The proofs in the next row |
| Claude Code (own check, for Codex to verify) | 26 December 2026 | The proofs Codex asked for, on staging, on the Action Log's own folder | Passed. Backup and restore: a backup taken under the store's lock restored with the same file hashes; the store started on the restored copy, and on a copy with every record file deleted, with the same counts and the same record files. Move rehearsal on copies of Chief of Staff's staging rows (9 rows, 1 reminder), twice, once stopped after 2 rows: the next run moved the other 7, a further run moved none, 0 differences, the same 9 ids and revisions, source copy and live folder unchanged. Each partner's agent container stopped in turn: an action was saved with each partner's seat while it was off, and read back and closed afterwards. Limits: the off window was a few seconds each; both off at once was not run for a save; staging's rows are few and all settled; no restored folder was swapped into the running service | Nothing in the code |
| Claude Code (own check, for Codex to verify) | 27 December 2026 | CoS's tool and page, the production compose layer and the seat step, offline, with the real door, store and listener, and the page in a real browser | Passed offline. Not shown: any of it on a host, her model using the tool, the compose files rendered by Docker | The move is dropped on the owner's word. The production steps are written |
| Codex | Not yet | The built feature on staging against its acceptance cases, CoS's tool and page included. The production layer and steps, before they are used. The move is no longer part of this | | |
