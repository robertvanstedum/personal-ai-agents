```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md item 7 · PLAN.md v1.0
Purpose:      Make each staging search receipt prove which version of a conversation was admitted.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.0 · Codex · 30 December 2026
```

# Which version did the partner actually receive?

The staging shelf recognises a conversation it has seen before. When an export changes and then returns to an earlier version, the shelf preserves the later edition. The feed previously paired the earlier export's fingerprint with the later edition and reported success. We reproduced this with the existing MC test export. The completed staging run at 09:29 UTC had no source fingerprint mismatches in its 2,182 receipts.

The feed now checks each admitted conversation before recording its receipt. The catalogue and current record must agree on identity. The source fingerprint, rendered text and edition fingerprint must match what the worker just prepared. The numbered edition file must contain those exact bytes. A missing file, substituted text or earlier source cannot pass. A change in how a parser renders old text may also need investigation.

On a mismatch or failed shelf write the worker reports receipt_mismatch, stops before publication, and withdraws both search indexes using the existing capacity failure procedure. It keeps earlier receipts from this attempt in the failed report. It never selects a historical version for the owner or rewrites earlier editions to settle a conflict. Before a retry rebuilds a dirty catalogue, the worker compares the saved identities to a fresh scan. A lost or changed record ID holds the run before any source can be ingested. The operator should establish which export is authoritative and restore any damaged evidence from a verified copy. A complete successful run can then rebuild both indexes.

Tests use the existing chat fixture, change and revert its export, remove or extend an edition and remove or damage the displayed record. They check repeated refusal, recovery under the original ID and preservation of the two edition files. These checks concern source integrity during capture. A separate runtime trace is needed to show that either partner read or acted on the text.
