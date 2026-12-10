# Three builders Master Craftsman can delegate to (INIT-0024, Mac runner), 9 Dec 2026

Status: v0, design only. Not built, not reviewed. Decision: the owner, 9 Dec ("needs to be all 3"; MC note
n-20261210T020353Z-e9f3e6).

## Today

```
 MC ──▶ dispatcher ──▶ Mac runner ──┬─▶ Claude Code   research + build   (budget cap, sandbox in PR 878)
                                    ├─▶ Codex         research only      (read-only sandbox, ChatGPT plan limit)
                                    └─▶ Grok CLI      not an agent here  (installed: ~/.grok/bin/grok 1.0.104)
```

- **Claude Code:** the only builder. Dollar cap per job (`ClaudeBudget`), checked test command, sandbox (PR 878).
- **Codex:** research only. `relay.py` `CODEX_SCOPES = ("research",)`, and `cost.CodexPlanLimit` admits only
  `codex exec --sandbox read-only`.
- **Grok CLI:** the owner starts it by hand today. The runner, dispatcher and relay do not know it.

## Goal

The owner (or MC on the owner's ask) picks the builder per job: Claude Code, Codex or Grok. Every builder ends the
same way: the runner's commit, its own test run and a draft PR the owner merges. Every builder works under the same
sandbox rules (`builder_tests_sandbox_2026-12-09.md`) and a cost limit the runner enforces.

## Codex builds

- `codex exec --sandbox workspace-write` (writes in the checkout only; Codex's sandbox has no network by default).
- Cost: Codex runs on the owner's ChatGPT plan, so there are no dollars to cap. The limit is the job deadline plus the
  plan's own limit, as for research. `CodexPlanLimit` admits `workspace-write` for build jobs only.
- Tests: Codex runs shell commands inside its own sandbox, so the checked test command can be named in its prompt. To
  check: whether the venv's Python can run inside Codex's sandbox, and where its temp files go.
- Places to change: `relay.py` (`CODEX_SCOPES`), `cost.py`, `commands.py`, and the readable answer (already handled).

## Grok CLI builds

- Headless: `grok -p <prompt> --output-format json --cwd <checkout> --permission-mode acceptEdits --allow ...
  --deny ... --sandbox <profile> --no-memory --no-subagents --disable-web-search --max-turns N`.
- Sandbox: Grok applies Seatbelt to the whole process. A custom profile `minimoi-builder` (extends `strict`: read and
  write in the checkout only, no child network) holds the same rules, plus `deny` for the secret folders.
- Two gaps to settle before trusting it:
  1. If the sandbox cannot be applied, Grok logs a warning and continues. The runner must check
     `~/.grok/sandbox-events.jsonl` (or a probe like `builder_pytest.py`'s) and fail the job otherwise.
  2. The README documents the child-process network block for Linux (seccomp). On macOS this must be tested.
- Grok reads Claude Code's files (`CLAUDE.md`, `~/.claude.json` MCP servers, `.mcp.json`). The runner must start it
  with none of the owner's MCP servers or hooks, like Codex's `--ignore-user-config`. To find: the flag or setting.
- Cost: no dollar-cap flag found. `grok usage` cannot show plan usage outside the app. Options: the plan's own limit
  plus the job deadline and `--max-turns` (like Codex), or a capped xAI API key per agent (the keys-per-agent rule).
  The owner chooses.
- Output: a new branch in `dispatcher_adapter.readable` for Grok's JSON result.
- Places to change: `envelope.ACTORS`, `host.TOOL_ACTORS` and its pin, `store.V2_ACTORS`, `relay.DELEGATE_AGENTS`
  and its display name, `cost.ENFORCERS`, `commands.argv`, `readable`. A new installer step for the runner.

## Steps, each waiting on the one before

1. The owner's choice of Grok's cost limit (plan limit + deadline + turns, or a capped API key).
2. Cross review of this note (Codex has quota again from 11 Dec 08:17 UTC).
3. Codex builds first (smaller: one scope and one cost rule), then Grok.
4. Each with tests, a staging runner install and one proof build (spend approval per proof).
5. Production's runner on the owner's yes, with a ticket.
