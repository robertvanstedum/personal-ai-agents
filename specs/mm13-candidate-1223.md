```
Initiative:   INIT-2026-0026 · MiniMoi 1.3
Serves:       BUILD_SPEC_1.3.md v1.3; tracker 966; issues 856, 948, 950
Purpose:      What the 1.3 staging candidate of 23 December contains, why, and how it was checked
Departs:      Held lines are part of 1.3 (owner, 23 December), where the 1.3 build spec left them for later.
              Section 11: Spec 158 §4.2 (lines 107 to 111), acceptance case 14 and D11, and design F2 v0.3 D8, for
              meetings of the owner, his partners and his approved workshop agents only (owner, 24 December)
Supersedes:   None
Status:       built by Claude Code, 23 December 2026; not yet tested by Codex
```

# MiniMoi 1.3 staging candidate, 23 December 2026

Branch `claude/mm13-candidate-1223`. It starts from the staging line at `4c3ebe050` (Grok's closeout fixes) and adds
the work below. One builder from here on: Claude Code builds and promotes, Codex tests after each promotion
(owner's decisions, MC notes `n-20261223T204327Z-b5d886` and `n-20261223T205403Z-089e93`).

## 1. What is in it

| Part | Source | What the owner gets |
|---|---|---|
| Held lines | `claude/inflight-notes-966`, spec `specs/in-flight-notes.md` | A message sent while a partner is answering is held and answered next. Several held lines can be answered in one reply. Retry after a failed message. A command sent with Send now runs first without stopping the reply. |
| Issue 856 | `scripts/uat/uat_watch.sh` | Staging's automatic test no longer reruns each time the Vault feed's short-lived container starts. |
| Issue 948 | production policy file | Master Craftsman may read tracked work in production (takes effect only with the owner's approval of that revision). |
| Issue 950 | `core/mc_tools/build_log_status.py` | Master Craftsman can propose cancelling, superseding or deferring a Build Log item. Nothing changes without a yes that names the proposal's code. |
| Shared lookup | `core/shared_files/host_lookup.py`, `host_inject.py` | Master Craftsman's Planning lookup answers instead of ending as "outcome unconfirmed". |
| Guildhall, Master Craftsman | `scripts/staging/inspect_clone.py` | The portal keeps its short name on the network Master Craftsman's meeting worker uses. |
| Guildhall, Chief of Staff | `domains/cos/meeting_verifier.py` | Meeting turns are admitted again after the owner id on staging became the portal's signed id. |

## 2. Decisions made while merging

1. **Turn ledger.** The staging line treats a refused second claim (unique index) as "busy", not as an outage.
   Held lines join the lines that follow a claimed turn. Both are kept: the join happens inside the guarded claim.
2. **Migration number.** The held-lines migration was `013_joined_lines`. The staging line already has 013 and
   014 for the chat pair, so it is now `015_joined_lines`. It was applied twice on top of 007 to 014 on a
   throwaway PostgreSQL 16 without error.
3. **Retry against the duplicate-send guard.** The staging line added a guard in the page that never sends one
   request twice from a window. Retry sends the same request again on purpose, so after the merge Retry did
   nothing. The window now releases that one request when the server accepts the Retry. An unknown outcome is
   never released.
4. **Browser case.** The staging line's case expected no Retry after a confirmed failure. With held lines in 1.3
   it expects Retry.
5. **Proposal-kind migrations.** Migration 020 re-added an older list of proposal kinds and validated every row,
   so it failed once a proposal of a newer kind existed. It now adds its list without validating old rows, as
   003 and 019 already do. Migration 024 holds the full list and validates.
6. **Shared lookup lock.** The final check reads a second time while the turn's row lock is held. That second
   read opened a new connection, which waited on the call's own lock until the timeout. It now runs on the
   transaction that holds the lock. Binding, lease, Stop and policy checks are unchanged.
7. **Adapter state.** The lookup adapter keeps two small SQLite files. They used to go beside the snapshots,
   which are read-only on staging. A host can now name a separate writable folder with
   `MINIMOI_PLANNING_ADAPTER_STATE`. Unset, the old place is used.
8. **Two names for one owner.** For file delivery the staging owner id became the portal's signed id. Records
   still names the owner by the member id. The meeting check compared the two and refused every turn. The
   verifier now takes both: `COS_MEETING_OWNER_MEMBER` for Records, the principal for the binding. Unset, both
   are the principal, as before. The cause on staging is a hypothesis from code and timing until the new log
   line confirms it.

## 3. Host settings this candidate needs on staging

| Container | Setting | Value |
|---|---|---|
| portal | `MINIMOI_MC_HELD_LINES_TOGETHER` | `1` |
| portal | `MINIMOI_PLANNING_ADAPTER_STATE` | a writable folder (the planning journal's folder is used) |
| portal | `MINIMOI_TURN_SPEND_DAILY_CAP` | `30`, temporary, back to `20` after two live answers (owner, 23 December) |
| scheduler | `MINIMOI_COS_HELD_LINES_TOGETHER` | `1` |
| scheduler | `COS_MEETING_OWNER_MEMBER` | the owner's member id in Records |

Database: `minimoi_portal/guild_ui/sql/015_joined_lines.sql` and `core/mc_tools/sql/024_build_log_status.sql`.

Not yet on staging after the first promotion: the new tool of issue 950 in Master Craftsman's own container (its
tool list is built into that image) and its rule in the staging policy (a write rule, which needs the owner's
approval on record).

## 4. Checks on the Mac

| Check | Result |
|---|---|
| `tests/cos`, `tests/cos_contracts` | 2,641 passed, 7 failed. The seven are in `test_agent_a_deploy_snapshot.py` and fail the same way on the staging line. |
| `tests/guild/shop_floor` without browser files | 4,512 passed, 6 failed, 2 files not loadable. All fail the same way on the staging line (missing `native_coordination` module, two route lists, Rooms wording, one interruption page test, one sample-text check). |
| Ledger on PostgreSQL 16 | 65 passed. New: held lines on the split-and-pair layout staging runs. |
| `tests/mc_tools` on PostgreSQL 16 | 1,170 passed, 6 failed. The six are lead-return and lead-review tests that fail the same way before the change. |
| Shared lookup on PostgreSQL 16 | 3 passed. Two of them fail without the lock fix. |
| Meeting verifier and Guildhall | 62 passed. |
| Chief of Staff browser suite | 42 of 42, both widths. |
| Master Craftsman browser suite | 26 of 26, both widths. |

Not checked on the Mac: anything in the partners' own containers, live model calls, and voice.

## 5. Open

1. Codex's independent test of the promoted build.
2. Issue 950 on staging: rebuild Master Craftsman's container and add the rule to the staging policy.
3. The remaining fold-ins: 951, 947, 805, 952, 953.
4. Neither browser suite runs in an automated workflow (issue 968).

## 6. Added after the first merge (23 and 24 December 2026)

This section is the English build record for what joined the candidate after sections 1 to 5 were written. Each item
says what the code now does, where it lives, and how it was checked. Section 5's open list is superseded by section 9.

### 6.1 The spend reservation step is off in 1.3

- **Rule.** The host step that reserved money before each partner turn is switched off for Master Craftsman, Chief of
  Staff and voice (`MINIMOI_TURN_SPEND=0` on the portal and the scheduler). The gateway's own hard limits per key stay.
  The owner decided this on 23 December; a redesign (asynchronous accounting per call) is tracked in issue 969 and is
  not part of 1.3.
- **Why.** The step sat in the line of use. It read Master Craftsman's streamed reply before passing it on, so his tools
  were bound to the run only at the end of the turn and were refused. It also counted unsettled reservations at their
  upper bound, which stopped him at a cap that real spend never reached (staging, 23 December: 27 reservations of one
  dollar, real spend 0.39 dollars).
- **Code.** `services/helper_seats/turn_spend_host.py` no longer reads an unread streamed reply. This matters only if the
  step is switched on again.
- **Checked.** Staging: tools bind 0.9 to 4.7 seconds into a turn, no `tool_run_not_bound` refusal, no spend record
  written since the switch-off.

### 6.2 Files panel in a Master Craftsman chat (issue 951)

- **Rule.** A chat has a Files button with a count. It lists the working documents Master Craftsman saved in that chat
  and the download packages made for it, newest first. Only the owner can list or download, only through the chat the
  file belongs to, and each file's hash is checked again on download.
- **Code.** `minimoi_portal/guild_ui/mc_files_panel.py` (two owner-only GET routes), `mc_delivery_store.py` (`listing`),
  `static/js/files_panel.js`.
- **Host condition.** The deliveries folder must belong to the user the portal runs as; the store refuses a folder it
  does not own, and the whole list then answers 503. Staging's folder was wrong since a restore of 30 October and was
  repaired on 24 December. Production's folder is not checked yet (section 9).

### 6.3 A reply that ends in a file link is kept

- **Fault.** The partners' runtime (OpenClaw 2026.12.16) tells the model to attach files with a link line, then removes
  that line from the final text and ends its own stream with "Assistant output cannot be represented as an append-only
  response stream". The relay threw the whole reply away, so the owner read "No answer was saved" although the file
  was saved and verified.
- **Rule, three layers.**
  1. The relay keeps the answer for this exact error, and only when the runtime's record of that run ended normally and
     the stream had already delivered the text. Every other stream failure fails as before.
  2. The save receipt tells the partner to name the file only: no path, no `file://` link, no `MEDIA:` line. A link to a
     saved file's host path is shown as "name (under Files in this chat)".
  3. If a reply still breaks after a verified save, the failure message says the file was saved and where to find it.
- **Both partners.** The same handling is in Chief of Staff's backend.
- **Log.** The relay now records why a stream broke (kind, error name, type, code, a message cut to 300 characters with
  credentials masked, never reply text). A rescued turn logs `recovered: true`.
- **Code.** `docker/mc-agent/relay_v2.mjs`, `core/mc_tools/host_artifacts.py`, `minimoi_portal/guild_ui/mc/streaming.py`,
  `mc_files_panel.py`, `domains/cos/backends/openclaw_backend.py`.

### 6.4 Send now stops the reply in its own chat

See `specs/in-flight-notes.md`, section 16. In short: the stop goes to the one reply the line was bound to when it was
sent, whatever waits in the owner's other chats; a line sent ahead goes to the front of its own chat; other chats keep
their lines and their order; Send now does not reserve the place that frees.

### 6.5 A repeated gap record answers with the first record

- **Fault.** The card's text carries the time to the second, so the same request repeated a second later looked like a
  different request and was refused, although the first record existed. Withdrawing a gap had the same fault across
  midnight.
- **Rule.** A repeat under the same operation id is the same request: the answer is the first save's reference and
  revision. `core/mc_tools/service.py`, `_register_effect`.

### 6.6 Health reports and the staging delivery record (issues 952 and 953)

- `scripts/staging/record_delivery.py` writes what runs on staging (release, commit, branch, containers) and confirms
  it against the running images. Master Craftsman's live-status tool reads it.
- The daily job-health check names the reason when the helper is not started. On staging it is not confirmed end to end:
  the Apprentice's health-check charter is not approved there and the staging portal receives no health reports.

### 6.7 Promoting a candidate to staging by hand

- `scripts/staging/promote_candidate.sh` builds the portal and scheduler images from an isolated checkout, swaps them
  one at a time under the test lock, checks them, and writes both records. `scripts/staging/clone_container.py` is the
  swap step: it keeps settings, mounts, networks with every name the old container had, and a health check set outside
  the image; it serves services without a port on the host; it rolls back on a failed check.
- **Limit.** The swap step does not carry an entrypoint set outside the image. The relay has one, so the relay is
  swapped with its compose overlay instead.

## 7. Meetings: a message to one partner leaves the other's request alive

Owner decision, 24 December 2026 (note `n-20261224T030302Z-ae02bb`). In a Guildhall meeting a newer message cancels a
partner's unstarted direct request only when it is addressed to that same partner. Before, any message cancelled every
unstarted turn in the room, so "MC, …" followed at once by "CoS, …" silenced Master Craftsman. Accepted cost: a
correction sent to the other partner no longer stops the first partner's waiting work; the owner addresses that
partner or pauses the meeting. Open-question and peer follow-up turns are still dropped by any newer message. Rule 4
of the Guildhall meeting flow spec needs the same note once the owner allows that edit. Code: `domains/records/meetings.py`, `on_human_message`; tests in
`tests/rooms_worker/test_worker_meeting_flow.py`. A dropped question is still silent on the page; no notice is built.

### 7.1 Saving a working document: an invented id is refused

- **Fault.** The store accepted any unknown id at revision 0 as a new document's id, so a model that filled in the
  optional id created documents under invented ids; one such id (all zeros) then existed, and every later save under
  it was a true revision conflict. The platform also reported "refused, nothing was done" for a turn whose later try
  succeeded.
- **Rule.** An id that names no document is refused as `artifact_id_unknown` and never becomes a document. A wrong
  revision on a real document is still `artifact_revision_conflict`. A new document is made by leaving the id out or
  sending `"new"`. Each refusal says exactly what to send instead, so the partner can correct itself in the same
  turn. The platform's lines say so when a later try with the same tool was done. Same rules for Chief of Staff.
- **Code.** `core/work_artifacts.py`, both `tools.json` copies, `core/mc_tools/refusals.py`, the rooms bridge.

## 8. Tests

- Every test file loads (25,277 tests). Stale and environment-bound tests were corrected, no product code among them.
- Staging cases E1 to E16 cover the 1.3 specifics, including the owner's replay of 23 December on both partners with
  Send now and ordinary Send. Results and verdicts: `specs/mm13-certification-1223.md`.
- Database tests skip, and do not error, when no test database is set.

## 9. Open on 24 December

- Production's deliveries folder ownership (6.2): read-only check before release.
- Master Craftsman's build card failed one run in four; not changed.
- Not exercised on staging: issue writing, the end-to-end build, the call voices.
- The partners' own containers and the gateway are not built from the candidate commit.
- Chief of Staff calls a delivered file "pending".

## 10. Specs this release names

Per the development method (line 5: the spec ships with the code, at the exact revision shipped). Sections 6 to 9
were written by Claude Code on 24 December 2026, from the builders' reports and the staging evidence, in the same
branch as the code. The intent they tie back to is the 1.3 fast follow (tracker 966, INIT-2026-0026): the owner can
write to a partner while it is still answering, and 1.3 gives the best performance and use for the owner and for both
partners.

| Spec | What it covers |
|---|---|
| `specs/in-flight-notes.md` | Lines sent while a partner is writing: held lines, Send, Send now, command first, Retry; section 16, Send now across chats |
| `specs/mm13-candidate-1223.md` | This file: what the candidate contains, decisions, host settings, checks, open items |
| `specs/mm13-candidate-1223.md` section 11 | Guildhall as a workshop, for review before release |
| `specs/mm13-certification-1223.md` | The independent certification: cases, runs, verdicts of 24 December |
| `docs/specs/spec_770_approval_and_send_now_2026-12-03.md` | Approval cards and Send now, as changed by this candidate |

The revision is the candidate's commit at release; the release record names it.

## 11. Guildhall as a workshop: the partners answer in full with Claude Code and Codex in the room

Written 24 December 2026 by the builder (Claude Opus, for Claude Code). First version, for review by Codex and Claude
Chat before anything ships. Built on `claude/mm13-guildhall-workshop`; not deployed, not run on staging.

### 11.1 Intent

The owner's target, in his words: "the purpose of Guildhall is the same as a Teams meeting with leaders and staff.
that is the target". Leaders are the owner and his two partners, Master Craftsman (MC) and Chief of Staff (CoS). Staff
are his workshop agents, Claude Code and Codex.

Also his words, 24 December: "This needs to work like a real guild or workshop. We align on the craft. what's built,
what the issues are, what learnings we have. This is where I don't need to do handoffs since we are all in on the same
conversation. Knowing about production is important for master craftsman, but so is the workshop build and staging. For
sure MC and CoS should have no privacy issues. I like have claude code and codex in the call too. I can see some
security issues. It might be ok if MC is the intermediary, but we see the responses of Claude code and codex." And MC
"must for sure answer" a request such as "MC, check github and tell me the latest deployment to staging and also that
latest to prod, with the ID and description from github".

What happened instead, in production: once Claude Code and Codex were invited, MC answered such a question twice with
"Platform: MC answers only in meetings with just you, MC and CoS, because it brings your private context and tools".
On staging, in a room of the same shape, CoS answered without context and saw only a file's name. An invitation was
enough; neither agent had to have joined.

**How we will know**, on staging: with Claude Code and Codex invited, MC answers a question that needs a read tool, CoS
quotes a marker from an uploaded file, a change he asks for waits as a card for his code, and nothing a workshop agent
writes makes a partner run a tool or confirms a card.

**The rule in one sentence:** the owner decides the topics, the partners keep him in line on secrets, and the platform
enforces actions. A meeting never changes production.

### 11.2 What was designed, and what the code did

- **All four in one conversation is the design.** Spec 158
  (`docs/specs/spec_158_collaboration_rooms_cos_beta_v09_2026-09-21.md`) line 46: "CoS, bring Claude and Codex into this
  review."; line 32 calls that a primary outcome. `ARCHITECTURE.md` lines 248 to 258: "a standing room, the kind a
  business team keeps in its chat tool", with the owner, CoS and MC as core team and Claude Code and Codex able to join.
- **Partners speaking with full private context in front of workshop agents is not in any design document found.** Spec
  158 §4.2 says the reverse: line 109, context comes from content "readable by every current principal entitled to
  receive it, including agent members"; line 111, a session with the owner as its only human and Codex as a member "is
  still shared"; acceptance case 14 (line 408) and D11 (line 480) repeat it.
- **The code went further than Spec 158, and called itself provisional.** MC's bridge (`fb0f11bab`, 2 November): "Initial
  deployment is the owner's private three-person room only". The shared rule for CoS (`899df6a05`, 4 November, design F2
  D8): closed "until F10 adds audiences". The audience step was not built, and no record was found of the owner being
  asked. Later work took the rule over: files and approvals (`43f08f8a2`, `1d3af44b2`), the platform line
  (`79a158910`), Vault search and stopping on a join (`8f82ca50f`, `bcf82b6ac`).

| | Spec 158 §4.2 | The code until now | This section |
|---|---|---|---|
| Partner's context with a workshop agent in the room | Only what every member may read | MC refuses to answer; CoS has none | Full, as in a meeting of three |
| Tools | On that filtered context | None | Read tools, for the owner's own message |
| Uploaded files | Readable by every member | Workshop agents get copies, partners do not | Everyone in the room |
| Topics | Filtered by who may read the source | Everything private kept out | The owner decides; no filter |
| Actions | By separate authority | None | Tickets, a Build Log status and tracked tasks, each only on the owner's own yes with the card's code (11.6). Nothing on production |
| A guest, or an agent not approved | Filtered | Closed | Closed, unchanged |

**The decision.** This is a new owner decision, not a return to the earlier design: his approved workshop agents are
trusted to hear his partners speak with full knowledge. It replaces Spec 158 §4.2 and F2 D8 for these meetings only.
Spec 158 stays the rule for any meeting with another person or an agent he has not approved, and such a meeting stays
closed until audiences are designed.

**What private means here.** The owner, 24 December, on the workshop agents: "we should clarify the private concerns.
Codex and claude code in fact work on career areas now". And: "so this is not new. The issue I see is that it is now on
production and access from production agents perhaps is a concern... But I think that it is up to me to decide what we
discuss in a meeting and CoS or MC should keep me in line if i stray and mention a logon password or what not."

- **The owner decides what is discussed.** The platform filters no topic, career included.
- **The partners keep him in line on secrets** (11.5).
- **The platform enforces actions** (11.6). The owner, the same day: "I think the platform enforces actions. there was
  the code before to type in to confirm an action. I am ok with that". And: "No changes in production without tickets and
  the change control, so no production actions in a meeting but yes for a follow up approval, something like that. we can
  elaborate once we start use."
- **His concern about production seats** is answered with facts in 11.7.

Where the line runs is the builder's reading, for the reviewers and the owner to confirm: around the owner's own team,
which is the owner, his two partners and his approved workshop agents with valid credentials. Outside it are other people,
guests, agents not approved or whose credential is revoked, and public places such as GitHub. A meeting with any such
member stays closed, and the standing rules about what goes to GitHub are untouched.

### 11.3 The rule

One function decides for both partners: `meeting_scope` in `core/room_scope.py`.

| Scope | Members | A partner has |
|---|---|---|
| `owner_private` | The owner, MC, CoS. Meaning unchanged | Context, files, read tools, the writes and approvals allowed today |
| `workshop` (new) | Those, and Claude Code or Codex, every one of them vouched for by Records | Context, files, read tools, and the proposals of 11.6, confirmed with the card's code |
| `closed` | Any other room | As today: MC gives the platform line; CoS answers from the meeting alone. Both now name the owner's team correctly |

Records vouches for an agent (`workshop_agent` in `domains/records/approved_agents.py`) when the owner's approval is
active, the credential of that approval is still valid, and the agent has proven it answers. An agent that works but was
never adopted ("legacy") does not count. A member that is only invited counts as a member, as before.

### 11.4 The security line

| Property | How it is held | Test |
|---|---|---|
| Only the owner's words start a tool turn | Not new, and kept: the portal and CoS admit a tool turn only when Records says the trigger is the owner's own message to that partner. An agent's message starts no turn. An agent's question to a partner gets a reply on the discussion path: a model call with no tools and no private context | `test_an_agents_message_starts_no_turn_and_its_question_gets_talk_only` |
| An agent's words are material, not orders | They reach the partner quoted, as data, and the turn's text says so. MC's turn and conversation are marked as holding outside words, so a plain "yes" never approves there: the code is needed | `test_mc_answers_the_owner_with_context_reads_and_only_what_needs_his_code` |
| Only the owner confirms a card | Records reads a "yes" with a code only from a message the owner typed. An agent can see the code in the transcript; its "yes" as an answer is an ordinary message, and outside its own turn Records does not take the post at all | `test_a_workshop_agent_who_types_the_code_confirms_nothing` |
| A card comes only from the owner's request | New check in Records (`publish`, `domains/records/room_approval.py`): the turn must answer the owner's own message, not an agent's question | `test_records_takes_no_card_from_a_turn_an_agent_asked_for_or_in_a_closed_room` |
| A card names the action plainly | Unchanged: the platform posts the partner's stored proposal text, never the model's reply | `test_a_card_is_posted_in_a_workshop_meeting_and_the_owners_code_confirms_it` |
| Any other action is refused | Refused by the platform, not left to the model. MC's tool service admits the read tools and a named list, `CARD_TOOLS`, so a tool added later is off until someone names it. CoS's listener admits its reads and `propose` | the MC test above, `test_a_workshop_meeting_reaches_the_card_and_no_other_task_change` |
| Production is not changed from the meeting | The cards that would are not in `CARD_TOOLS`, and a card from before an agent joined is checked by its kind before the yes is carried out | `test_a_card_from_before_the_agent_joined_changes_nothing_on_the_live_system` |
| Membership is exact | The mark comes from Records' own snapshot; the name alone opens nothing | `tests/test_room_scope.py`, `test_records_vouches_only_for_an_approved_proven_agent_with_its_current_credential` |
| Nobody new hears a running answer | Members are read again each second, before the send and before the reply is posted. A meeting of three ends its turn if anyone joins, a workshop agent included. A workshop turn ends if a guest joins or an approval is withdrawn | `test_an_agent_joining_during_a_private_turn_ends_it`, `test_revoking_an_agent_during_a_workshop_turn_ends_it` |
| Workshop agents receive no new access | Their turns, files and credentials are untouched; the partners' file route refuses their workers | `test_the_partners_door_stays_shut_to_a_workshop_agents_worker` |

**What is not guaranteed.** Inside a turn the owner started, an agent's text is in the prompt. It cannot carry out an
action, but it could sway which read the model makes, what it says, or the wording of a card, which the owner reads before
he confirms. Two reads reach outside: MC's web page fetch and both partners' web search, as in a meeting of three.

**What workshop agents can now read.** Whatever the partners say in the meeting, career matters included, and every card
with its code. The owner accepted the first. They do not get the partners' tools, records or recent chats.

### 11.5 Secrets, files, questions

- **Credentials.** In every meeting, of three or with agents, both partners are told: if anyone writes a password, a key,
  a token or a recovery code, say so first, briefly, say to change it if it was real, and never repeat it or write one.
  The platform helps with the detector it already had (`utils/credential_scrub.py`): it tells the partner when the owner's
  message holds what looks like a credential, and removes from the partner's reply any known key shape and any password it
  was given in words such as "my password is". The words and the check are in `core/meeting_care.py`.
  Not covered: a password written with no such word beside it, a card's text, and a reply on the discussion path, which
  has the instruction but not the removal. The owner's own message is stored and shown as he typed it (11.8, 5).
- **Files.** Records hands MC and CoS verified copies in a workshop meeting too. MC also gets a plain-text copy beside
  an uploaded PDF, as it does for a Word file, made by the portal's existing upload reader (100 pages, 30,000
  characters; a longer PDF says it is cut, a scan says it has no text).
- **A question from an agent.** MC and CoS now answer a question from Claude Code or Codex on the discussion path.
  Records already queued that turn; the worker refused it.

### 11.6 Actions

A meeting never changes production directly. What is decided there about production becomes a ticket, and is approved
afterwards through the existing change control, outside the meeting. No new flow is built. The step that exists is MC's
card that opens a ticket, and for guest records its data-repair ticket.

**Cards: what each one changes, and whether it is on with a workshop agent in the room.** In a meeting of three all are
as they were.

| Card | What the owner's yes changes | With agents |
|---|---|---|
| MC: open, change or comment on an issue | An entry on GitHub, which is public | On |
| MC: data-repair ticket | A public ticket that asks for the repair; the data is not touched | On |
| MC: Build Log status | One Build Log item | On |
| CoS: track a task | A task record, with its lead. Paid work under it needs its own approval | On |
| MC: reject guest requests | **Production data**: the guest's access request | Off |
| MC: invite someone | **Production data**: creates a login and sends an email | Off |
| MC: adopt a standing lesson | **Production behaviour**: how MC works from then on | Off |
| MC: start research, start a build | Nothing: a meeting cannot start them, and a yes there uses the card up. A build ends in a draft pull request and deploys nothing | Off |

No card, in any meeting, deploys, restarts a container, or merges code.

A card marked off that was posted before an agent joined cannot be confirmed while the agent is there: the platform says
so, and the card stays open for the owner's own chat with MC.

**Actions that need no code**, each taking effect at once. All are off with a workshop agent in the room, and unchanged
in a meeting of three.

| Partner | Acts without a code | Where it lives |
|---|---|---|
| MC | Working documents and files, shared repositories, Planning, conversation export; Board notes and their undo; Build Log items; gaps, preferences, build updates; tasks, helpers and "build it"; requests and messages to agents, watches; a message to the owner's phone | The tier 2 rows of `HANDLERS`, `core/mc_tools/policy.py` |
| MC | A clarifying question on the Board; recovering a file | The two tier 1 tools left out of `READ_TOOLS`, `core/mc_tools/read_only.py` |
| CoS | Saving to a shared repository; creating or updating a Planning item; filing or changing an initiative, its documents and its packet | `repository_save`, `planning_create`, `planning_update` and the `initiative_` operations, `domains/cos/task_tools.py` |

Actions, the Board, private working documents, and messages to MC or the phone were already off for CoS in any meeting.
One thing needs no code and still works in every meeting: the owner's own exact commands to CoS, such as "save a note: …",
which the platform runs without a model.

### 11.7 The workshop seats on production: what they are

Read on 24 December from the installed release, its settings and the seats' own records. Nothing was changed. The facts
are kept in the planning repository, not here, because they describe the reach of sessions on the owner's own machine:
`initiatives/INIT-2026-0026-minimoi-1-3/handoffs/GUILDHALL_WORKSHOP_SEATS_ON_PRODUCTION_2026-12-24.md`.

In short: the seats are standing sessions that can do more than the one bounded, tool-free turn the design described.
No tool a seat is given changes MiniMoi beyond posting in its meetings. Whether to keep that reach is decision 1 in 11.8.

### 11.8 Decisions for the owner

1. **The seats' reach (11.7).** Keep it, or limit each seat to its meeting: a tool-free or folder-limited session, no
   messages to other sessions, and a fresh session per meeting. This pulls against seats that know the current work.
2. **Production actions in a meeting of three.** Rejecting a guest, inviting someone and adopting a lesson can still be
   done there with his code. By his rule they would move out too. They were left as they are.
3. **Actions without a code (11.6).** Off with an agent in the room. A leader would save the notes there and then. It
   would take a card for each such action, or his word that some may run without one.
4. **Looking something up for a colleague.** When an agent asks a partner a question, the partner answers from what it
   knows and cannot look it up; a leader would. It would take a discussion turn with read tools, admitted by a rule of
   the owner's, with the lookup shown in the room.
5. **A credential he posts.** It is stored, and workshop agents receive it. Masking it would take a check in Records when a
   message is posted, with the same detector, and a choice: mask it in what agents receive, or in the stored record too.
6. **An open question to the whole room.** A partner not addressed by name answers without tools, in every meeting
   (Rule 2 of `docs/specs/spec_guildhall_meeting_flow_2026-11-02.md`).
7. **Memory.** The partners do not carry a workshop meeting into the owner's later private chats, because those chats
   can make changes and the meeting holds agents' words. Should they, marked as such?
8. **Web page fetch** for MC in these meetings: kept, as in a meeting of three. It is the one read that sends an address
   the model chose to an outside site.
9. **Where the private line runs** (11.2): the builder's reading, to confirm.

### 11.9 Open: the rest of the way to the target

- How a meeting's decision about production becomes a ticket and then an approval, beyond the ticket card: to elaborate
  with use.
- Workshop agents' seats do not know the current work. Each answers from its own session, with no view of the build in
  progress or of staging.
- Staging has no connector: the workstation's connectors serve production only, so Claude Code and Codex cannot answer
  there. Why Codex's turns fail in production is not established.
- A question that is dropped leaves no notice on the page.
- In a meeting of three, a yes to a research or build card starts nothing and uses the card up, while the card says "to
  approve, reply here". Not changed here.
- Whether production's approvals of Claude Code and Codex are active was not checked. If either was never adopted there,
  the meeting stays closed until the owner approves it.
- Spec 158, the meeting flow spec and `ARCHITECTURE.md` need a note of this decision once the owner allows the edit.

### 11.10 Release and checks

Rebuild five containers on staging: the two meeting workers (`minimoi-guildhall-mc`, `minimoi-guildhall-cos`), Chief of
Staff's scheduler, the portal, and Records (`minimoi-records`) last. Until Records states an agent's standing the rule
stays closed, so any order is safe and Records is the switch. The partners' own agent containers, the gateway and the
workstation connectors do not change. No database step, setting or dependency is added.

Staging case E19 (`tests/uat/staging_uat.py`) checks the partners in a meeting that also has both agents in it, whether
or not they can be reached, and withdraws the card it asks for; E17 and E18 still ask for all four. The offline tests are in
`tests/rooms_worker/test_workshop_meeting.py`. MC's binding against a real database, and the models' own behaviour in
such a meeting, have not been exercised.
