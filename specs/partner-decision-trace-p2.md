```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md item 8 · PLAN.md v1.0
Purpose:      Distinguish what each partner could have known when a choice was made from evidence that arrived later.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.9 · Codex · 29 December 2026
```

# What did we know when we chose?

Later results can make an earlier recommendation look foolish or brilliant. To judge the work fairly, reconstruct the choice using what had reached that partner by then. Then ask what changed. Keep the reasons for setting another path aside, even if the choice was later reversed.

## What the reader gets

One manual command produces two private files for one partner and one decision. The English Markdown table compares the decision and review times. The matching JSON preserves eligible wording, occurrence identifiers, source revisions, declared arrival times, scope and disagreements in each view. Use it to find the underlying records. Both files stay in the owner-only run directory outside repositories. Each filename includes the role and run timestamp. Publication is separate for each file, so check for both after an interruption.

An unknown decision time leaves the entire first column unassessed and its JSON view null. A dated decision without evidence of arrival can still be known to the owner while absent from both partner views. A supplied timestamp establishes only the operator's account of availability. Evidence of the exact model input still requires a host record.

## How to prepare one comparison

Use an existing private directory and an authorised JSON list of work records. Confirm current permission before running. Supply either MC or CoS, a single decision identifier, the decision instant or the literal word unknown, the review instant and the private file. Use ISO timestamps with a time zone. A review cannot precede a known decision.

```sh
python3 -m scripts.partner_learning "$RUN" decision-trace "$ROLE" "$DECISION" "$WHEN" "$REVIEW" "$EVENTS" --permitted
```

The portable partner-learning-v1.9.pyz accepts the same arguments. Repeat for the other role using its own eligible evidence. Do not give the learner the review material.

Use the existing reconcile format. Give each occurrence a unique id and specify source, revision, claim, value and kind (original, forward or summary). Keep each claim narrow. Use a distinct claim for each alternative and its disposition, another for the reason and another for what would justify reconsideration. Keep the effective guidance version in the source revision. Record the decision maker, limits and relevant dates in the cited evidence. The reviewer supplies these distinctions. The software does not infer them from prose.

Include visible_to as a list of roles, evaluation_allowed as a boolean and available_at as an arrival time for a single role or a mapping by recipient. Leave an unknown recipient time out of the mapping. When supplied, recorded_at cannot follow arrival. Only authorised work material enters the comparison. Book, tutor and assessment material stay out. Duplicate occurrence identifiers anywhere in the input stop the run. Use neutral identifiers.

## How the pieces fit

Add decision_id, stage and scope to each entry. The command rejects a different decision, incompatible scope or multiple stages for one admitted claim. The two columns use inclusive cutoffs. Each later view includes the earlier evidence as well as newly available records.

| Stage | Required scope | What to look for |
|---|---|---|
| goal, fact, guidance | statement | Intended benefit, evidence and instructions in force at the time |
| alternative, evaluation | statement | Paths considered, reasoning, tradeoffs, tests and conditions for reopening |
| choice, authority | decision | Who decided what and which particular action they authorised |
| delivery, read | delivery and read respectively | Distinct receipts for arrival and opening |
| action, outcome | effect | Evidence of execution and a separate observation of the result against the goal |
| feedback | statement | What the owner or another observer reported |
| adjustment | decision | An actual revision to the choice or practice |

## How to read the result

A direct claim has an eligible original. Reported only means only copies are available. Contested means originals disagree. A conflicting copy is flagged separately and can overlap a count. Unknown means no eligible claim in the supplied view. A later original does not erase disagreement. Check the private wording and chronology before resolving it. The report digest supports comparison of the data, without authenticating the supplier.

For acceptance, use the filing decision already recorded under P2-01. Check the owner decision separately from evidence that MC or CoS received it. Without a reliable decision time or proof of arrival, leave those findings open. A filing receipt alone cannot establish that filing helped the owner. The comparison creates no instruction, memory entry, permission, qualification or live action. No automatic collection, independent judgment test or claim of partner learning is included.

## What changed since the decision · 30 December 2026 · Codex

The owner wants earlier paths kept in view when a partner changes its advice. The private decision report now compares the two sets of evidence already admitted for this partner. With an unknown decision time it says that a comparison is unavailable. It still shows the current evidence.

The summary counts earlier alternative claims, new original versions, repeated originals, later copies and claims that first became contested. The private JSON field `review_changes` connects those counts to claim and occurrence identifiers. Follow a claim into the earlier view for its alternatives and into the later records for source, version, arrival time and wording. A reported alternative can be present without direct support. Check its status before relying on it.

Within one claim a source, revision and extracted value identify a version. The earliest newly admitted occurrence represents that version, with the identifier breaking time ties. Forwarded and summarised copies never add an original. Two different original values create a disagreement, even if they came from successive revisions. The reviewer must decide whether one supersedes the other. A revised document may repeat the same fact. The comparison cannot decide whether advice should change or infer that a partner saw the evidence during a conversation. It grants no authority.

Shared historical reconciliation excludes records marked private, withdrawn, revoked, off record or UAT. If a record states the current access status it must be true. Explicit record and privacy modes must be on record. These checks override earlier evaluation permission in both views. They cannot discover a withdrawal missing from the input. The shared time reader rejects fractions beyond six digits to avoid silently moving an event across a cutoff.
