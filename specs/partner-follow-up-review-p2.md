```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_INTELLIGENT_PARTNERSHIP.md v1.1 · following a return
Purpose:      Find a possible follow-up without requiring the owner to remember the request number.
Departs:      Nothing
Supersedes:   None
Status:       implementation for verification · Codex · 30 December 2026
```

# What might still need attention?

Either partner can ask for a review of visible exchange histories. MC uses the existing notes tool with note set to `o-pending`. CoS uses shared lookup on an owner turn with open set to `o-pending`. The existing access, source freshness and tool controls apply. A literal search for the words remains available through `o-find:o-pending`.

A short briefing can hide a request for a decision behind newer updates. If a visible decision request in the current briefing input was left out, the partner can receive one suggestion to check the review list. A decision already shown takes priority. An optional cue may be omitted to stay within the briefing size. The cue adds no hidden reference, quoted text or receipt for a row omitted from the briefing. It cannot by itself establish whether the owner needs to intervene.

## How the list works

The database checks the current reader before selecting revisions or grouping events. An event belongs to an exchange only when its key starts with the full request identifier followed by a colon. For each event it prefers a complete visible copy and then the greatest occurrence number. It considers visible history, including older items outside the ordinary briefing window. A hidden return cannot change another reader's list.

A visible cancellation removes the request from this review. Its history remains available for an explicit lookup. If there is no visible result, select one reference for the request. Give decision requests first priority, then progress, then receipts and then an original ask. Within a priority use the latest event time, falling back to arrival time and then the highest occurrence number. A decision request may have been superseded. Its presence is a reason to check, never an automatic alert.

When results exist, only progress or a decision request dated strictly after the latest result can put the request back on the list. An undated result or a tie cannot prove reopening. The preview explains whether a result is missing or a later update exists. Follow `o-follow:NUMBER` to inspect the whole visible exchange, including earlier decisions, later evidence and the party responsible. Confirm the actual destination before recommending a retry.

Each page lists up to eight references, with a ninth used to determine continuation. MC continues at start 9 and CoS at offset 8 after a full first page. New entries may shift the order. Access is checked again on each page. A preview neither opens the source nor marks it as handed over. The tool has no authority to send a reminder, reopen a task, change ownership, write a commitment or retry an action. An empty page cannot prove all work is complete. A missing result does not establish a missed deadline.

## Checks

Use disposable PostgreSQL to check decision priority, a cancellation, a hidden result, later progress, tied and missing times, independent page cursors, revoked visibility and untouched opening and delivery ledgers. Verify the existing literal search and the ordinary tool permissions. Compare the proposed list on the existing staging history with a separate read-only calculation before deployment.
