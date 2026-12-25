# RETURN · B18 / T19 operational report

New directory `/tmp/grok-build-ops-b18-2026-12-21`. Prior packages were not modified. No staging, provider, checkout, or spend write.

## Command

```
cd /tmp/grok-build-ops-b18-2026-12-21
python3 ops_report.py runs/historical.json --out samples/historical
python3 ops_report.py runs/r2.json --out samples/r2
```

Writes `report.html` and `totals.json` in the output directory. Provenance comes from the manifest, not from searching the strings 36 and 34.

## Input hashes

| File | sha256 |
| --- | --- |
| `fixtures/historical/asks.json` | `6e19cda930a2f8ace3e1f4f047273513ffa9c4da5c3d26ccd1af94709df4d0c9` (3363 bytes) |
| `fixtures/historical/STAGING_TIMINGS.csv` | `0c6f7308629b4ab5d7461f35b7db0338263cc558f2545ff7740d5fabb502d415` (2560 bytes) |
| `fixtures/historical/STAGING_HOST.json` | `03d7f81a8e307f4e9e7760ed76084cccc2cbfe7e3fb1a34e8052ada24e44c3a4` |
| `fixtures/r2/source-v1.json` | `7ca18c0d9c713dd45b256999f250b5ea74ad60ba8b4553d2d9708a2b9c8fcb69` |

## Source comparison · historical run

Independent counts from `asks.json` match CHECK_STAGING.md:

| Recipient | All asks | Linked answers | 1 h | 4 h | Chicago today | Overnight | By 06:00 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| claude-code | 10 | 10 | 0 | 0 | 6 | 8 | 8 |
| codex | 20 | 18 | 0 | 0 | 9 | 18 | 16 |
| grok | 6 | 6 | 0 | 0 | 3 | 6 | 6 |
| total | 36 | 34 | 0 | 0 | 18 | 32 | 30 |

Ask 13 remains unanswered on stopped work. Ask 16 remains unanswered with `needs_you` and no result. Grok dispatch is unknown, not zero wait. Ask 7 wait from delivery to dispatch is 52.639 s. Pickup, execution and charges are not inferred from a reply. Host snapshot is stale by 4527.187 s versus capture as_of. Last heartbeat and recovery are unknown. Spending coverage is unknown / unpriced.

## Source comparison · R2 run

2 asks, 11 source rows, 10 unique events, 1842 tokens, 3200 known micros. Retry `t1` stays unknown. Ask `a2` idle-start-over-10s is unknown. HTTP statuses are `[429, "unknown"]`. The G1 false missing-start and invented HTTP 200 are absent. Historical 36/34 is not included.

## Tests

```
python3 -B -m unittest test_ops.py
cd r2 && python3 -B -m unittest test_accounting.py test_alias.py test_restart.py test_safeguards.py
PYTHONPATH=/tmp/grok-build-ops-b18-2026-12-21/r2 python3 -B -m unittest codex/test_codex_return.py
```

Observed: 9 ops tests OK, 14 R2 package tests OK, 4 Codex regressions OK.

Proposed diff: `proposed/b18.diff`. Sample reports: `samples/historical/` and `samples/r2/`.

## Unsupported fields

Visibility, pickup, execution start, live API retries, per-work usage, caps, worker heartbeat, clock skew, recovery gap, plan versus API billing on the historical capture, and continuous monitoring. The GitHub 429 probe stays outside agent totals. These fixtures do not close live checks, set ceilings, or settle unknown turns.
