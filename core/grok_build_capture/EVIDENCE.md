# Grok Build collector · local evidence

Worktree: `/Users/vanstedum/Projects/personal-ai-agents/.worktrees/grok-build-vault-adapter`  
Branch: `cursor/grok-build-vault-adapter-427a`  
Base: `8bcc988124cf10bdd7bbb62d4c9c1e4b8bf028ec`

Controlling spec SHA-256: `559507247a39fc5724fd6141c6296f90bc21b9055c6a58253a64e20b19248bc3` (matched).  
Private draft SHA-256: `8c260863adc9f287299bc1045b2ca66fc490f6d59f96bdb54b66387418081b83` (matched). Section 2 used only as allowlist shape. No real home path, Project id, or export root is in the committed-style source.

Schema chosen: `minimoi.grok-build-record/1`.

## Commands

```
/Users/vanstedum/Projects/personal-ai-agents/venv/bin/python -m pytest tests/grok_build_capture -q --tb=short
```

Result after the last code fix by Grok Build: 30 passed. After Claude Code's pickup on 30 December (attribution, unknown-format hold): 61 passed. After the independent check's four follow-up findings: 76 passed.

```
/Users/vanstedum/Projects/personal-ai-agents/venv/bin/python -c "from core.memory_shelf.inbox import GROK_BACKEND, is_grok_zip; print(GROK_BACKEND, callable(is_grok_zip))"
```

Result: `prod-grok-backend.json True`

```
/Users/vanstedum/Projects/personal-ai-agents/venv/bin/python -m pytest tests/memory_shelf/test_grok_export.py::test_speaker_comes_from_the_closed_set_only tests/memory_shelf/test_grok_export.py::test_a_zip_with_neither_layout_is_unknown_schema -q --tb=short
```

Result: 19 passed.

## Size-limit finding

At `8bcc98812`, `watchers.py` still defines `DEFAULT_MAX_SOURCE_BYTES = 64 MiB`, and the module note says that hold is retired for session capture. Enforced defaults: 2 GiB source ceiling, 128 MiB normalized, 32 MiB line. The collector matches the functions, not the retired 64 MiB sentence.

## Acceptance

| Id | State |
|---|---|
| C1 | proved |
| C2 | proved |
| C3 | deferred (shelf ingest) |
| C4 | deferred (shelf ingest) |
| C5 | proved |
| C6 | proved on invented simulated-cloud files |
| C7 | proved |
| C8 | proved |
| C9 | reopened by the independent check of 29 December; fixed 30 December and proved from input through export (`tests/grok_build_capture/test_attribution.py`); awaiting the independent recheck |
| C10 | proved on the export; shelf edition deferred |
| C11 | proved |
| C12 | deferred (needs the watcher source); shown without ingest: the shelf has no source for this provider |
| C13 | deferred (needs ingest); shown without ingest: the provider is not in the retrieval table, so it would be held |
| C14 | proved as collector hold, not shelf index |
| C15 | proved on invented `stream_expired` |
| C16 | proved |
| C17 | proved |
| C18 | proved |
| C19 | proved as read-only importer import; adapter does not import it |
| C20 | deferred |
| C21 | proved |
| C22 | proved |
| C23 | proved with invented suppression |
| C24 | proved |
| C25 | proved with lowered test limits |

## Boundaries kept

Shared checkout, Planning Studio, `Results/first-read.md`, live `~/.grok`, real AgentStores, real Results, Vault, and `~/minimoi-staging` were not written. Nothing was committed or pushed.

## Limitations

The local transcript JSONL shape is the collector's invented contract. Live Grok Build transcript format was not opened. Cloud routes stay gaps. Task capture in this build uses invented snapshot files only.

## Pickup by Claude Code, 30 December 2026

The owner reassigned implementation and integration to Claude Code. Nothing was committed, pushed, installed or ingested; no live transcript, credential or Vault was touched.

**C9, attribution.** Before: a user-role line with a missing or blank origin became `human`, and a session with no class was read as a dialogue, which made its lines top level. Now `human` needs three explicit facts from the source: an owner origin, a top-level line, and a session class of dialogue. No default stands in for any of them.

- A user-role line that lacks one is kept as speaker `unverified`, with the reason as its basis (`user_role_origin_missing`, `user_role_origin_blank`, `user_role_origin_not_owner`, `user_role_session_class_missing`). It is not an owner turn and does not clear `verbatim_owner_messages`. The record's coverage also lists `owner_attribution_unverified`.
- A missing session class is exported as `unknown`, never `dialogue`.
- `agent_copy` and `copied_agent` are one thing: another agent's words placed in the chat. Both are `coordination` with basis `copied_agent_words`. Before, one was a system notice and the other this chat's assistant.
- A line that opens as an injected notice keeps basis `injected_notice` even when its origin says owner.
- The format-only parser accepts `human` with one basis only (`local_top_level_user_line`); the earlier prefix test let any basis beginning with "owner" through. It also refuses an export that has no owner turn yet does not list the owner's messages as missing, or that has an unverified turn it does not name.

**Unknown formats.** A transcript with no session head row and no session metadata, or with rows of which none reads as a turn, is held under `unknown_format` with counts only, and nothing of it is exported. The real Grok Build transcript format remains unverified; the origin and session-class fields are this collector's invented contract, so on real files the expected result today is a hold.

**Not done at that revision.** The watcher source, approval fingerprint, provider and normalizer entries, chair, scrub, editions and ledger (C3, C4, C10 shelf side, C12, C13, C20) needed ingest and stayed deferred. The chair was still the owner's decision.

## Chair and staging slice, 30 December 2026

The chair decision is applied: keep `Grok` for Grok Chat, add `Grok Build` and provider `grok-build`, and do not add `Grok CLI`. Exports carry that chair and provider. The collector also writes one project record from the allowlisted project id. The shelf parser can read those exports. Live capture, source approval, ingest and Vault writes stay closed.

## Second revision, 30 December 2026 (after the independent check of 00:07 Central)

All four findings reproduced and fixed; each has a regression test in `tests/grok_build_capture/test_attribution.py`.

- **A line that says it is not top level.** Top level is now a fact about the line as well as the session. The session class says whether a top-level line is possible; a line with `top_level: false` or a parent turn is believed and is not the owner's. A marker that is not a plain true or false gives `unverified` / `user_role_top_level_unclear`. Local and simulated-cloud collection share this code. Each exported turn carries `top_level`.
- **Contradictory human claims in an export.** The parser refuses a `human` turn unless the record's session class is `dialogue`, the turn's native role is `user`, its `top_level` is true and it is not forwarded. The turn mapping runs the same check first, so a contradictory export is never mapped. A valid owner line still passes both.

## Third revision, 30 December 2026 (independent recheck of 05:09 Central)

- **A source row already marked forwarded.** The collector dropped the mark and, with an owner origin, emitted human. Now any forwarded mark other than a plain false makes a user line forwarded (never human), and the mark is kept on the exported turn for any role. Six regression tests at the end of `test_attribution.py`.
