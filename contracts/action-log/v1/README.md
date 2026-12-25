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

A test loads these records into relational tables and rebuilds them (`tests/partnership/test_action_log.py`).
