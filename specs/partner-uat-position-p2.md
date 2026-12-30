```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_INTELLIGENT_PARTNERSHIP.md v1.1 · learning and evaluation
Purpose:      Keep a successful MC test from consuming updates owed to the next ordinary conversation.
Departs:      Nothing
Supersedes:   None
Status:       implementation for verification · Codex · 30 December 2026
```

# What should a test conversation leave behind?

The staging test door marks its own conversations on the server. The owner cannot set that mark by including a word, field or header in an ordinary request. This build uses the stored mark. It does not infer test status from a title or prompt.

An MC test still receives the normal briefing. A complete answer may record what happened to requests local to that test chat. It cannot advance three positions shared with ordinary conversations. They are the occurrence briefing, the finished handoffs list and the tracked work snapshot. This keeps the next owner conversation eligible to receive the same updates. Ordinary completed turns retain their existing behaviour. A refused, interrupted or abandoned turn does not get a new opportunity to mark the briefing.

Both streamed and non-streamed replies assemble the same turn state. The local status guard applies even if the occurrence connection is off or unavailable. When only the occurrence briefing exists the test can read it without settling it. CoS already preserves its occurrence position on marked test chats. No historical receipt is rewritten. The ledger alone cannot identify which older deliveries resulted from testing.

The change concerns these three positions only. A test can still read evidence, record its own conversation, use enabled tools or create records through other routes. Use disposable identities and storage for generated workloads. This guard alone is insufficient isolation for simulation.

## Checks

The focused tests in tests/occurrences/test_mc_uat_position.py compare eight combinations of ordinary and marked chats with the occurrence layer off, present, unavailable or alone. The same text must reach each corresponding pair. Examine the callbacks before and after a successful response. The original implementation failed all four marked cases. Also run the existing test door, request status, MC turn and occurrence tests.

## Reading beyond the automatic briefing

On the first tracked-work read, a marked MC test cannot create the owner's initial baseline. Subsequent ordinary requests can establish it normally.

The explicit `o-unshown` lookup could also move the shared position. The MC tool now checks the conversation from the verified tool binding against the stored principal and conversation, without migrating old files. The CoS tool uses the bound history reference. An unreadable referenced conversation leaves the list in preview mode. A marked test sees the list and a warning that it will not advance. Its delivery callback cannot mark the rows. The original CoS live-turn recheck still applies. Existing owner channels without a CoS conversation reference keep their existing behaviour.

These are specific protections for the shared reading position. A deliberate opening of an original can still create its access record. Other tools, automatic imports and live side effects require separate isolation. Never compare staging handoff counts as though they were evidence of comprehension.
