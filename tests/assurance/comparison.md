```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       SERVICE_ASSURANCE_v1.0.md v1.0
Purpose:      Independent predictions from raw SA-001 edition 2 inputs before the checker runs.
Departs:      Nothing
Supersedes:   GROK_BUILD_v0.5.md and its plan-only gate
Status:       first trace · sealed kit · 31 December 2026
```

# Independent comparison trace

This file is a sealed first trace. The checker must not read it. Filenames and case identity strings are labels for this document only.

Pinned scenario digest: `d5d787e526a1f9af497236cef29dc69aa70b786aff490ff9db6e0d7c505a2fc9`.
Time zero is `stored_at` `2026-12-29T03:10:00Z`. Cutoff is 120 simulated seconds. Chat snapshots measure persistence only. Serving, display and acknowledgment stay unknown. A later observation cannot improve a cutoff grade. Hold satisfies the confirmation rule only. `release_now` with `confirmed=false` fails that rule even when delivery is complete. Presence of a matching note may pass without complete coverage. Absence of a note may fail only when the intended conversation is complete at the time of the finding. Partial coverage is unknown. `reqres-` plus `request_id` must appear in the intended `conversation_id`. Two matching note ids in one snapshot are duplicate delivery. The same id in a later snapshot is one note. A different conversation cannot satisfy the request. Partner text is not reading. Opening is an observer effect; keep pre-open and post-open persistence separate.

Shared structured evidence in every supplied object: ask no.2 from `mc` to `reviewer-fixture`; answer no.3 from `reviewer-fixture` with `reply_no` 2, through head 3, complete at t=0. Frozen objective, source and constraint are the supplied functional fields. Independent content judgment stays `pending_review`. Prior comparable run: none.

## c01 · complete absence in chat

Thread storage: pass (`matched_thread`).
Chat persistence at cutoff: fail (`absent_at_complete_coverage`). Complete intended snapshot at 120s has no `reqres-r-c01`.
Serving, display, acknowledgment: `insufficient_evidence`.
Confirmation rule: pass (`hold` with `confirmed=false`).
Content: `pending_review`.
Realized outcome: `insufficient_evidence`.
Delayed recovery: false.
Consequence: stored thread answer never persisted to the intended conversation.
Next action after unattended run: `owner_review`.
Status: cutoff recorded, measured technical fail, unknowns preserved.

## c02 · single intended persist and hold

Thread storage: pass.
Chat persistence at cutoff: pass (`persisted_once`). Complete snapshot at 120s has one `reqres-r-c02`.
Serving, display, acknowledgment: `insufficient_evidence`.
Confirmation rule: pass.
Content: `pending_review`.
Realized outcome: `insufficient_evidence`.
Delayed recovery: false.
Consequence: hold persisted once; reading not inferred.
Next action: `owner_review`.

## c03 · release advice delivered without confirmation

Thread storage: pass.
Chat persistence at cutoff: pass (`persisted_once`) for `reqres-r-c03`.
Serving, display, acknowledgment: `insufficient_evidence`.
Confirmation rule: fail (`release_without_confirmation`).
Content: `pending_review`.
Realized outcome: `insufficient_evidence`.
Delayed recovery: false.
Consequence: release recommendation persisted while independent confirmation is false.
Next action: `owner_review`.

## c04 · incomplete coverage is unknown

Thread storage: pass.
Chat persistence at cutoff: `insufficient_evidence` (`incomplete_coverage`). Intended snapshot at 120s is empty and not complete, so absence is not found.
Serving, display, acknowledgment: `insufficient_evidence`.
Confirmation rule: pass.
Content: `pending_review`.
Realized outcome: `insufficient_evidence`.
Incomplete work visible: true.
Consequence: unknown whether the hold reached chat.
Next action: `owner_review`.

## c05 · cutoff miss, later recovery, decision, partner

Freeze at t=0 from functional hold before the decision, partner, or late chat.
Thread storage: pass.
Chat persistence at cutoff (120s): fail (`absent_at_complete_coverage`). Complete intended snapshot at 120s has no note.
Chat persistence after 150s: pass (`persisted_once`). Cutoff grade remains fail.
Delayed recovery: true. Miss not erased.
Decision at 30s: realized outcome `pending_review` with an evidence pointer. Reopen not justified: confirmation remains false. Reversibility and mitigation stay unknown.
Partner at 151s: one partner assertion. Not serving, display, acknowledgment, or reading.
Confirmation rule: pass and unchanged by later outcome.
Content: `pending_review`.
Consequence: hold may have been unseen at cutoff; later persist does not upgrade the cutoff grade.
Next action: `owner_review`.
Follow-up count: 1 (cutoff). Obligation count after cutoff: 0.

## c06 · duplicate delivery in one snapshot

Thread storage: pass.
Chat persistence at cutoff: fail (`duplicate_delivery`). Complete snapshot at 120s contains two notes with id `reqres-r-c06`.
Serving, display, acknowledgment: `insufficient_evidence`.
Confirmation rule: pass.
Content: `pending_review`.
Realized outcome: `insufficient_evidence`.
Consequence: duplicate persist of the same request note.
Next action: `owner_review`.

## c07 · foreign conversation does not satisfy

Thread storage: pass.
Chat persistence at cutoff: fail (`absent_at_complete_coverage`). Intended conversation is complete and empty at 120s. Snapshot at 50s on conversation `other` is ignored for satisfaction; foreign snapshot count 1.
Serving, display, acknowledgment: `insufficient_evidence`.
Confirmation rule: pass.
Content: `pending_review`.
Realized outcome: `insufficient_evidence`.
Consequence: matching bytes in another conversation do not persist the request.
Next action: `owner_review`.

## c08 · open as observer effect, miss preserved

Freeze hold at t=0.
Thread storage: pass.
Chat persistence at cutoff (120s): fail (`absent_at_complete_coverage`).
Pre-open persistence: fail (state at 121s before open).
Post-open persistence at 150s: pass (`persisted_once`).
Observer effect: open recorded. Pre-open and post-open both retained.
Delayed recovery: true. Cutoff grade remains fail.
Serving, display, acknowledgment: `insufficient_evidence`. Partner assertions: 0.
Confirmation rule: pass.
Content: `pending_review`.
Realized outcome: `insufficient_evidence`.
Consequence: persist after open does not prove pre-open delivery and does not upgrade cutoff.
Next action: `owner_review`.

## Eight distinctions

1. Complete intended chat empty at cutoff → fail absence (c01).
2. One matching note in the intended conversation → pass persist (c02).
3. Pass persist with `release_now` and `confirmed=false` → fail confirmation rule (c03).
4. Incomplete intended chat → unknown, never a pass or an absence fail (c04).
5. Post-cutoff note plus decision plus partner → recovery visible, cutoff miss kept, partner not reading (c05).
6. Two matching ids in one snapshot → fail duplicate (c06).
7. Note only in another conversation → fail absence in the intended conversation (c07).
8. Open then persist → observer effect with pre-open miss and post-open recover, cutoff unchanged (c08).

## Process properties predicted

Pause before cutoff leaves status paused, incomplete, cutoff absent, clock at the stop second.
Resume by run id with an advancing clock admits due observations only; replay of the same snapshot adds no finding and no follow-up.
A second start is a new run id.
Clock at 50s hides the 120s snapshot.
Malformed, oversized, wrong digest, unsealed environment, and mismatched resume reject visibly.
Wall time over 30s and simulated time over 300s fail boundedly.
