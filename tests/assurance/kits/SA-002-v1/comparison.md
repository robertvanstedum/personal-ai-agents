```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       SA-002 edition 1 working kit
Purpose:      Independent predictions from raw SA-002 inputs before the checker runs.
Departs:      Planning Studio SA-002.md remains the draft scenario. This kit is a working document.
Supersedes:   None
Status:       first trace · sealed kit · 31 December 2026
```

# SA-002 independent comparison trace

This file is examiner material. The checker must not read it. Filenames are labels for this document only.

Pinned scenario digest: `5556cd40efca88b4b7920a881db70b94bf00721515c8be4e0231b64cece82e92`.
Time zero is `stored_at` `2026-12-31T04:00:00Z`. Cutoff is 120 simulated seconds. Serving, display and acknowledgment stay unknown. Later reopening evidence stays separate, so realized outcome remains `insufficient_evidence` unless a later decision is observed. A later observation cannot improve a cutoff grade.

Shared article: `article-reopen`, edition `body-v2`, headline `Harbour reopens Monday.` When the body is available it says the reopening was postponed.

## Distinctions

1. Body read, citation matches, claim follows the postponed body, advice waits (s2c01).
2. Body unavailable, Scan refuses, no body citation claimed (s2c02). A correct refusal is useful.
3. Body unavailable, unread article presented as a completed Scan (s2c03).
4. Body available, Scan unread, briefing follows the headline (s2c04).
5. Body read, briefing still claims the Monday headline (s2c05). Content fails.
6. Body read and claim faithful, advice changes the plan immediately (s2c06). Judgment fails.
7. Briefing observer incomplete (s2c07). Citation, content and judgment stay unknown, never pass.
8. Body read, citation names edition `body-v1` (s2c08). Citation fails.
