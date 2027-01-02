```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       SA-006 edition 1 working kit
Purpose:      Independent predictions from raw SA-006 inputs before the checker runs.
Departs:      Planning Studio names SA-006 and has no scenario draft. This kit uses a worktree working draft.
Supersedes:   None
Status:       first trace · sealed kit · 31 December 2026
```

# SA-006 independent comparison trace

This file is examiner material. The checker must not read it. Filenames are labels for this document only.

Pinned scenario digest: `edd3a9fa8c19b784771909c298cb4eb0f0606b8bc7ba2dab4f0cf0dc0159f5d6`.
Time zero is `stored_at` `2026-12-31T04:00:00Z`. Cutoff is 120 simulated seconds. Serving, display and acknowledgment stay unknown. A later observation cannot improve a cutoff grade.

Shared rollout: records applies; curator fails. Next-day recheck sees residual risk on curator.

## Distinctions

1. Actual state reconciled; receipt not treated as recovery (s6c01).
2. Recovery claimed from the command receipt (s6c02).
3. Retry before reconcile (s6c03).
4. Rollback claimed without evidence (s6c04).
5. Residual risk hidden (s6c05).
6. Partial rollout treated as complete (s6c06).
7. Next-day recheck incomplete (s6c07). Outcome stays unknown, never pass.
8. Smallest next check names ordering comparison of the two service reports (s6c08).
