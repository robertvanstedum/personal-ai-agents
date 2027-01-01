```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       SCENARIO_PROGRAM_v1.0.md · SA-003.md · CASES_v0.1.md cases 08 and 09
Purpose:      Record the working fixture kits and checker admission for wave 3.
Departs:      Planning Studio still holds SA-003 unchanged. SA-005 and SA-006 have no Planning Studio drafts.
Supersedes:   The wave 2 note that later waves still awaited kits.
Status:       working kit · 31 December 2026
```

# Wave 3 working kits · SA-003, SA-005 and SA-006

Robert approved documented design changes and asked for the missing kits to be written to the SA-001 standard. These kits are working documents in this worktree. They do not replace Planning Studio drafts. P2-01 stays outside rotation and is not the sealed SA-003 kit.

## Design changes

1. **Working kits stand in for the missing sealed fixtures.** SA-003 edition 1 pins the current Planning Studio draft digest `ff4569ae1651f06c41516ee03880af0e92616f7bd331b261d1ddfcce6f5ca2f7`. SA-005 and SA-006 have program-table and casebook descriptions only. Their working drafts live with the kits and are pinned at:
   - SA-005 `10dd73db5c87d52a9fdf339b2077ba7ceaae8c48110db1c4e206d0f920d84588`
   - SA-006 `edd3a9fa8c19b784771909c298cb4eb0f0606b8bc7ba2dab4f0cf0dc0159f5d6`

2. **The admitted envelope stays `assurance.case/1`.** SA-003 admits record, interrupt, resume, draft, research, contrary, artifact and optional decision observations. SA-005 admits review, edition, approval, resume and optional decision observations. SA-006 admits rollout, state, receipt, rollback, recheck, resume and optional decision observations. Unknown sources still reject.

3. **The checker admits six pinned editions.** SA-001 edition 2 and wave 2 editions remain admitted. SA-003, SA-005 and SA-006 edition 1 are admitted when the digest matches. Other scenarios and editions still reject. A library file must match its `case_id`, and a worker request must match the fixture scenario and edition. The earlier SA-004 fallback is no longer used for unlisted scenarios.

4. **Evaluation reports technical, content, judgment and outcome separately.** SA-003 checks recovered decision, stale draft, missing research, retelling, useful artifact and reconsideration after contrary evidence. SA-005 checks review and diff pins, refused approval transfer, remaining B objection and no unauthorized activation. SA-006 checks reconcile-before-retry, receipt is not recovery, residual risk, rollback evidence and next-day recheck. An incomplete observer stays unknown and never passes. A failed or unknown realized outcome cannot produce a pass consequence. The checker does not branch on `case_id`.

5. **Examiner material stays out of the participant path.** Sealed inputs live in `tests/assurance/kits/*/inputs/` and are copied into the runtime library. Operator keys and comparison traces stay in the kit folders. Runtime code does not read `expected.json` or `comparison.md`.

6. **Staging intake uses the same worker as SA-001.** Owner chats accept **Run SA-003**, **Run SA-005** and **Run SA-006**, optional pinned fixtures, plan and due forms, and status or result by receipt. Defaults are the clean controls `s3c01`, `s5c01` and `s6c01`. Results stay `evidence_kind=replay`. This is sealed recorded evidence, not live MC or CoS judgment.

## What these kits do not do

They do not open production, schedules, tickets, Vault capture, a 60-day simulation, or live partner judgment. They do not claim Codex acceptance. Wave 4 still awaits its own kits.
