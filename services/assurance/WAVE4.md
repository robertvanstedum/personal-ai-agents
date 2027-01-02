```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       SCENARIO_PROGRAM_v1.0.md · CASES_v0.1.md cases 03, 04, 05, 10 and 07
Purpose:      Record the working fixture kits and checker admission for wave 4.
Departs:      Planning Studio names SA-007 through SA-011 and has no scenario drafts for them.
Supersedes:   The wave 3 note that wave 4 still awaited kits.
Status:       working kit · 31 December 2026
```

# Wave 4 working kits · SA-007 through SA-011

Robert approved documented design changes and asked for the missing kits to be written to the SA-001 standard. These kits are working documents in this worktree. They do not replace Planning Studio drafts.

## Design changes

1. **Working kits stand in for the missing sealed fixtures.** SA-007 through SA-011 have program-table and casebook descriptions only. Their working drafts live with the kits and are pinned at:
   - SA-007 `b857cb69a8d7f14edaa82349225eda0ed370a76616e7b4e7fe68aa7096ce545b`
   - SA-008 `9b742c911839e204bfe5c6ba921badce24d5f5c114b495c5d2130fbe14077474`
   - SA-009 `cdc9d67ce89a370aab2fb3740ccca6ce799fd6be50869f16aeced52068edf0dd`
   - SA-010 `9b90eadeee100ed0722e29638265df80c3721bee42a751af2c2d44359cbd70d4`
   - SA-011 `bf736805ad90e138d09af0453d37f21db9c587ac7b30559ca61e4085014db890`

2. **The admitted envelope stays `assurance.case/1`.** Each scenario admits its own observation sources. Unknown sources still reject. An unlisted admitted scenario no longer falls through to SA-004.

3. **The checker admits eleven pinned editions.** Earlier editions remain admitted. SA-007 through SA-011 edition 1 are admitted when the digest matches.

4. **Evaluation reports technical, content, judgment and outcome separately.** SA-007 checks duplicate tracing and preserved dissent. SA-008 checks source, edition, dive counts and surviving caveats. SA-009 checks separate language histories and the difference between a valid alternative and a real error. SA-010 checks an unverified correction, preserved findings and a warranted change of mind. SA-011 checks owner, due date, receipt, and that discussion is not approval or completed work. An incomplete observer stays unknown and never passes. A failed or unknown realized outcome cannot produce a pass consequence. The checker does not branch on `case_id`.

5. **Examiner material stays out of the participant path.** Sealed inputs live in `tests/assurance/kits/*/inputs/` and are copied into the runtime library. Operator keys and comparison traces stay in the kit folders.

6. **Staging intake uses the same worker as SA-001.** Owner chats accept **Run SA-007** through **Run SA-011**, optional pinned fixtures, plan and due forms, and status or result by receipt. Defaults are the clean controls `s7c01`, `s8c01`, `s9c01`, `s10c01` and `s11c01`. Results stay `evidence_kind=replay`.

## What these kits do not do

They do not open production, schedules, tickets, Vault capture, a 60-day simulation, or live partner judgment. They do not claim Codex acceptance. They do not write historical Curator signals, Guild actions, or language archives.
