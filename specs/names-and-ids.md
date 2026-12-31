```
Initiative:   INIT-2026-0037 MiniMoi 1.4
Serves:       TECHNICAL_PLAN_1_4_NAMES_IDS_AND_FIRST_SAVE_v0.2_2026-12-26.md, pieces A and B; PROPOSAL_1_4_PLATFORM_ID_AND_NAMES_v0.3_2026-12-26.md, sections 1 to 3; HANDOFF_CLAUDE_CODE_TO_GROK_1_4_BUILD_NAMES_AND_IDS_2026-12-26.md
Purpose:      Record what was built for the one list of names and the maker of ids, and the choices the builder made
Departs:      Nothing
Supersedes:   None
Status:       draft · Grok · 26 December 2026 · build on branch grok/14-names-and-ids · no push, merge or deployment
```

# Names and ids

The list of MiniMoi names and the maker of platform ids. Written out of the build of pieces A and B. Comments follow the installation's comments process (`code-comments`, candidate).

## Why, the goal, and how we will know

Names of agents, environments and the installation are kept in many places that disagree, and each part of MiniMoi makes ids its own way. 1.5 is about to save things that one partner stores and another finds.

**Goal.** One list to read names from, and one way to make an id, ready for 1.5's first save.

**It worked when** an id of every listed kind can be made, read back and stored; an unlisted kind cannot; the Action Log's own tests pass unchanged; and a report shows where today's code differs from the list.

## What was built

| File | What it is |
|---|---|
| `core/names.json` | The one list: caller kinds, seats, principal, environments, installations with thread names, kinds of thing, domains, old spellings |
| `core/names.py` | Reader. Lookups refuse an unknown name. Installation settings can be checked. Difference report. Grants no rights |
| `core/platform_ids.py` | Maker, read-back, store conversion, work-thread show, `T-` / `IF-` read |
| `scripts/report_name_differences.py` | Thin command for the difference report |
| `services/partnership_tasks/action_log.py` | `_new` calls the maker. Same form of id, same records, same refusals |

The `cos-scheduler` image already copies `core/` whole (`docker/Dockerfile.cos-scheduler`, `COPY core/ core/`). `names.json` sits beside `names.py` and is found at `/app/core/names.json` in that layout. Confirmed by reading the Dockerfile; the image was not rebuilt.

## Piece A · the list

**Caller kinds.** `person`, `agent`, `program`.

**Seats.** `owner`, `mc`, `cos`, `claude-code`, `codex`, `grok`, `grok-build` (added 31 December 2026: Grok Build is an agent of its own, not another spelling of `grok`), plus helper seats found in use: `apprentice`, `ea`, and the production seats-file program `merger`.

**Principal.** `robert`. Distinct from the seat `owner`.

**Environments.** `dev`, `staging`, `prod`.

**Installation.** One word: `production`. Work-thread namespaces: `production` for `prod`, `staging` for `staging`. No `dev` thread namespace was found in the code; the list stores `null` and the reader returns `None`. None was invented.

**Kinds of thing.** `lib-`, `sav-`, `itm-`, `exc-`, `cnv-`, `trn-`, `thr-` (shown, never made), `act-`, `cmt-`, `rem-`, `his-`, `rcp-`, `hlt-`, `dep-`, `tst-`. Each has one sentence of what counts as one item. `src-` and `art-` are not on the list.

**Domains.** Those in use: `german`, `portuguese`, `curator`, `guild`, and `records` (it has a domain app).

**Old spellings.** `owner:robert` is understood when read and is not a seat.

**Installation check.** Callers pass the three named settings. They need not be the same string: `MINIMOI_INSTALLATION` is the installation word; the seats file's `installation` is the thread namespace for that environment. When environment is omitted, seats and work-thread namespaces are resolved together: the same mapping is accepted, and two namespaces that imply different environments are refused. Work threads are never assumed to be prod. `MINIMOI_INSTALLATION_ID` is accepted only when it is a listed installation word; other identifiers disagree with this list. Nothing calls this yet. Values of settings are never printed.

**Difference report.** The tested command is `python -m core.names differences` from the repository root. `scripts/report_name_differences.py` adds the repository root to `sys.path` and calls the same function. Seed paths from the brief are always visited. Further declarations are discovered under `core/`, `contracts/` and `scripts/operations/`. It reads collection assignment keys, allowed values, and environment membership, including `doc.get("environment")`. A lone string (a setting or default) is not a name list. Unfamiliar names in a declaration are extras. Unrelated literals in the same file are ignored. Unreadable files, including invalid UTF-8 and a malformed sibling beside a valid one, are labelled by path and the rest of the report continues. Files with no extractable list are counted as skipped. The opening line of the report names how many files were scanned, unreadable and skipped. It only reads, and it does not fail the build. Short lists are reported with the note "short on purpose". None of the differences in today's code were fixed. The list files `core/names.py` and `core/names.json` are not compared to themselves.

## Piece B · the maker

**Make.** `make(kind)` returns the kind's code, a hyphen and 32 lowercase hex from a version-4 unique id. It remembers nothing. A retry that must return the same id is the room's job, not the maker's. Callers may pass `act` or `act-`.

**Read back.** `parse` splits a platform id into kind and 32 hex. Refuses an unknown kind, a wrong shape, capitals in the hex, or a stored kind that disagrees with the id.

**Store.** `to_uuid` / `from_uuid` convert to the database's unique-id type and back, with the kind kept separately. No SQL and no migration.

**Work threads.** `show_thread` takes an existing unique id and returns `thr-` plus 32 hex. `make("thr")` is refused. A `T-` short reference is not enough to rebuild 32 hex.

**Read, never made.** `read` accepts `T-` with eight hex (the Action Log's `THREAD_REF`) and `IF-` in the form `ACTION_ID` already accepts. Operation ids and `op-` keys stay outside.

**Action Log.** `_new` is the only change to an existing behaviour path.

## What must stay true

1. The maker does not return the same id on a retry. The room does.
2. An id or a name grants nothing. No code here decides access.
3. Nothing was renamed. No existing record was touched.
4. Curator, the tutors, Chief of Staff and Master Craftsman were not changed.

## Tests

- `tests/test_names.py`
- `tests/test_platform_ids.py`
- `tests/partnership/test_action_log*.py` unedited
