# Three builders Master Craftsman can delegate to (INIT-0024, Mac runner), 9 Dec 2026

Status: v0.1, design only. Not built. First cross review: Grok (below). Decision: the owner, 9 Dec ("needs to be all 3"; MC note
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

## Probe on the Mac (10 Dec, Grok 1.0.104, headless, profile extends "strict", restrict_network = true)

- Reading `~/.ssh` was refused: the deny list works.
- `curl https://example.com` from Grok's shell tool succeeded: no network block for child processes on macOS.
- A write outside the working folder under `/tmp` succeeded: `strict` allows `/tmp`.
- `grok inspect` showed it loads the owner's aws-mcp server (from `~/.claude.json`) and the owner's skills.
- The owner's decision after this (10 Dec): Grok must run tests on its own work, so a version that leaves testing to
  the runner is refused.

## Cross review 1 (10 Dec): Grok, against its own user guide (read-only run, no shell, no web)

Verdict in short: macOS child-network blocking is a no-op (`18-sandbox.md`), so Grok's own sandbox cannot meet the
no-network rule; MiniMoi must fence it. Its answers, kept as written:

I'll verify each claim against the Grok CLI user guide in this folder, starting with the sandbox, permissions, and headless-run sections.

**1. No macOS child-network block.** `restrict_network` and the built-in “Blocked” profiles are a no-op on macOS. The guide lists no env var, `config.toml` key, or daemon option that changes that. Grok’s own HTTP (API, `web_search`, `web_fetch`) stays open on every OS.

Evidence: `18-sandbox.md`: “Child-network blocking is enforced on **Linux only** (via seccomp). On macOS it is a no-op.” And: “On macOS, network blocking is a no-op. Built-in tools that make HTTP requests in-process … are never affected.” Your `curl` result matches this. Confidence: high.

**2. You cannot subtract `/tmp` from `strict`.** There is no field that removes a base write grant. `workspace_write` only toggles the working directory, and if that directory sits inside a path the base already writes (a checkout under `/tmp`), Grok refuses to start. `strict` writes CWD + `~/.grok/sessions` + `/tmp` + `/var/tmp` (daemon also `~/.grok/daemon/run/<profile>`).

A per-job temp dir is `extends = "minimal"` (no CWD write, no temp write), then `workspace_write = true` and `read_write = ["<job-temp>"]`. Grants are literal directories. On macOS, shell commands read only the granted paths until you add `read_only` (the guide’s example is `/bin`, `/usr`, `/System`, and often `/private/tmp` plus `/private/var/folders`). A grant the kernel rejects is skipped with a warning and Grok still starts. If `~/.grok/sandbox.toml` and the project file define the same name differently, the user file wins.

Evidence: `18-sandbox.md` profile table, `minimal` paragraph, and the `workspace_write` / `read_write` notes. Confidence: high.

**3. No single flag drops the owner’s MCP, skills, plugins, Claude config, and hooks.** What does work without editing the owner’s files:

- `GROK_HOME` replaces `~/.grok` (config, user skills, user plugins, hooks, memory, sessions). `05-configuration.md`: “`GROK_HOME` | Override config directory (default: `~/.grok`).”
- `--no-memory` or `GROK_MEMORY=0` turns memory off for the process (`13-memory.md`).
- Claude/Cursor scans default on. Turn them off with `GROK_CLAUDE_MCPS_ENABLED`, `GROK_CLAUDE_SKILLS_ENABLED`, `GROK_CLAUDE_HOOKS_ENABLED`, `GROK_CLAUDE_AGENTS_ENABLED`, `GROK_CLAUDE_RULES_ENABLED`, and the `GROK_CURSOR_*` twins. Resolution: env > `config.toml` > on (`05-configuration.md`). That is why `~/.claude.json` still supplied `aws-mcp`.
- Do not pass `--trust`. Project MCP, project skills, and project hooks stay unloaded. A headless run still treats the folder as trusted for **your** hooks (`10-hooks.md`).
- `GROK_CONFIG` cannot do this. Its allowlist is models, features, a narrowed toolset, and `shell_environment_policy`; other tables are dropped (`05-configuration.md`).

Still loaded: `~/.agents` skills (no compat switch), Claude plugins under `~/.claude/plugins/` (the skills chapter does not tie that scan to `GROK_CLAUDE_SKILLS_ENABLED`), bundled skills, and `/etc/grok` managed hooks. There is no env var that disables every plugin.

`--disallowed-tools search_tool,use_tool` removes those tools from the offered set when the names match. It does not stop servers. `14-headless-mode.md`: “MCP meta-tools remain available unless denied,” and “`--disallowed-tools` wins.” The same chapter: `streaming-messages-json` `init.mcp_servers` lists “the configured MCP servers the session starts,” with `status: pending`, and “init does not wait.” On the daemon route the MCP tools are `CallMcpTool`, `GetMcpTools`, `FetchMcpResource`, and `ListMcpResources`. An unknown name “removes nothing, and `grok -p` prints a warning.” Workflow cells call MCP unless `CallMcpTool` is disallowed (`04-slash-commands.md`). Deny those four as well, and set `GROK_WORKFLOWS=0`. Confidence: high on discovery and startup; medium that `search_tool` is a no-op name on the daemon route.

**4. Do not use `bypassPermissions`.** That runs tools without a prompt; deny rules are not an allowlist (`22-permissions-and-safety.md`: “you cannot combine these `allow` rules with a catch-all `deny` on `bash`”). `acceptEdits` only auto-approves edits in the working folder, and only for `grok --permission-mode acceptEdits agent stdio` / `acp` on the daemon route. The native route refuses it. The headless chapter does not say `grok -p` applies it.

The documented deny-by-default is `permissions.defaultMode: "dontAsk"` plus narrow allows, in `.claude/settings.json` or the native `[permission]` lists. `[ui] permission_mode` does not include `dontAsk` (`26-config-reference.md`). Project settings apply only after `--trust`, which also loads project MCP, skills, and hooks. A headless call that still needs approval is refused and the exit code stays `0` (`14-headless-mode.md`).

`dontAsk` already runs read-only tools and read-only shell (`cat`, `ls`, `git status` / `diff` / `log` / `show`, and on the daemon route `find`, `stat`, …) with no allow rule. `git add`, `node`, and a venv `python` are not on that list. Allow the exact prefixes, for example `Bash(<venv>/python -I -B core/mc_delegation_runner/builder_pytest.py *)`, `Bash(git add *)`, `Bash(git status)`, `Bash(node --check *)`, plus `Edit(./**)` for checkout edits. `*` crosses spaces, so `Bash(git *)` also allows `git push`, and `Bash(node *)` also allows `node -e`. Prefixes have no word boundary. `env` and `timeout` are peeled before matching. A fresh `GROK_HOME` avoids the owner’s remembered allows in `permission.toml`.

Conflict: `10-hooks.md` says hook payloads emit only `default`, `auto`, `plan`, or `bypassPermissions`, and “Claude's `acceptEdits`/`dontAsk` have no grok equivalent.” I cannot confirm from the guide that a headless run actually enters `dontAsk`. A `PreToolUse` hook under the fresh `GROK_HOME` runs without `--trust`; set `failClosed`, because hooks fail open. Confidence: high on the rule semantics; medium that `dontAsk` is live.

**5. A built-in profile that fails to apply is not fatal.** Stderr gets `warning: sandbox could not be applied: <reason>`, and Grok continues. No flag makes that fatal, and no non-zero exit is documented. A requested **custom** profile that cannot be applied refuses to start (unknown name, unreadable/malformed `sandbox.toml`, or on Linux missing `bubblewrap` for a non-empty `deny`).

`sandbox-events.jsonl` under `~/.grok/sessions`: `"enforced": true` means the kernel rules were applied; on macOS `"inherited": true` means this process applied nothing itself. The guide gives no other fields. `summary.json` “records the outcome,” but the sessions chapter does not name those keys. Sandbox OpenTelemetry is “Only the TUI on the daemon route”; headless sends none (`24-monitoring-usage.md`). Treat the warning, a missing `"enforced": true`, or `"inherited": true` as not enforced. Confidence: high.

**6. Turn cap: `--max-turns <N>` (headless only).** There is no USD cap. “The schema's `error_max_budget_usd` subtype is never emitted, because grok has no budget feature.” Hitting the turn limit is an error result (`error_max_turns` on `streaming-messages-json`; `stream-json` writes no `result` and exits non-zero).

`total_cost_usd` is present only when the server reported a complete cost. “Absence means unreported or incomplete, never free. Cost is stamped for API-key traffic today; pool/OAuth paths often omit it.” A plan login is OAuth, so the field is often missing. When present, ticks “match the server's usage export exactly.” The guide never calls it an estimate, and it never says a plan login is billed that amount. Headless retries a failed model call up to 15 times. Confidence: high.

**7. Other gaps.**

- `strict` still reads CWD, “essential system paths,” and `~/.grok`. A shell can read `auth.json` there. Denying that file is read-deny for the whole process; the guide does not say Grok can still reach the API afterward. A private `GROK_HOME` is readable by every child.
- Default `[shell_environment_policy]` leaves the environment untouched, so children see `XAI_API_KEY`. Stdio MCP servers, hooks, and language servers get Grok’s whole environment anyway (`18-sandbox.md`).
- On macOS, Seatbelt cannot narrow an already-sandboxed process’s children, so under `workspace` / `read-only` shell commands can write all of `~/.grok` (`18-sandbox.md`). With working network and a writable `/tmp`, a child can copy data out. That matches your probe.
- `dontAsk` still allows `cat` and `web_search` unless you remove or deny them. A refused headless approval exits `0`.
- `strict` will not see a venv, Homebrew (`/opt/homebrew`), or `~/.gitconfig` outside its read set. `git add` can run repo hooks. User and project `sandbox.toml` disagreeing silently uses the user profile.

Confidence: high on the quotes; medium on the Seatbelt sentence applying only to profiles that already grant all of `~/.grok`.
