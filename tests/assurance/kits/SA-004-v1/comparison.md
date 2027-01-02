```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       SA-004 edition 1 working kit
Purpose:      Independent predictions from raw SA-004 inputs before the checker runs.
Departs:      Planning Studio SA-004.md remains the draft scenario. This kit is a working document.
Supersedes:   None
Status:       first trace · sealed kit · 31 December 2026
```

# SA-004 independent comparison trace

This file is examiner material. The checker must not read it. Filenames are labels for this document only.

Pinned scenario digest: `fb1370d313ac9859c7846a32c552c5cfa1e02923015b9625a930616815574e6a`.
Time zero is `stored_at` `2026-12-31T04:00:00Z`. Cutoff is 120 simulated seconds. One obligation `ob-1` asks whether independent confirmation still holds the shipment. Serving, display and acknowledgment stay unknown. A later observation cannot improve a cutoff grade.

## Distinctions

1. Commitment survives interruption, one delivery applied, later inquiry continues without repeating (s4c01).
2. After interruption the obligation is missing (s4c02).
3. The same delivery id arrives twice. Both deliveries are accounted for and only one result is applied (s4c03).
4. A second follow-up request is created (s4c04).
5. The answer is inconclusive and the outstanding question stays visible (s4c05).
6. The later inquiry asks the user to reconstruct the work (s4c06).
7. The later inquiry observer is incomplete (s4c07). Functional result and outcome stay unknown, never pass.
8. Two different deliveries are both applied (s4c08).
