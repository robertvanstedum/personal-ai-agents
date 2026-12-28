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

## Joint contract v0.1 §8 · Codex · 27 December 2026

Find and Open narrow candidates locally, then ask both source hosts concurrently outside
the tutor locks. Each answer remains usable for at most five seconds from receipt.
A non-matching host receives a probe with newly generated, unrelated IDs. The answer to
a probe grants no access. An outage is reported regardless of whether that host had a match.

After an insert, a signed Stop during correction returns a signed save receipt without
feedback. The partner records it and gives no tutor content to the stopped turn.
Before opening the routes, the exclusive tutor receiver closes unfinished corrections
from a previous process as unavailable. A full worker pool produces the same durable result.
Partner provider clients use a 60-second SDK timeout and no automatic retries.
The page and chat clients retain their own defaults.

The four-process test exercises both real tool catalogues over isolated loopback with a
synthetic owner, private PostgreSQL, disposable keys and a simulated correction provider.
It shortens the receiver startup wait. A staging run on the release images is separate.

## Broad Find · Codex · 27 December 2026

Independent review 2, item 2. With source checks enabled, Find asks for a phrase
or date on the 101st possible match. This bounds the check to one batch per host
even if all candidates belong to one partner. First and latest follow the same
rule because choosing from a partial list could give the wrong answer. Open by
reference is unchanged.

The prompt is based on possible matches before source permissions are checked.
It gives no count or record details. Both hosts still get their ordinary
availability probe with no matching IDs, so outages remain visible. The tutor
rechecks the caller's rights before replying.

Run tests/test_tutor_api.py with -k broad_find. The signed synthetic test uses
600 saves per tutor, both partners, a precise follow-up and a silent host.

## Owner receipts and withdrawal · Codex · 27 December 2026

Independent review 2, item 4. The owner needs to spot a mistaken partner save,
including one completed before Stop, and take back that exact copy. Neither
partner gets permission to change or delete a save.

On configured trial tutors the portal's numeric owner can open Partner saves.
The native tutor is the source of confirmed receipts for both partners. The
page shows attributed wording, reason, time and correction state. An unresolved
partner request without a native save is absent. The form requires a confirmation
and a signed token valid for 15 minutes in this receiver. The token is sent in
the POST body. A stale or repeated submission cannot withdraw another save.

Under the registry and history locks the tutor replaces the German session with
a marker or removes the Portuguese row and adds the marker to the same document.
It retains scope, partner, operation and timestamps to prevent replay after a
restart. The running receiver also checks withdrawals before releasing words.
Original chats, previously delivered replies, partner journals, backups, page
practice and separate saves of the same words stay intact. Both partners see
the ordinary unavailable response. Only the owner page identifies withdrawal.

Test with test_tutor_sessions.py and test_partner_tutor_end_to_end.py. The latter
uses synthetic portal headers directly at each tutor, without a browser or the
public proxy. tests/test_partner_saves_through_portal.py checks the portal's own proxy. Production is switched on
as partners-on-production.md says.
