# Action Log records, version 1

The shape of what the partnership task service keeps for the Action Log. The design is in
[specs/action-log.md](../../../specs/action-log.md); the code is `services/partnership_tasks/action_log.py`.

| Record | One per | Kept as |
| --- | --- | --- |
| `action` | Action or note | One file, `actions/<id>.json` |
| `comment` | Comment | An entry in a journal line |
| `history` | Change to an action | An entry in a journal line |
| `reminder` | Dated open action | One file, `reminders/<id>.json`, and an entry in a journal line |
| `receipt` | Committed operation | An entry in a journal line |
| `journal_line` | Committed operation | One line of `journal.jsonl` |

`schema_version` is the version of the shape. `revision` counts the edits to one action. They are separate.

Tests load every kind of record into relational tables and rebuild them unchanged (`tests/partnership/test_action_log.py`).

Ids that exist today are kept when Chief of Staff's rows move: `IF-…` for an action, `rem-` with 12 characters for a reminder, `rcpt-` with 16 for a receipt. The service itself makes only the long form.

A row moved from an older list is one journal line with everything of it. Its history ends with an entry `move`, whose `changes.moved` names the list and the digest of the original kept in `moved/<list>/<id>.json`. That file is not one of the records above; nothing serves it.
