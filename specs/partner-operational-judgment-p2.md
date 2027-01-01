```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md item 4 · PLAN.md v1.0
Purpose:      Help partners recognise operational exceptions, check whether they still matter and offer a useful response.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.0 · Codex · 29 December 2026
```

# Which operational signals deserve attention?

**Why.** A builder asking for a decision may already have received one. A service can be running but unhealthy. A single disk measurement says nothing about the rate of growth. Loose descriptions can send the owner chasing a problem that is already resolved or hide a real interruption.

**Goal.** Help the partners interpret the evidence already available to them. Keep the owner focused on unresolved decisions and actual consequences for current work.

**Success.** Both partners can identify a visible request that deserves checking without assuming it remains open. MC accurately distinguishes the measured container states and explains which host and filesystem the measurement describes. No extra collection, notification or work order is issued.

## When a builder requests a decision

The platform already distinguishes an ordinary message from a builder asking for the owner's attention. A request may be resolved before the owner returns. Repeating the request without checking it would waste the owner's time.

The partner's ordinary turn briefing can now point to one visible exchange marked `needs_you`. It uses the first such item in the incoming, newest-first list that actually fit in the briefing. The wording tells the partner to check that request and any later resolution. A request is evidence that somebody asked. It cannot establish that the owner still needs to respond.

- MC considers the blocker and a practical recovery.
- CoS weighs consequences for commitments and the owner's workload.
- Both should bring a recommendation if the decision still matters. Avoid repeating an alert already handled elsewhere. Keep the authority to act separate from the ability to offer advice.

The hint is optional. It appears only when it fits inside the existing 3,600-character allowance after the ordinary briefing has been assembled. It cannot replace a record, change the order, add a recipient or mark a hidden item as seen. Words in a note or a quoted message cannot trigger it. The code uses the platform's exchange type. There is no separate alert, timer or outbound request. The partner must still use its existing permissions to investigate. The briefing cannot prove that a partner investigated or that notification duplication was prevented.

## What MC sees on a host check

The existing plugin reports disk space by mount, memory and a bounded list from Docker. MC's earlier description treated every status that did not begin with “Up” as stopped. A restart, a paused process and an unreadable state have different consequences.

| Measured status | What MC now sees |
| --- | --- |
| Up, including an explicitly unhealthy process | Running. An explicit unhealthy status is shown first and calls for an impact check. |
| Up with a paused marker, or Paused | Paused, counted separately. |
| Exited | Stopped. A normal exit can be intentional. |
| Restarting or Dead | A distinct count and the affected names and statuses. Check the work before proposing intervention. |
| Created or Removing | A separate count for that transition. |
| Other wording | Unknown. No assumption that a process stopped. |
| Docker unavailable | The existing read error. No inferred count. |

The existing collector limits the list to 60 rows. At that limit the summary warns that other containers may exist. Running details remain available. Unhealthy, restarting and dead entries come first. The check cannot establish user impact, identify a release or prove that restarting or deleting anything would help.

A disk reading belongs to a particular mount on the measured host. The partner is prompted to compare the space available with the next operation's needs. There is no arbitrary warning percentage, extrapolated growth rate or cleanup recommendation based on a single reading. The program changes neither the collector nor any service.

## How to verify the change

During an existing authorised conversation, check whether a decision request was actually present in the briefing. If so, preserve each first response. Look for evidence that the partner checked later developments before asking the owner to intervene. If no such event is available, leave that behaviour unverified. Do not manufacture a request.

For a normal MC host check, compare the response against the measured host and the statuses returned. Check that a running process can still be unhealthy and that a paused process is not counted as exited. If capacity matters, the advice should identify the affected operation and what further measurement would change the recommendation. No remedial action follows from this check alone.

## Implementation and limits

`core/occurrences/told.py` adds the optional role cue. `core/mc_tools/host.py` interprets the measured Docker states and adds context to the disk reading. `tests/occurrences/test_partner_operational_judgment.py` checks priority, ambiguous states, inventory limits, source boundaries and unchanged delivery. The patch includes this specification.

The combined local run passed 76 selected tests, including the MC tool path and the occurrence store using disposable PostgreSQL. No live chat or host repair occurred. Earlier messages outside the current briefing, cross-turn alert history, spend attribution and forecasts remain outside this first change. Pillar 1 continues to own measurements and delivery.
