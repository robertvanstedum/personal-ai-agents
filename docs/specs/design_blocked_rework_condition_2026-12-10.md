# Design: Blocked and Rework as a Condition (#177 item 4)

**Author:** Claude Code (build #177)
**Date:** 2026-12-10
**Status:** In build, pending cross review

## Summary

Blocked and rework become a **condition** shown next to the stage (e.g.
"In build · blocked") rather than a stage that replaces it.

## Field change

No new stored fields. The queue file (`build_queue.json`) continues to store
`"status": "blocked"` or `"status": "rework"` with the existing trouble fields
(`trouble_reason`, `trouble_from`, `trouble_since`). This is a **reader-layer
change**: the queue reader (`adapters/queue_reader.py`) adds two derived fields:

- `condition`: `"blocked"` or `"rework"` when the status is a trouble status;
  empty string otherwise.
- `condition_from`: the `trouble_from` value (the stage the item was in before
  trouble); empty string when no condition.

The UI displays `condition_from` as the stage and `condition` as the suffix.

## Migrating existing items

No data migration. Existing items with `status: "blocked"` already have
`trouble_from` recording their previous stage. Items with `status: "rework"`
likewise. The reader derives the display from these existing fields.

Legacy items with `status: "blocked"` but no `trouble_from` (from before the
trouble fields were added) show the condition without a stage prefix; the status
badge still renders correctly.

## History records

Journal entries continue to record status transitions (`from: "in_build"`,
`to: "blocked"`). The history endpoint interprets these: a transition to
blocked or rework is shown as "set condition blocked" and a transition away
from trouble is shown as "cleared condition · <new stage>". No change to the
journal format.

## Version check and receipts

Unchanged. The `item_digest` is computed from the stored item (which still uses
`status: "blocked"`), so the compare-and-swap mechanism works exactly as before.
Receipts are issued for every write through the queue store.

## Affected code

| Component | Change |
|-----------|--------|
| `adapters/queue_reader.py` | Adds `condition`, `condition_from` to `normalize()` |
| `guild_floor/build_log.html` | Caption updated |
| `static/js/build_log.js` | Stage/condition display in table, drawer, status form |
| `static/css/build_log.css` | Condition badge styles |
| `templates/guild/build_log.html` | Legacy page: stage + condition display, form |
| `pages.py` | Passes `conditions` list in log_data |
| `app.py` | Legacy history uses journal; condition field in update_build_status |
| `lights.py` | Unchanged (reads `status` field directly) |
| `needs.py` | Unchanged (reads `status` field directly) |
| `queue_store.py` | Unchanged (blocked/rework remain valid statuses) |

## Cross review

Required before merge. The change is additive (new derived fields in the reader)
and backward compatible (the store model is unchanged).
