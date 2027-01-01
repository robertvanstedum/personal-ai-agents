```
Initiative:   INIT-2026-0026 · MiniMoi 1.3
Serves:       BUILD_SPEC_1.3.md v1.3; tracker 966; issues 856, 948, 950
Purpose:      What the 1.3 staging candidate of 23 December contains, why, and how it was checked
Departs:      Held lines are part of 1.3 (owner, 23 December), where the 1.3 build spec left them for later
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
     *Changed on 31 December (issue 1066).* The record alone decides: a finished answer on record is kept also when the stream
     showed other words. For Chief of Staff the record is the plugin's report, which ran only where depth proof was on, so
     production had none and lost a reply that day. It now runs on every host. For that, `openclaw.json` lets `cos-bound`, and
     no other plugin, read a run's text. If nothing finished is on record, the owner reads that the answer broke off.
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
| `specs/mm13-certification-1223.md` | The independent certification: cases, runs, verdicts of 24 December |
| `docs/specs/spec_770_approval_and_send_now_2026-12-03.md` | Approval cards and Send now, as changed by this candidate |

The revision is the candidate's commit at release; the release record names it.
