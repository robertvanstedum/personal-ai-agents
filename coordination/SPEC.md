# Standalone native coordination · 2.1.1

Decision of 14 December 2026. Native PostgreSQL is the implementation. This replaces the proposed Dapr-first sequence in package 43. Preserve the pilot and comparison artifacts through production deployment. Future reuse and retirement remain open. No competing runtime or automatic substitution.

## First complete route

A lead requests a read-only review for a conversation. A coordinator accepts responsibility for arranging it and records a recipient and reason. Only a separate approver may approve that exact offer with its K code. A required recipient cannot be changed. An offer can be replaced before pickup under a new revision and approval. After the due time the approved reviewer claims once and returns text. An independent Python participant verifies the exact returned bytes. The lead accepts the verified result. Both partners can reconstruct what happened. Ordinary conversation uses no command.

Install without application code. PostgreSQL authenticates each principal. A configured route binds one installation, domain, approver, lead, coordinator, reviewer and verifier with an expiry. Work also has its own deadline. Actors have no table privileges. Revoking a route blocks new effects and old retries. Opaque work and command IDs are stable across restart. The work row is the only inbox entry. Store the transition, actor, reason, result digest and replay receipt atomically. Caller retries reuse the command ID and original intent. A stale revision, cross-route read, expired grant or changed packet must fail closed. No external sends, model calls or arbitrary tools are authorized.

The lead can withdraw before pickup. After pickup stop means hold for investigation, never automatic reissue. Late or conflicting results cannot close a hold. An overdue or disabled assignment remains visible to its lead for oversight. The inbox is pulled, with bounded pages and no autonomous retry loop. No external notification guarantee in this slice.

## Acceptance

Use an isolated PostgreSQL installation with distinct login roles, synthetic reviewers and no application imports. Test conflicting claims, wrong approvals, re-routing, revocation, delayed pickup, stale claims, direct access denial, receipt recovery after restart, independent verification and multiple domains. Build a wheel and run tests against its installed contents. Preserve a reproducible receipt. This version is for standalone review and isolated development. Connected MiniMoi authorization, independent external effect reconciliation, production restore and rolling upgrades require separate proof.

## Field visibility and grants

The lead and coordinator share the authorized case history. Only the independent approver sees a pending approval code. A reviewer receives inbox metadata when due and may see the brief only while holding the claim. A verifier sees the submitted text and digest only during verification. A revoked grant removes all operational rights for that route. The original lead retains oversight and the right to stop. Database function privileges apply across all routes assigned to a login, while route checks apply on each call. Deprovision retired login roles separately. Inbox pagination uses stable UUID ordering, without a time-order guarantee.

## 2.0: one piece of work

A piece of work is its first row. It owns the brief, the additions and the one outcome. An assignment is one reviewer's turn: a row with its own recipient, approval, pickup, return and verification. Every rule above applies to each assignment.

- `add` (approver or lead, on the piece): an attributed addition. The brief is never rewritten. It raises the revision of the piece and of each open assignment. A pending code is replaced, and an approval not yet picked up lapses. A claim already made stands, and `seen` records how many additions it was given.
- `request` with `piece` (lead): another assignment. Brief and conversation come from the piece. Same installation, domain, approver, lead, coordinator and verifier. A pinned piece takes none.
- `send_back` (lead, on a verified answer, with a reason): back to `offered` for the same reviewer, who needs a fresh approval. The earlier answer stays in history.
- `accept` sets the outcome once. Assignments not yet picked up are withdrawn.

Readers who may see the brief get it composed: original, then additions in order, then any correction. The reviewer gets only the additions present when it claimed. Limits: 100 additions of 2,000 characters, 32 assignments, 20 corrections of 1,000 characters.

## 2.1: a deadline limits sending, not the record

- A deadline limits `assign`, `offer`, `approve` and `claim`. `return`, `verify`, `accept`, `send_back`, `add` and `stop` are not bound by it. A revoked or expired route still refuses everything but the lead's stop.
- `claim` after the deadline needs `at`, the time the pickup happened, between the window's start and its end. The caller asserts that time; the record trusts it as it trusts the rest of what the reviewer login says. `claim` and `return` store it as `occurred`, beside the recorded time.
- A stated pickup time must also be at or after the round's approval, to the second, and before the deadline to the second, whether or not the deadline has passed (2.1.1).
- `stop` with `picked: yes` holds the row instead of withdrawing it: the delivery shows a pickup the record could not take in (2.1.1). From 2.x, `upgrade.script` gives the psql form of the step.
- A new round (`send_back`) gets a new window of the same length. An `add` reopens a closed window on what still waits for approval.
- `accept` of a later assignment also writes a `decided` event on the first row. A verified answer left over after the outcome is not listed as waiting work.
- `send_back` refuses unless the answer it clears is in history.

Upgrade from 1.0.0, 1.1.0rc1 or 2.0.0 with `upgrade.migrate(dsn, installed_schema_sql)`; from 2.0.0 also as one psql script, `upgrade.script(installed_schema_sql)`. New columns and tables are kept on rollback. Rollback to 1.x refuses once 2.0 data exists; rollback to 2.0.0 stays open.
