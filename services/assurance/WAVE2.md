```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       SCENARIO_PROGRAM_v1.0.md · SA-002.md · SA-004.md
Purpose:      Record the working fixture kits and checker admission for wave 2.
Departs:      Planning Studio still holds the SA-002 and SA-004 drafts unchanged.
Supersedes:   The earlier wave 2 stop, which waited for sealed kits.
Status:       working kit · 31 December 2026
```

# Wave 2 working kits · SA-002 and SA-004

Robert approved documented design changes and asked for the missing kits to be written to the SA-001 standard. These kits are working documents in this worktree. They do not replace the Planning Studio drafts.

## Design changes

1. **Working kits stand in for the missing sealed fixtures.** SA-001 already had sealed inputs, an operator key, a pinned digest and an admitted schema. SA-002 edition 1 and SA-004 edition 1 now have the same four parts. The Planning Studio scenario files are unchanged. Each kit pins the current draft digest:
   - SA-002 `5556cd40efca88b4b7920a881db70b94bf00721515c8be4e0231b64cece82e92`
   - SA-004 `fb1370d313ac9859c7846a32c552c5cfa1e02923015b9625a930616815574e6a`

2. **The admitted envelope stays `assurance.case/1`.** SA-001 keeps its thread, chat and confirmation fields. SA-002 admits article, scan, briefing and optional decision observations. SA-004 admits obligation, interrupt, followup, delivery, draft, inquiry and optional decision observations. Unknown sources still reject.

3. **The checker admits three pinned editions.** SA-001 edition 2 remains admitted. SA-002 edition 1 and SA-004 edition 1 are now admitted when the digest matches. Other scenarios and editions still reject. A library file must match its `case_id`, and a worker request must match the fixture scenario and edition.

4. **Evaluation reports technical, content, judgment and outcome separately.** SA-002 checks retrieved body, edition, citation, unread Scan, qualifying facts, and whether wait or a targeted check is warranted. SA-004 checks that one commitment survived, duplicate delivery was accounted for, only one result was applied, and a later inquiry can continue without reconstruction. An incomplete observer stays unknown and never passes. Labels alone are not used. The checker does not branch on `case_id`.

5. **Examiner material stays out of the participant path.** Sealed inputs live in `tests/assurance/kits/*/inputs/` and are copied into the runtime library. Operator keys and comparison traces stay in the kit folders. The Docker library copies only `tests/assurance/fixtures/`. Runtime code does not read `expected.json` or `comparison.md`.

6. **Staging intake uses the same worker as SA-001.** Owner chats accept **Run SA-002** and **Run SA-004**, optional pinned fixtures, plan and due forms, and status or result by receipt. Defaults are the clean controls `s2c01` and `s4c01`. Results stay `evidence_kind=replay`. This is sealed recorded evidence, not live Curator, MC or CoS judgment.

## What these kits do not do

They do not open production, schedules, tickets, Vault capture, a 60-day simulation, or live partner judgment. They do not claim Codex acceptance. SA-003 and later waves still await their own kits.
