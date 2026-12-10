# Design: Blocked and Rework as a Condition (Build Log item 177, part 4)

**Author:** Claude Code (Build Log item 177)
**Date:** 2026-12-10
**Status:** In build. Revised after the Grok cross review of PR 889 (verdict: needs changes).

## Summary

Blocked and rework become a **condition** shown next to the stage (for example
"in build · blocked") rather than a stage that replaces it.

## Stored data

No new stored fields and no migration. The queue file (`build_queue.json`)
still stores `"status": "blocked"` or `"status": "rework"` with the trouble
fields (`trouble_reason`, `trouble_from`, `trouble_since`). `trouble_from` is
the stage the item holds under the condition.

The reader (`adapters/queue_reader.py`, `normalize`) derives, at read time:

- `condition`: `"blocked"` or `"rework"` for a trouble status, else `""`.
- `condition_from`: `trouble_from` when it is a real stage (not blocked or
  rework, and a known status), else `""`.
- `stage`: the stage shown and saved: `condition_from` under a condition,
  else the status.
- `github_link`: `{href, label}` for an issue of this repository, else none
  (see "Issue links").

The legacy `/guild/build` page reads raw items. It derives the same display
fields into a separate map passed to the template. **They are never written
onto the item**, because the forms' unchanged-check digest is
`item_digest(item)` of the stored item; an extra key would make every Save,
comment and edit a conflict.

## Saving a stage and a condition

Both pages post a stage and a condition. One rule, on both pages:

| Condition chosen | Sent to the queue store | Result |
|---|---|---|
| blocked or rework | `to` = the condition, `stage` = the chosen stage | status = condition, `trouble_from` = the chosen stage. A stage change made in the same Save is kept. A reason is required (the reason field is prefilled with the current reason). `trouble_since` is kept while the item stays in trouble. |
| none | `to` = the chosen stage | the stage is saved and the condition is cleared (trouble fields removed). |

`QueueStore.save_status` takes an optional `stage` for this. It must be a
stage, never blocked or rework. Without it the earlier rules apply unchanged.

**Idempotency.** When a stage is sent with a condition, it is part of the
Save's request hash. The same idempotency key resubmitted with another stage
or another condition is refused as `idempotency_mismatch` (nothing written);
the identical request gets the first receipt back. A Save without a stage
hashes exactly as before.

**Saved views** (Shop floor: Ready, In progress, Roadmap) read the stage an
item holds, like the Stage filter: an item blocked in build is in In progress
and in Trouble.

**No-op Save.** A Save that changes nothing (same status; for a condition,
the same reason and the same stage) writes nothing, adds no journal entry and
returns `unchanged`. `last_transition_at` is never re-timed by a no-op.

**"Suggest: clear blocked, back to <stage>"** (Shop floor drawer) clears the
condition and selects the stage held under it. Save then writes it.

**A trouble row with no recorded stage** (older rows without `trouble_from`).
Neither page fills a default in. The stage select starts on "Choose a stage"
(a normal, posted option, never a selected disabled one), with a note that
the stage before the condition was not recorded.

- Keeping the condition without choosing: allowed; `trouble_from` stays
  unrecorded.
- Keeping the condition and choosing a stage: the stage is recorded as
  `trouble_from`.
- Clearing the condition without choosing: refused with "Choose a stage for
  #N …. Nothing was saved". The item is never written as idea.
- An item whose stored status is not a known stage (for example "shipped"),
  saved with no stage and no condition, is refused with its own message:
  "its stored status is not a stage the page knows".
- Setting a condition on such an item also needs a chosen stage. An unknown
  status is never stored as `trouble_from`; the queue store refuses it
  (`UNKNOWN_STAGE_REASON`), on both pages and the API.

The Shop floor GitHub column filter matches the label the column shows
("#41") as well as the stored value.

## Display

- Stage badge: `condition_from · condition` ("in build · blocked"), or the
  condition alone when the stage was never recorded. Never "blocked ·
  blocked".
- Shop floor drawer header and the Stage fact use the same label.
- Stage filter (both pages): a stage matches items held at that stage by a
  condition too; Blocked and Rework filter by the condition.
- Filter order on the legacy page: idea, design, backlog, spec ready, in
  build, done, deferred, cancelled, superseded, then the conditions blocked
  and rework.
- One "Updated" column: the date of the last change with how long ago. The
  old Age column is gone.

## Issue links

`queue_reader.issue_link` is the one rule for both pages. Linked, labelled
"#41": a whole number, "41", "#41", or a full issues URL of
robertvanstedum/personal-ai-agents. Anything else (another repository's URL,
free text) is shown as text, never as a link.

Spec links name the repository (GitHub · personal-ai-agents, main). A spec
that resolves to a private `_working/` file is never linked to GitHub.

## History

Journal entries still record status transitions (`from: "in_build"`, `to:
"blocked"`); the journal format only gains `trouble_from`,
`left_trouble_from` and `stage_edit` in the item journal read.
`queue_reader.history_text` turns each entry into one line of plain text for
both pages:

- "set condition blocked (stage in build)"
- "cleared condition blocked · in build"
- "blocked: stage now design" / "blocked: reason a → b"
- "Edited: github issue "#4" → github issue "#5"" (only the fields that changed)
- "Comment: …", "Rank 1 → 2", "Created as idea"

The legacy history endpoint returns `{op, what, by, reason, at}` and the page
prints it as text (no HTML). An unreadable journal answers 503 with an error,
and the page shows "History unknown: the journal could not be read", never
"no history".

## Lights and Needs you

`lights.py` and `needs.py` count blocked and rework by the row's `condition`
(`lights.condition_of`), the same rows the Build Log shows with a condition.
An item under a condition is not counted as active, whatever its stage. The
numbers are the same as before, because the condition is derived from the
stored status.

## Version check and receipts

Unchanged. `item_digest` is computed from the stored item, and every write
goes through the queue store with a receipt.

## Affected code

| Component | Change |
|-----------|--------|
| `domains/guild/queue_store.py` | `save_status(stage=…)`; `unchanged` result for a no-op; item journal carries `trouble_from`, `left_trouble_from`, `stage_edit` |
| `adapters/queue_reader.py` | `condition`, `condition_from`, `stage`, `github_link`; `issue_link`; `history_text`; no GitHub link for `_working/` |
| `guild_ui/api.py` | status Save takes `stage`; `unchanged` message; journal entries carry `what` |
| `static/js/build_log_rules.js` | the drawer's rules (stage, label, filter, what a Save sends), tested in Node |
| `static/js/build_log.js`, `actions.js` | drawer and table use the rules; one Updated column |
| `minimoi_portal/app.py` | legacy page: display map (digest-safe), stage filter, Save semantics, `pick_stage` banner, history as text with real errors |
| `templates/guild/build_log.html` | legacy page: badge, stage select, issue link, filters, New spec list, history rendering |
| `lights.py`, `needs.py` | count by condition |

## Cross review

Grok reviewed PR 889 (needs changes). This revision answers every finding;
it needs a re-review before merge.
