# Grok Build Vault collector · local build spec

Schema version: `minimoi.grok-build-record/1`

This is a manual, keyless, offline collector. It writes MiniMoi-owned export files. It does not ingest the shelf, call a cloud API, install a schedule, or read live Grok sources.

## How to run

Supply an allowlist file. Paths in that file are explicit. Tests and any default example use invented temporary roots. Do not put a real allowlist or export in this repository.

```
python -m core.grok_build_capture collect --allowlist /invented/tmp/allowlist.json --dry-run
python -m core.grok_build_capture collect --allowlist /invented/tmp/allowlist.json
python -m core.grok_build_capture parse --file /invented/tmp/export/records/<id>/current.json
python -m core.grok_build_capture map --file /invented/tmp/document-or-task.json
python -m core.grok_build_capture suppress --allowlist /invented/tmp/allowlist.json \
  --record-id grok-build:chat:<uuid> --content-sha256 <hash> \
  --authority invented_owner_retention
```

Allowlist schema: `minimoi.grok-build-allowlist/1`. Required fields: `project_id`, `workspace`, `transcript_root`, `export_root`. Optional roots: session metadata, store files, Results, invented task snapshots, invented simulated-cloud snapshots. Selection uses ids and paths. Titles are ignored.

Private modes: directories `0700`, files `0600`. The export root must sit outside the source roots.

## What it accepts

- Local transcript JSONL plus matching session metadata, when project id and workspace match the allowlist.
- Allowlisted store and Results text files, as document records. Binary files become pointers (path, size, sha256).
- Invented task snapshots, when a task snapshot root is allowlisted.
- Invented simulated-cloud snapshots, for later-route tests only.

Chat id: `grok-build:chat:<uuid>`. A local uuid and `bc-<uuid>` join only with matching project and workspace evidence.

A top-level local user line is `human` only with `speaker_basis` `local_top_level_user_line`. A user role on a worker assignment is not human. Injected notices, tool hand-backs, forwarded text and copied agent words are not human.

Documents and tasks map to one deterministic system turn each. That mapping does not write the shelf.

## What it refuses or skips

- A record whose schema is not `minimoi.grok-build-record/1` (`schema_mismatch`).
- `never_copy` paths, applied before open: `.sync`, sqlite, secret-shaped names, credentials, keys, cookies, tokens, `.env`.
- Symlinks, non-regular files, and paths that resolve outside the allowlisted root.
- Unlisted project ids and unlisted workspaces.
- Tool bodies, reasoning, binary bodies, and shared transcript URLs. Counts and safe pointers remain.
- Secret-shaped values, scrubbed before persistence.
- Another person's record: held and counted, without writing the text to status.
- A source over the ceiling, kept turn text over the normalized budget, or a line over the line limit. The previous good export stays. Nothing is truncated.
- A shorter later snapshot. Coverage and status record `stale_shorter_snapshot`.
- Reimport of content named by an invented suppression marker.
- Cloud inventory and cloud conversations. Those routes stay `cloud_route_unverified`. No API key is read.

## Size limits at revision 8bcc98812

The controlling spec sentence says 64 MiB source and 128 MiB normalized, with a separate line limit.

`core/memory_shelf/watchers.py` at this revision retired the 64 MiB `source_too_large` hold for session capture. The functions enforce:

- source ceiling `MOI_CAPTURE_SOURCE_CEILING_BYTES`, default **2 GiB** (`source_over_ceiling`)
- normalized kept text `MOI_CAPTURE_MAX_NORMALIZED_BYTES`, default **128 MiB** (`normalized_too_large`)
- line limit `MOI_CAPTURE_MAX_LINE_BYTES`, default **32 MiB**

This collector follows those functions. The 64 MiB figure remains only as the retired legacy constant.

## Chair decision, 30 December 2026

- Chair `Grok` stays the grok.com account export.
- Chair `Grok Build` and provider `grok-build` name this adapter.
- No chair named `Grok CLI`.
- Every export record carries that chair and provider. A record filed as `Grok` / `grok` is refused.

The watcher kind `grok-build` can read `records/<hash>/current.json`. The source name `minimoi-grok-build` runs only when configured, and still needs a dry run and `approve-source`. Live capture stays closed until that separate approval.

## What is deferred

- Live shelf ingestion, editions after an approved source, and `memory-watch` approval (C3, C4, C12).
- Consumer Grok Chat importer changes. This package does not import it (C19).
- Retrieval after an approved invented ingest (C20).
- Live read of `~/.grok`, real AgentStores, or the real Results tree.
- launchd, cron, Vault writes, and `~/minimoi-staging`.
- A live deletion path. Suppression in this build is invented and local to the export folder.

## Changes at pickup, 30 December 2026

- Speakers: a sixth value, `unverified`, for a user-role line whose author the source does not establish. `human` requires an explicit owner origin, a top-level line and an explicit dialogue session class.
- Session class: the source's own value or `unknown`. Never defaulted.
- Copied agent words: `agent_copy` and `copied_agent` both give `coordination` / `copied_agent_words`.
- Coverage: `owner_attribution_unverified` is listed when any turn is `unverified`.
- Holds: `unknown_format` for a transcript this contract cannot read. Counts only.
- Parser: one accepted basis for `human`; coverage must agree with the turns.
- Top level (second revision): decided per line. `top_level: false` or a parent turn on the line overrides the session class; a marker that is not a boolean gives `unverified`. Exported on every conversation turn as `top_level`.
- Parser and mapping (second revision): a `human` turn needs session class `dialogue`, native role `user`, `top_level` true and no forwarded flag, or the export is refused.
