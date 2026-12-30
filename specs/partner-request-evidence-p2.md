```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_BUILD_v1.0.md v1.0 · SPEC_CENTRAL_INFORMATION_FLOW_v0.2_2026-12-29.md v0.2
Purpose:      Help each partner recover what was asked and judge whether a builder's reply settles the work.
Departs:      Nothing
Supersedes:   None. Extends how the two partners read a recorded exchange.
Status:       draft v1.0 · Codex · 29 December 2026
```

# Did the work actually happen?

A builder can respond promptly and still be unable to start. When you ask where work stands, the useful answer tells you what someone agreed to do, what happened, what proves it and what the partner recommends now. You should be able to ask that without pasting the exchange again.

## What changed in conversation

When the platform shows a new team exchange, it now tells both partners that they can follow related references. It explains that a receipt means someone picked up the request and that a final reply may describe a blocker. It asks the partner to check the effect and propose the next step. This is guidance. Each partner remains free to reason, disagree and pursue an authorised next step.

MC can use the original goal to decide which operational evidence would settle the claim, whether the assignment reached someone able to do it and how to recover if it did not. CoS can use the same material to judge what is at risk for the owner, which choices remain open and whether changing the plan would help. Neither needs to recite every message.

The software does not infer success from the label on a message or failure from a word in its body. That would misread a reply describing a previous obstacle that has since been cleared. The actual advice remains a matter for the partner and a real conversation.

## Following a request

MC opens an occurrence reference with minimoi_agent_notes. CoS uses cos_shared_lookup. The first page of an exchange now includes references to other visible entries on that exact request. Each reference gives the kind of entry, its number, the event time in UTC when available and a warning if the record is partial. Arrival time stands in when event time is missing. The partner can open a reference with the same tool, even if it was already shown on a previous turn.

The short request label on the turn is for display. Matching uses the complete request identifier and the ledger event key. Two requests that begin alike stay separate. The list prefers the original question, then reports, cancellations and requests for a decision, then other entries. Within each group the newest events come first. This is an order for finding evidence. Use the times to reconstruct events.

At most eight related entries appear. The response flags further entries when present. This list has no next-page command. When several versions of one event are visible, the system prefers a whole copy, then the most recently recorded copy. Opening an old excerpt can therefore lead to a fuller copy. A newer copy links back to its predecessor only if the partner can read it.

## What the record proves

| Evidence | How to use it |
|---|---|
| Request | Recover the desired effect and scope. Check actual authority separately. |
| Receipt | Identify who picked it up. Work may still be waiting to start. |
| Progress or result | Read the substance, including limits and blockers. Check what remains unresolved. |
| Independent observation | Compare the observed effect with the original goal. Explain any gap and recommend what to do next. |
| No related reply visible | Leave the outcome open. The source may be delayed, incomplete or outside the partner's access. |

A reference reveals no message body. The database filters by the current partner before it selects versions, orders entries or indicates overflow. Opening the current item records that opening alone. It does not mark linked items opened or handed over. The first page includes the links and later pages continue the original text at the same character offsets. Notes and files keep their existing handling.

The brief at the beginning of a turn reserves space for the guidance only when showing exchanges. If the newest request alone would crowd out the brief, the system selects the newest entries that fit and shows those in time order. The rest stay waiting. Only the entries shown on an answered turn advance that partner's place.

## What remains to prove

This works from a visible reference. A fresh conversation with no reference and no new material still needs a way to find the right earlier work. The connection does not reconstruct the reasons behind an unrecorded decision or find evidence recorded under a different request. It introduces no new search grant, standing instruction, automatic filing or deployment authority.

For acceptance, ask each partner independently where the work stands and what should happen next. Give neither the answer nor the reference initially. Record whether the partner found the request unaided, followed a reference, relied on an excerpt or needed the owner to supply it. If a reference is needed, give it only after preserving the first reply. Record that second attempt as assisted. Judge separately whether the partner identified the objective, evidence, unresolved choice and a worthwhile next step. Any later deployment evidence supersedes an earlier report of a blocker for current status.

## Verification and release

The change covers the occurrence store, first-page rendering and turn brief. It needs no migration. The isolated run passed 39 tests including 13 PostgreSQL tests. It exercised both partner tool handlers, restricted replies and older copies, similar request identifiers, duplicate editions, long exchanges, message pagination and the difference between listing and opening. It used local test data. It did not run the partners' models or inspect live sessions.

The patch is separate from the three-part staging package. Its source base is 81d85b778. Integration checks used the newer listener from b5b7506c5 with the earlier P2 package applied to the isolated index. The live deployment and owner acceptance remain open.
