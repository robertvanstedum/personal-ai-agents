# MiniMoi review handoffs · isolated Dev candidate

The [session continuity amendment](SESSION_CONTINUITY.md) governs login, logout and recovery for host revision 2. The native wheel remains 1.1.0rc1.
See [qualification results and reproduction steps](RESULTS.md) for the tested candidate and remaining release gates.
**The first release lets five authenticated participants complete one text review across two existing application surfaces.** The owner authorizes one specific assignment in Confer. CoS owns the outcome. MC chooses a configured reviewer and records the reason. A reviewer and a verifier have separate, limited views. CoS accepts the verified result. A return receipt belongs to the original conversation.

Use the [integration contract](INTEGRATION.md), [Claude Code's original spec review](review/CLAUDE_CODE_SPEC.md) and the disposition below together. This is the first route for a reusable native component. Dapr selection is closed. The underlying v1 pilot and private backups remain unchanged.

## What Claude Code changed

| Finding | Implementation decision | Evidence required |
|---|---|---|
| Check conversation access again on read | Existing ReviewRoute already calls permitted before reading. Added an explicit mid-conversation consent withdrawal. The portal must also check current session, mapping and original conversation independently. | Lost consent immediately hides the case, then deliberate authorization restores access. |
| Revocation should block old lead commands | The earlier replay returned a receipt without repeating work. The new function permits oversight reads and exact stop recovery alone on revoked routes. | Replaying an old request is refused. Replaying an allowed stop returns its prior receipt. |
| Confer entry does not exist | Add routes at the portal and CoS service behind explicit Dev flags. | Browser and HTTP walkthrough plus disabled regression. |
| Keep host authentication outside the engine | The portal authenticates each seat. A separate service adapter exercises MiniMoi Bindings and current conversation policy. Neither dependency is in the wheel. | Isolated install, distinct sessions and denied cross-role actions. |
| Name who actually worked | Display labels map to configured database logins inside the host. A returned result proves performance. Claim alone does not. | Both partners cite the same ordered decision, even after recovery. |

## Walkthrough for Robert

1. In the configured synthetic CoS thread, open a review of the Curator indexing proposal. Ask for a brief assessment of access boundaries. Keep ordinary chat separate from the explicit review control.
2. As MC, take the assignment. Record why the preconfigured deferred reviewer is appropriate. Verify that the owner can see the exact proposed handoff. Try an invalid approval, then confirm the current K code.
3. A separately signed-in reviewer claims and returns a short assessment. An independent verifier checks the exact returned bytes. CoS must review the substance before accepting.
4. Return to the original Confer thread. Look for exactly one accepted answer even when the delivery acknowledgement is lost. Inspect who chose the reviewer, why, who returned the answer, who verified it and who accepted it.
5. Start another case. Stop before pickup to withdraw, then test a separate stop after pickup. The second remains held for investigation. No automated reassignment follows.

These are assisted role exercises. This candidate does not assert that a real cloud agent was available or that a live model judged the answer. The local v1 Review Desk is a separate single-user walkthrough.

## Release and rollback

- Use a clean copy of the pinned application revision for rehearsal. A clean patch check and synthetic tests precede review of the resulting diff. Do not overwrite unfinished worktrees.
- Provision a private UTF-8 PostgreSQL database and separate login roles as described in the [operator guide](../OPERATING_GUIDE.md). The engine installer and application database identities must stay separate. Use new host signing material and private host storage per installation. No sample credential is suitable for a real service.
- To rehearse an upgrade from an unmodified 1.0.0 database, stop admissions and drain active transactions. Save the DB and role catalog. As the migration owner call `native_coordination.upgrade.migrate(dsn, "tests/baseline/1.0.0.sql")`. It checks installed function bodies, takes exclusive locks and replaces the functions in one transaction. A fresh database uses `install` instead. No startup migration.
- To roll back, disable host flags and stop any scheduled worker first. Preserve the database, sessions, decision history, canonical notes and independent returns. Check the disposition of each in-flight item. With no new traffic call the same migration with `rollback=True` and restore the prior wheel. Do not retry external actions or run both versions as writers. If a grant was revoked after a snapshot, keep the restored instance offline until independently reconciled.
- Retain operator records for holds and uncertain deliveries. The invariant is one accepted result in its original authorized thread. A pending return is an investigation task, never permission to start a replacement.
- Require reviewed diffs and Robert's release decision for a shared route, merge or deployment. Longer load qualification, real-account onboarding, host-loss recovery and production permissions remain separate.
