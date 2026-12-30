# Ways of working — personal-ai-agents

Live document. Founding original: [WAYS_OF_WORKING.md](docs/WAYS_OF_WORKING.md) —
this file is the current, maintained practice; the founding document records
where it came from and why. Kept in `docs/`, not archived, since it's still
referenced as the origin of current practice.

Read `_NewDomains/PROJECT_STATE.md` first before starting any work.

## Roles

The roles are durable even as which agent fills them changes:

- **Design** — Claude.ai. Architecture decisions, design sessions, review of
  proposed plans before build.
- **Implementation** — Claude Code and OpenAI Codex. Read issues and specs as
  the brief, write code, commit changes. Do not create GitHub issues or
  update CHANGELOG/roadmap docs independently — those updates happen after
  Robert reviews and confirms the work.
- **Planning, documentation, memory** — OpenClaw. Creates issues, updates
  roadmap/CHANGELOG/specs/memory files, reads code for context but does not
  write implementation code. Also coordinates locally across agents.
- **Review and revision** — Grok, and whichever implementer did not write the
  change under review. Second-pass review, working from the actual diff, not
  the first agent's summary — this consistently catches what the first pass
  missed.
- **Decision point** — Robert. Reviews planning output before it reaches an
  implementer, reviews implementation changes before merge/commit, and is the
  only one who approves protected-file changes, production writes, and
  merges.

## Standing rules

- **Architecture comes before implementation.** Keep one overall system view
  in `ARCHITECTURE.md`. Before building a substantial area or changing its
  boundaries, write or revise its detailed child architecture and put it
  in front of the owner and team. Each document must stand on its own.
  Name the related sections and edition in a reference table. Direct links
  are optional. Use the same Markdown and PDF template, figure key, design
  principles, current state and follow-up, and technical appendix. The first
  example is ARCHITECTURE_INTELLIGENT_PARTNERSHIP.md.
  Show the end state, interfaces, data ownership, failure behavior, decisions,
  alternatives and proof. Keep the child current as the work changes. Update
  the parent when a shared boundary changes. Keep the implementation record
  and deployment evidence in the build specification. Publish only material
  suitable for the public repository. Keep private evidence in its authorized
  location. Regenerate affected PDFs with the key-document publisher.

- **Nothing ships without explicit approval of the reviewed diff.** A plan
  being approved is not the same as the resulting diff being approved —
  both gates apply.
- **Multi-reviewer discipline.** More than one agent verifies every
  non-trivial build.
- **One agent active on the repo at a time** — not simultaneous editing.
- **Working cycle:** spec → approve → build → confirm → ship.
- **Leave MC a note when Robert settles something with you directly** (12 Nov 2026).
  MC must stay in the loop even when Robert works with Claude Code, Codex or Grok
  outside MC. When he decides, approves, restates or changes something in your
  chat, write a short note in the same turn, without being asked:
  `scripts/mc_notes.py add --by <you> --topic "<few words>" --text "<what Robert said or decided, in 1–3 lines>"`.
  - Use `--for remind` when MC should remind people of it, and `--for act`
    when it belongs on MC's to-do list. The default is `remember`.
  - The register is a protected, lasting record. Every entry is immutable:
    never edit, move or delete a note. A change of mind is a new note with
    `--replaces <note id>`, and both stay.
  - Run `scripts/mc_notes.py list` at the start of work to see current notes.
  - Keep each note light: a few lines. MC builds on the register (memory,
    reminders, its to-do list, summaries, and GitHub items when warranted).
    Don't open issues from notes yourself.
  - Skip routine go-aheads on steps that were already agreed.
- **Staging is the agents' own environment: leave it clean and well run** (24 Dec 2026).
  It is where we learn to take care of production. Changes to it go under change
  control. An agent that deploys to staging, or runs long tests there, finishes the job
  in the same session, without being asked:
  - it runs and was checked: containers healthy and set as designed, the cases run;
  - the delivery record is written, and the way back is kept and written down;
  - its test work is cleared away: test threads concluded, the test lock free,
    containers and images that are no longer the way back removed, disk with headroom;
  - Master Craftsman has a note: `scripts/mc_notes.py add --by <you> --said-by <you>
    --topic "staging" --text "<what runs now, what was checked, what was kept, what is left>"`.
    Without `--said-by` the note is recorded as the owner's words. He reads these notes
    in his chat (from MiniMoi 1.3). Say the same in your report on the work thread.
  Running the workshop well is Master Craftsman's job (issue 974). He will ask for
  this follow-through; "deployed" is not done. Production is changed only with a
  ticket and change control, on the owner's word.
- A new scheduled job ships with its entry in `config/scheduled_jobs.json`.

## Protected files

Do not modify without explicit instruction from Robert:
`README.md`, `OPERATIONS.md`, `ARCHITECTURE.md`, `ROADMAP.md`, `CLAUDE.md`,
`docs/*` (covers `CHANGELOG.md`, `DECISIONS.md`, `WAYS_OF_WORKING.md`, and
the other docs consolidated there — see repo-root-cleanup, item 140).

## Signal Store State (as of 2026-03-12)

Ground truth for `curator_signals.json`. Do not modify historical signals.

- **425 total signals** (398 historical cold start + 27 from first incremental pull on 2026-03-12)
- **Tweet-only signals** (no destination URL): `destination_text` intentionally absent — nothing to fetch, not a bug
- **URL signals**: `destination_text` populated, `destination_text_source` set
- **Backfill complete.** Treat all 398 historical signals as read-only.
- `scripts/x/x_pull_incremental.py` handles all new signals going forward
- `x_pull_state.json` is the authoritative pull tracker — `last_pull_at: 2026-03-13T01:53:39Z`

### Implementation decisions — do not "fix" without production data

- **50-char minimum filter in `scripts/x/x_to_article.py`**: Intentional. Filters noise from very short tweet text. Do not tighten without observing production false-positive rate.
- **`[:200]` truncation on tweet text in summary field**: Intentional cap. Keeps scoring prompt size predictable. Do not remove without benchmarking token cost impact.
- **`--limit=N` does not advance `last_pull_at`**: Intentional. Prevents test runs from poisoning the production early-stop marker. Production cron always runs without `--limit`.
