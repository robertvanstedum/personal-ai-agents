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

## Checking an unchanged source without rewriting the catalogue

On the second observed staging cycle only 58 seconds of the running reader allowance remained. Writing the whole catalogue again for each unchanged conversation consumed time without changing the search evidence.

The Dev worker still reads each source, applies the access checks and prepares its edition anew. Under the existing shelf lock it checks disk headroom and a clean catalogue. For a known record with the same source fingerprint and parser version, it compares the current identity, text and numbered edition file with that newly prepared edition. Only an exact match can return unchanged without rewriting the catalogue. It appends the normal Dev ledger row, including counts and coverage. A failed append prevents a success receipt. New sources, changed sources, parser changes and dirty catalogues use the ordinary shelf writer and the same final verification. This optimization is confined to the Dev worker.

The tests compare complete receipts and ledger rows, count catalogue writes and exercise a dirty retry, low space and a failed ledger append. A local timing check padded a disposable catalogue with 2,200 entries and repeatedly admitted one existing test export. Across three groups of twenty, the median group averaged 26.77 milliseconds per admission before the change and 7.89 after. This measures the isolated operation. The scheduled feed also has to export, index and verify current conversations before either partner can use a fresh result.

Before allowing a changed source through the ordinary writer, the worker checks its existing destination, identity and edition directory. The tests redirect one catalogue entry to another conversation and verify that the second record and all its editions remain byte-for-byte intact, both with and without a pending catalogue rebuild.

## Completing the export while partners are working

The staging portal stopped an export at its 110-second alarm during a partner request. Docker recorded exit 142, and no worker started. A later attempt took about 93 seconds to reach the worker. A search refusal during that gap could tell the partners only that retrieval was unavailable.

The Dev operator now allows the portal exporter 180 seconds. Its Docker client has a separate 195-second allowance so the portal can stop first. The host checks the elapsed time both during polling and at completion. A late exit, a nonzero exit or an oversized archive cannot proceed to the worker. The host stops a lingering client and waits up to ten seconds for cleanup. The archive, file count, receipt, worker, freshness and access checks are unchanged. No extra retry is scheduled. A failed run still closes both readers until an eligible refresh.

Tests use a controlled clock and the existing archive fixture. They cover ordinary and slower successes, the remote alarm, a stalled client, a late successful exit and an oversized archive. Only the two on-time successful exports reach the worker and publish its result. The production exporter and scheduler are unchanged.
