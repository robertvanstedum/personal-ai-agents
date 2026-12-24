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

## 6. Meeting rule: asking both partners in quick succession (24 December 2026)

**Rule, decided by the owner on 24 December 2026.** In a Guildhall meeting, a request the owner makes to one partner,
by name or by selecting him, is superseded only by a newer message to that same partner. A message to the other
partner leaves it waiting, and he answers it. The rule is the same for Master Craftsman and Chief of Staff. Unstarted
open-question turns and automatic follow-ups between partners are still dropped by any newer owner message.

**Reason.** Before this, any newer owner message superseded every unstarted turn in the room. When the owner asked
Master Craftsman and then at once Chief of Staff, the first question was cancelled within about 0.1 seconds, before it
could be picked up, and was never answered (staging case E16, three of three runs).

**Accepted cost.** A correction stops a partner's unstarted request only when it is addressed to him. "MC, open an
issue", followed by "CoS, actually only discuss it", no longer stops Master Craftsman. The owner tells the partner who
has the request, or pauses the meeting.

**Where.** `on_human_message` and `queue_turn` in `domains/records/meetings.py`; tests at the end of
`tests/rooms_worker/test_worker_meeting_flow.py`. Only the Records container changes.

**Still to do.** Rule 4 of `docs/specs/spec_guildhall_meeting_flow_2026-11-02.md` says a newer correction supersedes
unstarted work and does not name the partner. It needs the same note once the owner allows that edit.
