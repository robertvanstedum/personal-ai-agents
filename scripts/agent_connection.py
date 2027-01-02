#!/usr/bin/env python3
"""Operator entry point for the connection manager. Nothing in the repository installs, schedules or starts it.

  agent_connection.py --root R --agent claude-code --provider claude-stream --session-id <uuid> --claude-bin /abs/claude --cwd /abs/dir --allowed-tools "Read,Bash(...)" --print-argv
  agent_connection.py --root R --agent codex       --provider codex-app-server --codex-bin /abs/codex --cwd /abs/dir [--thread-id ID | --create] --print-argv
        print the exact command the provider would run, and exit. Start nothing.
  ... run                 watch the ledger and probe the session. NEVER starts a session.
  ... run --start         also start the explicitly identified persistent session, and RESTART it if it dies (resuming the same saved session, with bounded backoff).
  ... print-launchd       print a launchd plist for ``run --start`` (for review; nothing is installed)
  ... cut --thread T-xxxxxxxx [--work] [--reason WORDS] [--by operator|owner|mc]
        close that work thread's saved session: the running manager does it when the agent is free, and the thread's next request starts a new one.
  ... retire-standing | restore-standing
        put the one standing session's record away, or put the newest one back. Only while the connection is not running. Nothing is deleted.

``--thread-sessions`` (specs/mm13-path2.md section 6): each work thread gets its own saved session, in a process that runs only while a request is served. Without
--session-id / --thread-id (or with the standing session retired) the connection has no standing session at all, and a request that names no thread gets a
session of its own that is not kept. Work requests, which may change files, are turned away unless MINIMOI_THREAD_WORK=1 is in this process's own environment (its
launch file) and --work-root, --work-repo, --work-base and --work-requests are given (specs/mm13-path2.md section 8): that is
the owner's decision, and nothing in the repository gives them.

Every start goes through the launch contract (host runtime spec v0.5 R6.7-d; core/mc_delegation_runner/launch.py and launch_policy.json): the binary must
match its pin (``--claude-bin-sha256`` / ``--codex-bin-sha256``: the SHA-256 of the exact file named by --claude-bin / --codex-bin), the plan sign-in must be
present, and no key setting may sit in the user or project configuration. A failed check refuses the start before any spawn and names the check (never a
value). The first start and every restart are treated alike: the refusal is written to status.json (``last_restart_error``, ``restart_attempts``) and the start
is retried on the restart backoff (1, 2, 5 ... 300 s). Three pin refusals hold launch for operator review while health reporting continues. The manager keeps running, so launchd never restarts it in a loop. ``print-launchd`` runs the same full
check now (pin, sign-in, key settings) and refuses, naming why, to print a plist whose every start would be refused. A check that passes at print time can
still fail later (an updated binary, a sign-out): that is what status.json is for. Updating the CLI is a configuration change: a new path and its digest, then
a reinstall.

The ledger root, helper and interpreter are absolute and bound into every command the session is given; there is no default ledger. A first session is created only with an explicit
--session-id (Claude) or --create (Codex); every later start RESUMES the recorded one. Zero model calls while the queue is empty. SIGTERM/Ctrl-C stop the manager and close the
session's stdin; the saved session (its history) stays."""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import uuid
from pathlib import Path
import xml.sax.saxutils as xml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.agent_requests.claude_stream import ClaudeStreamProvider, LaunchRefused, helper_selector  # noqa: E402
from core.agent_requests.codex_app_server import CodexAppServerProvider  # noqa: E402
from core.agent_requests.grok_build_session import GrokBuildSessionProvider  # noqa: E402
from core.agent_requests import ledger as L, thread_sessions as T  # noqa: E402
from core.agent_requests.work_trees import WorkTrees, claude_launch  # noqa: E402
from core.mc_delegation_runner.commands import builder_tmp  # noqa: E402
from core.agent_requests.connection import (DEFAULT_HELPER, RESTART_BACKOFF_S, ConnectionManager, IdentityMismatch, LeaseHeld, StateUnreadable,  # noqa: E402
                                            read_identity, run_forever)

LAUNCH_LABEL = {"claude-code": "ai.minimoi.connection.claude-code", "codex": "ai.minimoi.connection.codex",
                "grok-build": "ai.minimoi.connection.grok-build"}


def build_parser() -> argparse.ArgumentParser:
    """The command line. Options are written in full: a shortened one is refused, never guessed at. The subcommands' own options may still be shortened."""
    # Before Python 3.12 this parser also checks a subcommand's options against its own shortened ones, so `cut --thread` was refused as "ambiguous"
    # (--thread-id, --thread-sessions), and `cut --work` likewise (the --work-... options). Without allow_abbrev=False both break again there.
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    p.add_argument("--root", required=True, help="the ledger folder (absolute); a managed session never falls back to a default ledger")
    p.add_argument("--agent", required=True, choices=["claude-code", "codex", "grok-build"])
    p.add_argument("--provider", required=True, choices=["claude-stream", "codex-app-server", "grok-build-session"])
    p.add_argument("--cwd", required=True)
    p.add_argument("--relay-manifest", help="Only accept owner MC requests acknowledged by this relay")
    p.add_argument("--hold-id", action="append", default=[], help="Keep an earlier request queued")
    p.add_argument("--session-id", help="Claude: the UUID of the persistent session (created the first time, resumed after)")
    p.add_argument("--claude-bin")
    p.add_argument("--claude-bin-sha256", help="the pinned SHA-256 of --claude-bin (launch contract); a start without it, or with another digest, is refused")
    p.add_argument("--allowed-tools", default="Read", help="comma-separated tool names; the ledger helper is added automatically as one exact Bash selector, and no other Bash permission is accepted")
    p.add_argument("--permission-mode", default="default")
    p.add_argument("--max-budget-usd", type=float, default=5.0, help="the Claude process cap when no limits folder is given")
    p.add_argument("--limits-dir", help="the limits registry folder (absolute): the session cap and the daily ceiling are read from it (#296); a changed cap applies at the next restart")
    p.add_argument("--codex-bin")
    p.add_argument("--codex-bin-sha256", help="the pinned SHA-256 of --codex-bin (launch contract); a start without it, or with another digest, is refused")
    p.add_argument("--grok-build-bin", help="absolute path of the Grok Build program chosen for this seat; not /usr/local/bin/grok-build and not the work-thread CLI")
    p.add_argument("--grok-build-bin-sha256", help="the pinned SHA-256 of --grok-build-bin")
    p.add_argument("--thread-id", help="Codex: the stored thread id (omit on a later run to use the recorded one)")
    p.add_argument("--create", action="store_true", help="Codex: create the first thread (refused when one is already recorded)")
    p.add_argument("--approval-policy", default="on-request")
    p.add_argument("--sandbox", default="workspace-write")
    p.add_argument("--writable-root", action="append", default=[], help="Codex: an extra exact folder the session may write (the ledger is always included)")
    p.add_argument("--request-timeout", type=float, default=30.0)
    p.add_argument("--adopt-identity", action="store_true")
    p.add_argument("--census-dir", help="the host runtime's census folder (absolute; spec v0.5 §6.6): each start writes the session's root row there")
    p.add_argument("--no-telegram-backstop", action="store_true", help="#784: do not send a failure Master Craftsman has not acknowledged within "
                   "5 minutes to Telegram (it is still recorded in connection/<agent>/alerts.jsonl)")
    p.add_argument("--thread-sessions", action="store_true", help="one saved session for each work thread, and no process between requests")
    p.add_argument("--max-session-turns", type=int, default=T.MAX_TURNS, help="a thread's session is closed after this many turns")
    p.add_argument("--max-session-bytes", type=int, default=T.MAX_BYTES, help="or when its saved history is this large")
    p.add_argument("--turn-timeout", type=float, default=T.TURN_TIMEOUT_S, help="seconds before a thread session's turn is stopped")
    p.add_argument("--anchor-page", help="absolute path of the page a new thread session reads first; without it, it is told that none is configured")
    p.add_argument("--work-root", help="folder for the worktrees of work sessions; the four --work options go together, and count only with MINIMOI_THREAD_WORK=1")
    p.add_argument("--work-repo", help="the checkout they are cloned from (only read)")
    p.add_argument("--work-base", help="the revision new branches start from, such as origin/main")
    p.add_argument("--work-requests", help="relayed.json of the one sync whose requests may be work")
    p.add_argument("--review-checkout", help="Grok Build: a checkout of the public code repository (only read). With --review-scratch it switches on review "
                   "requests: each gets one fresh read-only run on an export of its commit (specs/grok-review-route.md). Without both, a review is turned away")
    p.add_argument("--review-scratch", help="an absolute folder for the exports, outside the ledger and the checkout; emptied at start and after each run")
    p.add_argument("--review-limits", help="a JSON file with other values for grok_review.ReviewLimits; without it the proposed defaults apply")
    p.add_argument("--print-argv", action="store_true")
    p.add_argument("--interval", type=float, default=1.0)
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--start", action="store_true")
    sub.add_parser("print-launchd")
    v = sub.add_parser("resolve-usage-hold", help="lift a standing unknown-usage hold, on the record (say what was reconciled)")
    v.add_argument("--note", required=True)
    c = sub.add_parser("cut", help="close one work thread's saved session; its next request starts a new one")
    c.add_argument("--thread", required=True)
    c.add_argument("--work", action="store_true", help="the thread's work session, not the one that answers")
    c.add_argument("--reason", default="superseded")
    c.add_argument("--by", choices=["operator", "owner", "mc"], default="operator")
    sub.add_parser("retire-standing", help="put the standing session's record away (nothing is deleted)")
    sub.add_parser("restore-standing", help="put the newest retired one back")
    return p


def session_maker(a):
    """What thread_sessions.ThreadSessions starts sessions with: this command's own binary, pin, tools, sandbox and limits, for a session, folder and thread of
    its choosing, each in its own process group."""
    root = os.path.abspath(a.root)

    def claude(*, session_id, cwd, thread):
        selector = helper_selector(sys.executable, DEFAULT_HELPER, root)
        limits = getattr(a, "limits_obj", None)
        return ClaudeStreamProvider(claude_bin=a.claude_bin, session_id=session_id or str(uuid.uuid4()), cwd=cwd,
                                    allowed_tools=[t for t in a.allowed_tools.split(",") if t] + [selector], helper_bash=selector, permission_mode=a.permission_mode,
                                    max_budget_usd=(lambda: limits.value("claude.session_cap_usd")) if limits is not None else a.max_budget_usd,
                                    display_name=f"claude-code {thread or 'one request'}", ledger_root=root, binary_sha256=a.claude_bin_sha256, thread=thread, own_group=True)

    def codex(*, session_id, cwd, thread):
        return CodexAppServerProvider(codex_bin=a.codex_bin, cwd=cwd, ledger_root=root, thread_id=session_id, approval_policy=a.approval_policy, sandbox=a.sandbox,
                                      writable_roots=a.writable_root, request_timeout=a.request_timeout, binary_sha256=a.codex_bin_sha256, thread=thread, own_group=True)
    if a.provider == "claude-stream":
        if a.agent != "claude-code" or not a.claude_bin:
            raise ValueError("claude-stream needs --agent claude-code and --claude-bin")
        return claude
    if a.provider == "grok-build-session":
        if a.agent != "grok-build" or not a.grok_build_bin:
            raise ValueError("grok-build-session needs --agent grok-build and --grok-build-bin")
        def grok_build(*, session_id, cwd, thread):
            return GrokBuildSessionProvider(grok_build_bin=a.grok_build_bin, cwd=cwd, ledger_root=root,
                                            session_id=session_id, binary_sha256=a.grok_build_bin_sha256)
        return grok_build
    if a.agent != "codex" or not a.codex_bin:
        raise ValueError("codex-app-server needs --agent codex and --codex-bin")
    return codex


def work_maker(a, trees):
    """What starts a session that may change files: only its own worktree, no network, no git data, and none of the standing options that widen a session
    (--allowed-tools, --permission-mode, --sandbox, --writable-root are not used here)."""
    root = os.path.abspath(a.root)
    ask = session_maker(a)

    def claude(*, session_id, cwd, thread):
        selector, held = helper_selector(sys.executable, DEFAULT_HELPER, root), claude_launch(cwd, trees.repo, root)
        limits = getattr(a, "limits_obj", None)
        return ClaudeStreamProvider(claude_bin=a.claude_bin, session_id=session_id or str(uuid.uuid4()), cwd=cwd, allowed_tools=[selector, *held["bash"]], helper_bash=selector,
                                    permission_mode="acceptEdits", work=held,
                                    max_budget_usd=(lambda: limits.value("claude.session_cap_usd")) if limits is not None else a.max_budget_usd,
                                    display_name=f"claude-code work {thread}", ledger_root=root, binary_sha256=a.claude_bin_sha256, thread=thread, own_group=True)

    def codex(*, session_id, cwd, thread):
        return CodexAppServerProvider(codex_bin=a.codex_bin, cwd=cwd, ledger_root=root, thread_id=session_id, approval_policy="on-request", sandbox="workspace-write",
                                      writable_roots=[str(builder_tmp(Path(cwd)))], request_timeout=a.request_timeout, binary_sha256=a.codex_bin_sha256, thread=thread, own_group=True)
    return claude if ask.__name__ == "claude" else codex


def build_threads(a, identity: dict):
    """(the thread sessions, or None without --thread-sessions; whether the connection has no standing session)."""
    given = a.session_id if a.provider in ("claude-stream", "grok-build-session") else (a.thread_id or a.create or identity.get("session_id") not in (None, L.ON_DEMAND))
    work = (a.work_root, a.work_repo, a.work_base, a.work_requests)
    if not a.thread_sessions:
        if any(work) or L.work_on():
            raise ValueError("work requests go with --thread-sessions")
        if identity.get("session_id") == L.ON_DEMAND:
            raise ValueError("the standing session was retired: run restore-standing first, or keep --thread-sessions")
        return None, False
    if given and identity.get("session_id") == L.ON_DEMAND:
        raise ValueError("the standing session was retired: leave --session-id / --thread-id out, or run restore-standing first")
    if (any(work) or L.work_on()) and not all(work):
        raise ValueError("work needs --work-root, --work-repo, --work-base and --work-requests together")
    trees = WorkTrees(*work) if L.work_on() else None             # the switch: without it the options alone do nothing
    ledger = os.path.realpath(a.root)
    if trees and (trees.root == ledger or trees.root.startswith(ledger + os.sep) or ledger.startswith(trees.root + os.sep)):
        raise ValueError("the work root must be outside the ledger")
    return T.ThreadSessions(session_maker(a), workspace=a.cwd, work=trees, make_work=work_maker(a, trees) if trees else None, on_demand=not given,
                            max_turns=a.max_session_turns, max_bytes=a.max_session_bytes, turn_timeout_s=a.turn_timeout, anchor=a.anchor_page), not given


def build_reviews(a):
    """The review runs of this connection, or None when the two review options are not given. ValueError when they are given for another agent, or half."""
    if not (a.review_checkout or a.review_scratch or a.review_limits):
        return None
    if a.provider != "grok-build-session" or not (a.review_checkout and a.review_scratch) or not a.grok_build_bin_sha256:
        raise ValueError("reviews go with the grok-build-session provider, its pinned program, --review-checkout and --review-scratch together")
    from core.agent_requests.grok_review import GrokReviews, ReviewLimits
    return GrokReviews(cli=a.grok_build_bin, binary_sha256=a.grok_build_bin_sha256, checkout=a.review_checkout, scratch=a.review_scratch,
                       limits=ReviewLimits.from_file(a.review_limits))


def build_provider(a, identity: dict):
    root = os.path.abspath(a.root)
    created = bool(identity.get("created"))
    if a.provider == "grok-build-session":
        if a.agent != "grok-build" or not a.session_id or not a.grok_build_bin:
            raise ValueError("grok-build-session needs --agent grok-build, --session-id and --grok-build-bin")
        return GrokBuildSessionProvider(grok_build_bin=a.grok_build_bin, cwd=a.cwd, ledger_root=root,
                                        session_id=a.session_id, binary_sha256=a.grok_build_bin_sha256)
    if a.provider == "claude-stream":
        if a.agent != "claude-code" or not a.session_id or not a.claude_bin:
            raise ValueError("claude-stream needs --agent claude-code, --session-id and --claude-bin")
        selector = helper_selector(sys.executable, DEFAULT_HELPER, root)
        limits = getattr(a, "limits_obj", None)
        cap = (lambda: limits.value("claude.session_cap_usd")) if limits is not None else a.max_budget_usd
        return ClaudeStreamProvider(claude_bin=a.claude_bin, session_id=a.session_id, cwd=a.cwd, allowed_tools=[t for t in a.allowed_tools.split(",") if t] + [selector],
                                    helper_bash=selector,
                                    permission_mode=a.permission_mode, max_budget_usd=cap, resume=created, display_name="claude-code (persistent)", ledger_root=root,
                                    binary_sha256=a.claude_bin_sha256)
    if a.agent != "codex" or not a.codex_bin:
        raise ValueError("codex-app-server needs --agent codex and --codex-bin")
    thread = a.thread_id or identity.get("session_id")
    if a.create and identity.get("session_id"):
        raise ValueError("a Codex thread is already recorded; creating a second first-session is refused (omit --create to resume it)")
    if not thread and not a.create:
        raise ValueError("no Codex thread is recorded: give --thread-id, or --create the first one explicitly")
    return CodexAppServerProvider(codex_bin=a.codex_bin, cwd=a.cwd, ledger_root=root, thread_id=thread, approval_policy=a.approval_policy, sandbox=a.sandbox,
                                  writable_roots=a.writable_root, request_timeout=a.request_timeout, binary_sha256=a.codex_bin_sha256)


def check_start(a, provider) -> None:
    """The plist's ``run --start`` must be able to start: the whole pre-start check of the launch contract, now (the pin, the plan sign-in and the key settings,
    from the same environment the start builds). A refusal names the check, never a value."""
    binary, flag = ((a.claude_bin, "--claude-bin-sha256") if a.provider == "claude-stream"
                    else (a.grok_build_bin, "--grok-build-bin-sha256") if a.provider == "grok-build-session"
                    else (a.codex_bin, "--codex-bin-sha256"))
    try:
        provider.launch_record(provider.child_env())
    except ValueError as exc:                                  # launch.LaunchRefused, or the policy refusing an environment name
        hint = f"; give {flag} with the SHA-256 of {binary}" if getattr(exc, "code", None) == "binary_unpinned" else ""
        raise ValueError(f"{exc}{hint}; a plist whose every start would be refused is not printed") from None


def launchd_plist(a, script: str, identity: dict) -> str:
    if a.provider == "codex-app-server" and not identity.get("session_id") and not a.thread_sessions:
        raise ValueError("no Codex thread is recorded yet: create it once with `run --start --create`, then print the resume-only plist")
    args = [sys.executable, script] + [x for x in sys.argv[1:] if x not in ("print-launchd", "--print-argv", "--create")] + ["run", "--start"]   # resume-only: a restart must never create a first session
    log = os.path.join(os.path.abspath(a.root), "connection", a.agent, "manager.log")
    items = "\n".join(f"    <string>{xml.escape(x)}</string>" for x in args)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LAUNCH_LABEL[a.agent]}</string>
  <key>ProgramArguments</key><array>
{items}
  </array>
  <key>WorkingDirectory</key><string>{xml.escape(os.path.abspath(a.cwd))}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>{xml.escape(log)}</string>
  <key>StandardErrorPath</key><string>{xml.escape(log)}</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin</string>
    <key>MINIMOI_AGENT_REQUESTS_DIR</key><string>{xml.escape(os.path.abspath(a.root))}</string>
  </dict>
</dict></plist>
"""


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    root = os.path.abspath(a.root)
    a.limits_obj = None
    if a.cmd == "resolve-usage-hold":
        from core.agent_requests.connection import resolve_usage_hold
        try:
            lifted = resolve_usage_hold(root, a.agent, a.note)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        print("hold lifted and recorded" if lifted else "no hold was standing")
        return 0
    if a.cmd in ("cut", "retire-standing", "restore-standing"):
        try:
            if a.cmd == "cut":
                done = T.request_cut(root, a.agent, a.thread, reason=a.reason, by=a.by, work=a.work)
                print("asked: the connection closes it when the agent is free" if done else "that thread has no saved session here; nothing to close")
            else:
                print((T.retire_standing if a.cmd == "retire-standing" else T.restore_standing)(root, a.agent))
        except (ValueError, OSError, StateUnreadable) as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        return 0
    if a.limits_dir:
        if not os.path.isabs(a.limits_dir):
            print("refused: --limits-dir must be an absolute path", file=sys.stderr)
            return 2
        from core.limits import Limits
        a.limits_obj = Limits(a.limits_dir)
    try:
        identity = read_identity(root, a.agent)
        threads, on_demand = build_threads(a, identity)
        provider = T.OnDemand(threads.template) if on_demand else build_provider(a, identity)
        reviews = build_reviews(a)
    except (ValueError, OSError, StateUnreadable) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if a.create and not (a.cmd == "run" and a.start):
        print("refused: --create only applies to `run --start`; nothing is created otherwise", file=sys.stderr)
        return 2
    if a.print_argv or a.cmd is None:
        print(json.dumps(provider.argv()))
        return 0
    if a.cmd == "print-launchd":
        try:
            text = launchd_plist(a, os.path.abspath(__file__), identity)
            check_start(a, provider)
            print(text)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        return 0
    if threads is not None and not a.start:
        print("refused: thread sessions are started by `run --start` only", file=sys.stderr)
        return 2
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    manager = None
    try:
        if on_demand:
            session_id = L.ON_DEMAND
        elif a.provider == "codex-app-server" and not provider.thread_id:           # the first thread: explicit --create only
            provider.start(create=True)
            session_id = provider.thread_id
        else:
            session_id = a.session_id if a.provider in ("claude-stream", "grok-build-session") else provider.thread_id
        # Failures are recorded in connection/<agent>/alerts.jsonl. Master Craftsman reads them first and tells the owner; one it has not acknowledged
        # within 5 minutes goes to Telegram, the backstop (owner, 4 Dec 2026). --no-telegram-backstop turns the backstop off.
        alert = None
        if not a.no_telegram_backstop:
            from core.jobs.alert import send as alert                          # never raises; answers "sent" or "not_sent"
        manager = ConnectionManager(root, a.agent, provider, session_id=session_id, adopt_identity=a.adopt_identity, limits=getattr(a, "limits_obj", None),
                                    census_dir=a.census_dir, alert=alert, relay_manifest=a.relay_manifest, held_ids=a.hold_id, threads=threads, reviews=reviews)

        def start_or_resume():
            """(Re)start the child. A Claude session exists on disk only after its FIRST TURN, so until then a restart creates it again with the same id; after that every start
            RESUMES it (a resume of a session that never had a turn fails with "No conversation found", which the supervisor reports instead of hiding)."""
            if a.provider == "claude-stream":
                provider.resume = bool(manager.identity().get("created"))
            provider.start()

        def after_pass(out):
            d = out.get("delivered")
            if d:
                print(json.dumps(d), flush=True)
                if d.get("status") == "accepted" and not d.get("own_session") and not manager.identity().get("created"):
                    manager.mark_created()                                       # a real turn was accepted: the session now exists and is resumed from here on
        first_failures = 0
        keep_up = a.cmd == "run" and a.start and not on_demand       # with no standing session there is nothing to keep running
        if keep_up:
            try:
                start_or_resume()
            except LaunchRefused as exc:
                # A refused first start (no or a wrong pin, a changed binary, the sign-in missing, a key setting) is treated as a refused restart: named in
                # status.json (never a value) and retried on the restart backoff by the loop below. Exiting instead would make launchd restart the manager
                # every ThrottleInterval, with the reason only in its log (S1-E review SF1).
                first_failures = 1
                manager.note_restart(first_failures, f"{type(exc).__name__}: {exc}", RESTART_BACKOFF_S[0])
                print(f"refused: {exc}; retrying on the restart backoff", file=sys.stderr, flush=True)
        run_forever(manager, stop, interval=a.interval, restart=start_or_resume if keep_up else None, on_pass=after_pass,
                    initial_failures=first_failures)
        return 0
    except (LeaseHeld, IdentityMismatch, StateUnreadable, LaunchRefused) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    finally:
        provider.close()
        if manager is not None:
            manager.close()


if __name__ == "__main__":
    sys.exit(main())
