```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md item 7 · PLAN.md v1.0
Purpose:      Restore complete staging chat capture as the number of conversations grows.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.0 · Codex · 30 December 2026
```

# When the staging Vault outgrows its feed

MC and CoS need a current, checked search index before they can rely on yesterday’s conversations. The complete staging export crossed the old 2,000 conversation ceiling. An earlier run also exhausted its time allowance before processing the last conversation. A refused search means the partner cannot verify the answer through this route.

The staging host accepts up to 4,000 named conversation files plus a final matching receipt. The worker checks the same ceiling on the MC manifest and separately on CoS files. Archive size, individual file size, names, hashes, export age, privacy exclusions and citation checks still apply. An oversized archive fails before the worker runs. The operator reports failure to both readers.

The worker checks elapsed time before starting each source file. With the existing local embedder it may start files through 600 seconds. The host still stops that worker at 1,800 seconds. Keyword-only workers retain 240 seconds for admission and 300 seconds overall. The change grants no extra time to the readers. They can refuse requests while a slow cycle finishes.

If the worker hits its file ceiling or runs out of admission time, it stops before building a partial index. It moves each existing published database to a single reserved sibling file per profile, replacing the previous withdrawn copy. This prevents the next run from serving a previously public conversation that has since become private. Source conversations, shelf editions and receipts stay intact. A subsequent complete run must rebuild the active files. Ordinary stale-export and invalid-source handling is unchanged.

Deploy the host and pinned worker together on staging. Check the scheduled run for complete counts, successful citation checks and a successful separate MC index. Verify both authenticated search routes. A green feed alone cannot show whether either partner used a particular lesson. Production and partner permissions are unchanged.
