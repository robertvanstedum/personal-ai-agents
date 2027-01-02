```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_REAL_TIME_INTELLIGENCE_AND_COORDINATION_v0.2.md v0.2
Purpose:      Reduce work before the first answer while preserving durable delivery and the evidence both partners see.
Departs:      Nothing
Supersedes:   None
Status:       draft · Codex · 1 January 2027
```

# Partner startup

The browser can delay an eligible message while reading the conversation again. Each partner also opens a database connection for each part of its briefing. Remove redundant work on these paths. Verify order, permissions, failure handling and subsequent recovery with real controller tests and independent database transactions. Measure submission through saved reply separately from model time.

## Implementation

The page reads the authoritative ledger after enqueue. When its one eligible head matches this tab's saved note, request, chat and ledger ID, it postpones the additional history read until the pump returns. Pauses, priority work, missed recovery, other conversations and multiple entries retain the normal path. The server still checks permission, order and the atomic claim. An acknowledged stream removes its own pending count from the display only. A second message remains visible.

For MC and CoS the six sequential briefing parts can share one short database connection. Readiness and ingestion remain separate. Each part gets a fresh transaction and all existing restore and visibility checks. An exception discards the connection, never retries the denied read, and leaves the affected part unknown. The connection closes before generation. Later settlement uses the original record. There is no shared answer cache or reader state.

## Verification and rollback

Exercise the actual queue module with mismatched IDs, delayed recovery, pause, a second note and stream acknowledgement. Compare both roles against the original briefing on a disposable database, counting connections, checking transaction-local settings, repeated permission checks and failure recovery. Production controls compare overlapping and separate starts with the same question. These controls do not measure this patch. Revert the change and rebuild the portal and scheduler to roll back. No data migration or model setting changes.
