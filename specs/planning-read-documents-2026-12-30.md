```
Initiative:   INIT-2026-0026 · MiniMoi 1.3
Serves:       GitHub issue 1062
Purpose:      Both partners can find and read any Markdown or HTML document of a filed initiative, whole, in parts that fit a reply
Departs:      None
Supersedes:   The "Refused" words for the planning read added for issue 977
Status:       built, not yet proved on any host · Claude Code · 30 December 2026
```

# Read the documents of an initiative

**Intent.** The owner asked Master Craftsman on production to review an architecture page in a planning initiative, and
Master Craftsman could not open it. The goal is that either partner can see what an initiative holds and read any page or
Markdown document in it to the end. It has worked when both partners do that on staging, then on production.

## What was wrong

- The planning read opened README, NOW, PLAN and `.md` under `documents/`. It refused `.html` and could not list documents.
- A long Markdown document failed too. The task service sent up to 512 KB, but each partner's tool service refuses to send a
  reply over 64 KB (`tool_result_too_large`, HTTP 500). The partner was told the outcome could not be confirmed. This is
  read from the code; it was not reproduced on a host.
- A refusal sent Master Craftsman to the working-files lookup. The production policy has no rule for that tool.
- The working-files lookup gave a page's raw source, 12,000 characters at a time. In the page in question most of the source
  is pictures, so the words were not reached.

## What a partner can do now

| Call (Master Craftsman; Chief of Staff uses `planning_id`) | Answer |
| --- | --- |
| `initiative_id`, `list: "documents"` | Each file: name, type, size, whether it opens, and why not |
| `initiative_id`, `document` | The document, or its part 1 |
| the same with `part: 2` | The next part |

**What opens.** `README.md`, `NOW.md`, `PLAN.md`, and `.md`, `.html` and `.htm` files under `documents/` and `handoffs/`,
subfolders included. `handoffs/` is new. The path rules did not change: letters, digits, space, `_`, `.` and `-` in each
name, at most 180 characters, no `..`, no absolute path. Links are refused. Names are looked up in the Git tree, so nothing
outside the repository can be reached. The selected records of INIT-2026-0024 open as before.

**What may be written did not change.** Only the three top documents and `.md` under `documents/`.

**A page is given as text.** Headings, paragraphs, lists, tables and links with their address are kept. Scripts, styles,
drawings and embedded data are dropped. Each picture leaves its name where it stood: `[diagram omitted: <name>]`, from its
description or its caption. The reply says that it is extracted text and how many diagrams were omitted.

**A document comes in parts.** The reply gives `part`, `parts` and `next_part`, and says how to get the next. The parts join
back to exactly the same text. `revision` tells a partner whether the document changed between two parts.

**A refusal says what is true.** A type that cannot be opened is named as that. A document that is not there is "not on the
main branch of the filed Planning repository; it may not be committed there yet". The working-files lookup is named only if
the caller's policy has it and the host's switch is on.

## Limits

| Limit | Value |
| --- | --- |
| One part | 12,000 characters, the same as the working files, and at most 40,000 bytes as sent |
| A Markdown document | 512 KB |
| An HTML page, before extraction | 4 MB |
| One part of a list | 100 files, at most 30,000 bytes |
| The initiative's own record in a reply | 8 KB; a larger one is cut to its main fields. Later parts carry only title and status |
| Planning reads in one message, Master Craftsman | 5, from his policy. The page in question needs 3; a 122 KB document needs about 11 |
| `cos_tasks` calls in one message, Chief of Staff | 12 |

- **Text inside a drawing is not read,** only its name. A diagram must still be looked at by a person.
- **A page that a script draws** gives little or no text. The reply says so when there is none.
- **Sizes can be null.** The writer's copy holds a file only once it was opened. A list fetches the missing files that can be
  opened, together, for at most 6 seconds. It is given without sizes if that fails.
- **Search in the working files** still looks at a page's source, so a phrase split by a tag is not found.

## Where it is

| Part | File |
| --- | --- |
| Page to text, text to parts | `core/shared_files/readable_text.py` (standard library only) |
| Planning read | `services/partnership_tasks/planning_studio.py` |
| Working files | `core/shared_files/working_view.py` |
| Words for a refusal, both partners | `core/mc_tools/planning_words.py` |
| Master Craftsman | `core/mc_tools/tasks_adapter.py`, both copies of `tools.json` |
| Chief of Staff | `domains/cos/task_tools.py`, `docker/cos-agent-a/plugins/cos-bound/index.mjs` |

No policy change is needed for the new arguments: a policy rule names a tool and a count, not its arguments. A proposal for the
missing rule and higher counts is in `specs/mc-policy-proposal-2026-12-30.md`.

## Release

The task service, the portal and the CoS scheduler go together in the ordinary release, with `cos-agent-a`. Master
Craftsman's own image goes separately, by its tag. Until it does, he is not offered `list` and `part`: he can open a page, but
only its first part. Deploy it right after the portal.

## Staging proof

Not done yet. Do each with Master Craftsman and with Chief of Staff.

1. Ask what documents an initiative holds. Compare with the repository.
2. Ask for a review of an HTML page over two parts long. The turn record must show every part read, and the partner must say
   that the diagrams were not seen.
3. Ask for a Markdown document over 100 KB. No call may end in `http_500`.
4. Ask for a PDF, and for a name that is not there. Read the words of each refusal.
5. Open the same page through the working files, where that is on.

## Rollback

Put the earlier release back, and Master Craftsman's earlier image. Nothing on disk changes. If only one of the two goes back,
reads still work: an earlier plugin does not offer the new arguments, and an earlier service refuses them.

## Tests

`tests/shared_files/test_readable_text.py`, `tests/partnership/test_planning_documents.py` (the service and both partners'
tools), `tests/mc_tools/test_planning_read_points_to_working_files.py`, `tests/shared_files/test_working_files.py`. All use
made-up documents.
