# Steering a typed reply in CoS and MC

Package 43 · 15 December 2026 · Staging supplement to spec 770, slice 3, following request 346

The owner asks for a comparison of fiber providers. While the answer is forming, the owner adds “Focus on network operations and skip pricing.” Ordinary Send leaves the message in order. **Send now** asks the same lead to take the correction next. It also works on an eligible queued note. Keep the original question, the interruption and the correction together so another session can explain what happened.

```mermaid
flowchart TD
  A[Owner types a correction] --> B{Send now?}
  B -->|No| C[Ordinary ordered delivery]
  B -->|Yes| D[Verify owner, request and chat]
  D --> E{Can the typed reply stop safely?}
  E -->|Yes| F[Mark unfinished and retain available text]
  E -->|No| G[Keep priority or report a conflict]
  F --> H[Wait for the runtime to release]
  G --> I[Check the original receipt before retrying]
  H --> J[Answer with the correction and explain unfinished work]
```

## Guarantees and boundaries

* A correction is a new owner turn. It never approves an action or transfers a role. Earlier evidence is quoted context. Leave action approvals and delivery receipts intact. If an effect might have started, check the target before repeating it.
* CoS checks the signed owner, conversation, active turn and queued contents. Fence future tools, record the interruption and suppress a late answer. Serialize inference and keep the priority answer read-only. A provider call can finish and incur cost while the correction waits. A stale target or failed stop must return a refusal.
* MC persists priority in the owner ledger. Order priority messages by entry ID and preserve ordinary queue order. Interrupt only a matching local typed stream. A different worker or busy operation can finish first. Preserve the partial reply as a platform note when acknowledged. Leave a pause in force if the outcome is uncertain. Dispatch depends on the active or reopened client.
* Leave live voice running. This slice covers typed steering. Voice context, when available, uses the existing voice channel. A device refresh must use the saved identity to check delivery before resubmission.
* Use the existing staging switches. Leave production unchanged. Restore both prior images and their receipt together on failed health checks.

## Acceptance

Run both roles with a synthetic owner. Check the ordinary queue, a priority correction while busy, interrupted history, a replay of the same identity and a stale or wrong target. Confirm the corrected answer in the same chat, no duplicate reply and no implied approval. Distinguish component evidence from live model evidence. See QUEUE.md for the overlap drill and the shared skills specification for evidence, resumption and return rules.
