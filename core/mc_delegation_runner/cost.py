"""Real budget binding for delegate CLIs (the runner refuses any actor without one).

Claude Code: ``--max-budget-usd`` is a client-estimated limit that can overshoot
and differ from invoiced cost. Legacy behavior below is NOT strict USD-cap qualification.
Codex: codex-cli 0.145 has no spend cap flag. It runs on Robert's ChatGPT plan, so he set its limit (26 Oct 2026:
"that's fine 30 minutes and we adjust if needed to be higher"): research only, read-only sandbox, and the job's own
deadline (30 min, set by the dispatcher relay and enforced by the runner), one job at a time (the runner is serial).
Codex builds are built but held (CodexPlanLimit's note, cross review of 10 Dec).
Grok: on the owner's plan, no dollar cap flag; the job deadline, --max-turns and the fence (GrokPlanLimit).
"""
from __future__ import annotations

import math
from pathlib import Path


class ClaudeBudget:
    """Legacy estimated CLI limit only; never qualifies strict task/day USD caps."""
    def apply(self, argv, env, cap_usd):
        if not argv or argv[0] != "claude" or "-p" not in argv:
            raise ValueError("not_a_claude_print_invocation")
        if isinstance(cap_usd, bool) or not isinstance(cap_usd, (int, float)) or not math.isfinite(cap_usd) or cap_usd <= 0:
            raise ValueError("cap_invalid")
        return [*argv, "--max-budget-usd", f"{cap_usd:.2f}"], dict(env)


class CodexPlanLimit:
    """No dollars to cap on a plan: admit only ``codex exec --sandbox read-only`` in exactly the shape commands.argv
    builds. The time cap is the job deadline, which the runner enforces for every actor.

    Codex builds (``--sandbox workspace-write``) are held (cross review, 10 Dec): Codex's own sandbox lets it read the
    owner's secret folders and write /tmp, so a build could copy a key into the checkout and the draft pull request.
    They are admitted once Codex runs under the same read rules as the other builders."""
    SHAPE = ["exec", "--sandbox", "read-only", "--cd", None, "--skip-git-repo-check", "--ephemeral",
             "--ignore-user-config", "--json", "--color", "never", None]

    def apply(self, argv, env, cap_usd):
        argv = list(argv)
        if len(argv) != len(self.SHAPE) + 1 or not (argv[0] == "codex" or str(argv[0]).endswith("/codex")):
            raise ValueError("not_a_read_only_codex_exec")
        if any(want is not None and got != want for got, want in zip(argv[1:], self.SHAPE)):
            raise ValueError("codex_sandbox_not_read_only")
        if str(argv[-1]).startswith("-") or str(argv[5]).startswith("-"):
            raise ValueError("not_a_read_only_codex_exec")
        return argv, dict(env)


class GrokPlanLimit:
    """Grok CLI on the owner's plan (his rule of 6 Nov: plan first, a capped API key after, never silent). Grok has no
    dollar cap, so the limits are the job deadline the runner enforces, --max-turns, and the fence. Admits only exactly
    the shape commands.grok_argv builds (an allowlist, cross review 10 Dec): Grok started through grok_fence.py with no
    fence option but the checkout and its temporary folder, in print mode, with a turn limit, its tools within the
    scope's, the MCP and web tools disallowed, and (for a build) every deny rule."""
    VALUED = ("-p", "--output-format", "--max-turns", "--permission-mode", "--tools", "--disallowed-tools", "--deny")
    BARE = ("--no-memory", "--no-subagents", "--disable-web-search")

    def apply(self, argv, env, cap_usd):
        from . import commands                                   # the same lists the runner builds from
        argv = list(argv)
        head = argv[:8]
        if (len(argv) < 10 or head[1:4] != ["-I", commands.GROK_FENCE, "--checkout"] or head[5] != "--tmp"
                or head[6] != str(commands.builder_tmp(head[4])) or head[7] != "--"):
            raise ValueError("grok_not_fenced")
        if not (argv[8] == commands.GROK_BINARY or str(argv[8]).endswith("/grok")):
            raise ValueError("not_a_grok_print_invocation")
        seen: dict[str, list[str]] = {}
        i = 9
        while i < len(argv):
            flag = argv[i]
            if flag in self.BARE and flag not in seen:
                seen[flag] = []
                i += 1
            elif flag in self.VALUED and i + 1 < len(argv) and (flag == "--deny" or flag not in seen):
                seen.setdefault(flag, []).append(argv[i + 1])
                i += 2
            else:
                raise ValueError("grok_flag_refused")
        if set(seen) - {"--deny"} != set(self.VALUED[:-1]) | set(self.BARE):
            raise ValueError("not_a_grok_print_invocation")
        scope = "build" if "run_terminal_cmd" in seen["--tools"][0].split(",") else "research"
        if (seen["--output-format"] != ["json"] or seen["--permission-mode"] != ["bypassPermissions"]
                or seen["--tools"] != [commands.GROK_TOOLS[scope]] or seen["--disallowed-tools"] != [commands.GROK_NEVER]
                or seen["--max-turns"] != [str(commands.GROK_TURNS[scope])]
                or sorted(seen.get("--deny", [])) != sorted(commands.GROK_DENIED if scope == "build" else ())):
            raise ValueError("grok_flag_refused")
        return argv, dict(env)


ENFORCERS = {"claude-code": ClaudeBudget(), "codex": CodexPlanLimit(), "grok": GrokPlanLimit()}


class FakeworkUnits:
    """fakework's cap (spec v0.5 §9.2): what remains of the item's one reservation, in the route's unit, passed as
    ``--cap``; fakework stops there (exit 65). Version 2 only. ``usd`` is the test API route's unit (``fakework.api``,
    T19e): the per-item cap of an API route (R6.7-f, §8.2), bound here as for every other unit, while the launch
    contract gives the route's key by reference to that one child."""
    UNITS = ("test_units", "usd")

    def apply(self, argv, env, cap, unit):
        bundle = len(argv) >= 5 and str(argv[3]).endswith("fakework.py") and argv[4] == "--program"
        pinned = len(argv) >= 2 and str(argv[0]).startswith("/") and argv[1] == "--program"      # a fakecli build
        if not (bundle or pinned):
            raise ValueError("not_a_fakework_invocation")
        if unit not in self.UNITS:
            raise ValueError("unit_unsupported")
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not math.isfinite(cap) or cap <= 0:
            raise ValueError("cap_invalid")
        return [*argv, "--cap", f"{cap:.4f}", "--unit", unit], dict(env)


# Version 2 binds the remainder of an item's one reservation, in its route's unit (§8.1 record 2): actor → adapter with
# ``apply(argv, env, cap, unit)``. Separate from ENFORCERS on purpose: the production runner advertises and binds
# exactly ENFORCERS, so it never offers to run fakework. The real CLIs join here only with their activation (R4.5-d): the
# launch contract (launch.py) is built for them, and their API routes stay unqualified until the key's reach is shown.
UNIT_ENFORCERS = {"fakework": FakeworkUnits()}


class ClaudeSubscriptionUnits:
    """Research-only exact argv; HostRuntime bounds elapsed minutes/deadline.
    It does not claim process containment, a subscription quota or an invoice cap.
    """
    def apply(self, argv, env, cap, unit):
        from pathlib import Path
        from .subscription import FLAGS, UNIT, MAX_MINUTES
        if (len(argv)<3 or not Path(argv[0]).is_absolute() or argv[1]!='-p'
                or tuple(argv[3:])!=FLAGS):
            raise ValueError('subscription_invocation_invalid')
        if unit!=UNIT or type(cap) not in (int,float) or not math.isfinite(cap) or not 0<cap<=MAX_MINUTES:
            raise ValueError('subscription_unit_or_limit_invalid')
        from .launch_env import denied
        if any(denied(name) for name in env if name not in ("HOME","PATH","TMPDIR")):
            raise ValueError('subscription_environment_invalid')
        return list(argv),dict(env)


UNIT_ENFORCERS['claude-code']=ClaudeSubscriptionUnits()
