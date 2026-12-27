```
Initiative: INIT-2026-0036 MiniMoi 1.5 with INIT-2026-0037 MiniMoi 1.4
Serves: START_1_5_RETURNS_v0.3 and DESIGN_CLAUDE_CHAT_PARTNER_PERMISSION_v0.2
Purpose: Test partner returns in isolated German and Portuguese stores
Departs: None
Supersedes: None
Status: Local implementation in progress · Codex · 27 December 2026
```

Use synthetic conversations through each authenticated partner. Save attributed turns once,
retain the owner's reason, and ask for correction only on request. Find and Open must check
current access. A practice invitation leaves the phrasing to the learner.

Keep both plugins disabled by default. Release turn locks during tutor work and check
the same turn before delivering an answer. Keep a receipt even if Stop prevents delivery.
A delayed correction needs current rights and a live turn to attach to its pending save.
A restart may recover the reference and state only.

Run the tutor API, runtime, packaging, retention, door and partner plugin suites with temporary
stores, private PostgreSQL and loopback listeners. Keep Curator reads disconnected.
Live startup, Stop delivery and source permission services belong to the 1.4 integration.
