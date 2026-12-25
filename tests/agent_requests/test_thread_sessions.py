"""One saved session for each agent and work thread, and a process only while a request is served (specs/mm13-path2.md section 6), through the real providers
and test doubles of the two CLIs. No real Claude or Codex process, no network, no model."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time

import pytest

from agent_fakes import CONTROLS_PRELUDE, fake_controls, pin_of, signed_in
from core import agent_requests as ar
from core.agent_requests import processes, thread_sessions as T
from core.agent_requests.claude_stream import ClaudeStreamProvider
from core.agent_requests.codex_app_server import CodexAppServerProvider
from core.agent_requests.connection import ConnectionManager, IdentityMismatch, Probe, Provider
from test_codex_provider import FAKE_SERVER
from test_connection import FAKE_CLAUDE, SID, Clock, Fake, mgr, wait_for

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HELPER = os.path.join(REPO, "scripts", "agent_requests.py")
CLI = os.path.join(REPO, "scripts", "agent_connection.py")
ONE, TWO = "T-0a1b2c3d", "T-99999999"
# The double of test_connection, answering as whichever session it was started for, and writing down each start (one line, names only).
CLAUDE = FAKE_CLAUDE.replace('sid = os.environ["FAKE_SID"]', '''argv = sys.argv
sid = argv[argv.index("--resume" if "--resume" in argv else "--session-id") + 1]
with open(os.environ["FAKE_STARTS"], "a") as fh:
    fh.write(json.dumps({"pid": os.getpid(), "sid": sid, "resumed": "--resume" in argv, "thread": os.environ.get("MINIMOI_THREAD"), "cwd": os.getcwd()}) + "\\n")
if mode == "child":
    subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(60)"])
if mode == "no_resume" and "--resume" in argv:
    os._exit(1)''').replace('if mode == "ack":', 'if mode == "hang":\n        subprocess.run(receipt, check=True, capture_output=True)\n        time.sleep(60)\n    if mode in ("ack", "child", "no_resume"):').replace(
    "    show, receipt, result = (", '''    if m is None:                                              # the closing handoff: the reply itself, no commands
        with open(os.environ["FAKE_STARTS"] + ".asked", "a") as fh:
            fh.write(json.dumps({"sid": sid, "pid": os.getpid(), "text": text}) + "\\n")
        words = os.environ.get("FAKE_HANDOFF", "What I did: said hello.")
        if words == "hang":
            time.sleep(60)
        print(json.dumps({"type": "result", "subtype": "success", "session_id": sid, "total_cost_usd": 0.05, "result": words, "is_error": words == "fail"}), flush=True)
        continue
    show, receipt, result = (''', 1)
CODEX = FAKE_SERVER.replace("turn_n = 0\n", '''turn_n = 0
with open(os.environ["FAKE_STARTS"] if "app-server" in sys.argv else os.devnull, "a") as fh:      # not the version check before each start
    fh.write(json.dumps({"pid": os.getpid(), "thread": os.environ.get("MINIMOI_THREAD"), "cwd": os.getcwd()}) + "\\n")
''').replace('elif m == "thread/start":\n', 'elif m == "thread/start":\n        import uuid; thread = str(uuid.uuid4())\n')


def alive(pid):
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


class Box:
    def __init__(self, tmp, monkeypatch):
        self.tmp, self.root, self.clock = tmp, str(tmp / "ledger"), Clock()
        self.space, self.starts_file = tmp / "space", tmp / "starts.jsonl"
        self.space.mkdir()
        fake_controls(tmp, FAKE_STARTS=str(self.starts_file), FAKE_DELAY="0")
        monkeypatch.delenv("MINIMOI_AGENT_REQUESTS_DIR", raising=False)
        monkeypatch.delenv("MINIMOI_THREAD", raising=False)
        monkeypatch.setenv("HOME", str(tmp / "home"))
        monkeypatch.setenv(ar.WORK_SWITCH, "1")                                    # the server's side of the switch; the Mac's is what the manager is given
        signed_in(tmp / "home")
        self.bins = {name: self._bin(name, text) for name, text in (("claude", CLAUDE), ("codex", CODEX))}
        self.open = []

    def _bin(self, name, text):
        script, wrapper = self.tmp / f"{name}.py", self.tmp / name
        script.write_text(text)
        wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n")
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
        return str(wrapper)

    def claude(self, tools=("Read",)):
        import uuid
        return lambda *, session_id, cwd, thread: ClaudeStreamProvider(claude_bin=self.bins["claude"], session_id=session_id or str(uuid.uuid4()), cwd=cwd,
                                                                       allowed_tools=list(tools), ledger_root=self.root, binary_sha256=pin_of(self.bins["claude"]), thread=thread, own_group=True)

    def codex(self, sandbox="read-only"):
        return lambda *, session_id, cwd, thread: CodexAppServerProvider(codex_bin=self.bins["codex"], cwd=cwd, ledger_root=self.root, thread_id=session_id, sandbox=sandbox,
                                                                         binary_sha256=pin_of(self.bins["codex"]), thread=thread, own_group=True)

    def manager(self, make=None, agent="claude-code", standing=None, **kw):
        threads = T.ThreadSessions(make or self.claude(), workspace=str(self.space), on_demand=standing is None, **kw)
        m = ConnectionManager(self.root, agent, standing or T.OnDemand(threads.template), session_id=SID if standing else ar.ON_DEMAND, helper=HELPER, clock=self.clock, threads=threads)
        self.open.append(m)
        return m

    def ask(self, seed, thread=ONE, to="claude-code", **kw):
        rid = ar.request_id_for(seed)
        ar.create_request(self.root, request_id=rid, frm="mc", to=to, action="say hello", thread=thread, **kw)
        return rid

    def run(self, m, rid, seconds=20):
        """Pass after pass until this request's turn is over and its process has ended."""
        end = time.time() + seconds
        while time.time() < end:
            m.step()
            if ar.load(self.root, rid)["closed"] and m.threads.job is None:
                return ar.load(self.root, rid)
            time.sleep(0.05)
        raise AssertionError(f"not finished: {m._read_json('status.json')} {ar.load(self.root, rid)['stage']}")

    def starts(self):
        return [json.loads(x) for x in self.starts_file.read_text().splitlines()] if self.starts_file.exists() else []

    def record(self, thread=ONE, agent="claude-code", *more):
        return T.read_json(os.path.join(self.root, "connection", agent, "threads", thread, *more, "identity.json"))

    def archived(self, thread=ONE, agent="claude-code"):
        folder = Path(self.root, "connection", agent, "threads", thread, "archive")
        return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]


@pytest.fixture
def box(tmp_path, monkeypatch):
    b = Box(tmp_path, monkeypatch)
    yield b
    for m in b.open:
        m.close()


def reasons(m, rid):
    return [r.get("reason") for r in m._attempts().get(rid, []) if r.get("status") == "attention"]


# ── the thread chooses the session, and its process ends ──
@pytest.mark.parametrize("agent", ["claude-code", "codex"])
def test_each_thread_has_its_own_session_resumed_on_that_thread_only_and_no_process_stays(box, agent):
    make = box.claude() if agent == "claude-code" else box.codex()
    m = box.manager(make, agent)
    seen = []
    for seed, thread in (("a", ONE), ("b", TWO), ("c", ONE), ("d", TWO)):
        doc = box.run(m, box.ask(seed, thread, to=agent))
        assert doc["stage"] == "returned" and len([e for e in doc["events"] if e["kind"] == "receipt"]) == 1
        seen.append(box.record(thread, agent)["session_id"])
        assert not any(alive(s["pid"]) for s in box.starts())                      # ended when the turn was over, not when the next request came
        assert m.step()["state"] == "idle" and not os.path.exists(os.path.join(m.dir, "active.json"))
    assert seen[0] == seen[2] and seen[1] == seen[3] and seen[0] != seen[1]
    assert [s["thread"] for s in box.starts()] == [ONE, TWO, ONE, TWO]             # MINIMOI_THREAD, as the process itself saw it
    assert box.record(ONE, agent)["turns"] == 2 and box.record(TWO, agent)["turns"] == 2
    if agent == "claude-code":
        assert [s["resumed"] for s in box.starts()] == [False, False, True, True] and [s["sid"] for s in box.starts()] == seen


def test_a_new_session_is_announced_on_the_request_and_in_the_status_and_a_resumed_one_is_not(box):
    fake_controls(box.tmp, FAKE_DELAY="0.5")
    m = box.manager()
    rid = box.ask("a")
    m.step()
    assert wait_for(lambda: (m.step(), m._read_json("status.json"))[1]["thread_session"].get("new") is True)
    doc = box.run(m, rid)
    said = [e["text"] for e in doc["events"] if e["kind"] == "progress"]
    assert said == [f"[connection manager] A new session was started for work thread {ONE}: this thread had none."]
    assert not [e for e in box.run(m, box.ask("b"))["events"] if e["kind"] == "progress"]


def test_one_request_at_a_time_and_the_next_waits(box):
    fake_controls(box.tmp, FAKE_DELAY="0.6")
    m = box.manager()
    a, b = box.ask("a"), box.ask("b", TWO)
    assert m.step()["delivered"]["request_id"] == a
    out = m.step()
    assert out["state"] == "busy" and out["delivered"] is None and len(box.starts()) <= 1
    box.run(m, a)
    box.run(m, b)
    assert len(box.starts()) == 2


def test_while_a_threads_session_works_only_it_may_write_and_only_on_its_own_request(box):
    fake_controls(box.tmp, FAKE_MODE="hang")
    m = box.manager()
    a, b = box.ask("a"), box.ask("b", TWO)
    m.step()
    sid = m.threads.job.session
    for rid, ref in ((a, SID), (b, sid), (b, ar.ON_DEMAND), (a, "")):
        with pytest.raises(ar.Refused):
            ar.receipt(box.root, rid, "claude-code", session_ref=ref)
    ar.receipt(box.root, a, "claude-code", session_ref=sid)
    m.threads.close()
    with pytest.raises(ar.Refused):
        ar.result(box.root, a, "claude-code", "late", session_ref=sid)


# ── resumed only as it was made ──
def test_other_rights_or_another_workspace_wait_with_a_named_reason_and_go_on_when_put_right(box):
    m = box.manager()
    box.run(m, box.ask("a"))
    m.close()
    m = box.manager(box.claude(tools=("Read", "Grep")))
    rid = box.ask("b")
    for _ in range(3):
        assert m.step()["held"][rid] == "thread_session_rights_changed"
    assert len(box.starts()) == 1 and reasons(m, rid) == ["thread_session_rights_changed"]
    m.close()
    here, box.space = box.space, box.tmp / "elsewhere"
    box.space.mkdir()
    m = box.manager()
    assert m.step()["held"][rid] == "thread_session_workspace_changed" and len(box.starts()) == 1
    m.close()
    box.space = here
    box.run(box.manager(), rid)
    assert box.starts()[-1]["resumed"] is True


def test_the_helper_selector_may_move_with_the_installed_version_without_changing_the_rights(tmp_path, box):
    selector = f"Bash({sys.executable} {HELPER} --root {box.root}:*)"
    one = ClaudeStreamProvider(claude_bin=box.bins["claude"], session_id=SID, cwd=str(tmp_path), allowed_tools=["Read", selector], helper_bash=selector, ledger_root=box.root)
    two = ClaudeStreamProvider(claude_bin=box.bins["claude"], session_id=SID, cwd=str(tmp_path), allowed_tools=["Read"], ledger_root=box.root)
    assert one.rights()["allowed_tools"] == ["Read", "ledger-helper"] and two.rights()["allowed_tools"] == ["Read"]


# ── requests that name no thread ──
def test_with_a_standing_session_a_request_without_a_thread_goes_to_it_exactly_as_before(box):
    standing = Fake()
    m = box.manager(standing=standing)
    rid = box.ask("a", None)
    assert m.step()["delivered"] == {"request_id": rid, "status": "accepted"} and len(standing.delivered) == 1 and box.starts() == []
    ar.result(box.root, rid, "claude-code", "done", session_ref=SID)
    standing.end_turn()
    box.run(m, box.ask("b"))
    assert len(standing.delivered) == 1 and len(box.starts()) == 1


def test_with_no_standing_session_each_gets_a_session_of_its_own_that_is_not_kept(box):
    m = box.manager()
    for seed in "ab":
        box.run(m, box.ask(seed, None))
    a, b = box.starts()
    assert a["sid"] != b["sid"] and not a["resumed"] and not b["resumed"] and a["thread"] is None
    assert os.listdir(os.path.join(m.dir, "threads")) == []


def test_without_thread_sessions_a_thread_request_goes_to_the_one_session_as_before(box):
    p = Fake()
    m = mgr(box.root, p)
    rid = box.ask("a")
    assert m.step()["delivered"]["request_id"] == rid and len(p.delivered) == 1 and "thread_session" not in m._read_json("status.json")
    m.close()


# ── kinds ──
def test_a_kind_is_checked_kept_and_an_ask_when_not_said(box):
    a = ar.load(box.root, box.ask("a"))["request"]
    assert "kind" not in a and ar.kind_of(a) == "ask" and ar.kind_of({"kind": "root"}) is None
    b = ar.load(box.root, box.ask("b", kind="brief"))["request"]
    assert ar.kind_of(b) == "brief"
    for bad in (dict(kind="root"), dict(kind="work", thread=None), dict(kind="work", frm="cos")):
        with pytest.raises(ar.Refused):
            ar.create_request(box.root, **{**dict(request_id=ar.request_id_for("c"), frm="mc", to="codex", action="x", thread=ONE), **bad})
    with pytest.raises(ar.Refused):
        box.ask("b", kind="ask")                                                   # the same id asked for as something else


# ── work requests: the switch, and what a work session may do (section 8) ──
def test_a_work_request_is_refused_when_the_switch_is_off_before_any_process_starts(box, monkeypatch):
    """The owner's test, 24 December 2026: with the switch off the write path is refused, on both sides, and the refusal is on the request."""
    monkeypatch.delenv(ar.WORK_SWITCH)
    with pytest.raises(ar.Refused, match="switched off"):                          # the server: it does not even make one
        box.ask("a", kind="work")
    assert not os.path.exists(os.path.join(box.root, "requests"))
    monkeypatch.setenv(ar.WORK_SWITCH, "1")
    for seed, m in (("b", box.manager()), ("c", mgr(box.root, Fake(), agent="codex"))):      # the Mac: with thread sessions and without them
        rid = box.ask(seed, kind="work", to=m.agent)
        assert m.step()["held"][rid] == "work_sessions_not_enabled" and box.starts() == []
        doc = ar.load(box.root, rid)
        assert doc["closed"] == "result" and doc["events"][-1]["text"].startswith("[connection manager] Not started (work_sessions_not_enabled): work sessions are switched off")
        if m.threads is None:
            assert m.provider.delivered == []
            m.close()
    monkeypatch.delenv(ar.WORK_SWITCH)
    with pytest.raises(ar.Refused):
        box.ask("d", kind="work")
    box.run(box.open[0], box.ask("e"))                                             # and it holds nobody else up


@pytest.mark.parametrize("threads", [True, False])
def test_a_request_that_reads_as_work_without_the_mark_is_never_started_as_an_ask(box, threads):
    from minimoi_portal.guild_ui import work_threads
    m = box.manager() if threads else mgr(box.root, Fake())
    rid, asked = ar.request_id_for("a"), ar.request_id_for("b")
    ar.create_request(box.root, request_id=rid, frm="mc", to="claude-code", action=f"Do it.\n\n{work_threads.MAY_WORK}", thread=ONE)      # as an older sync leaves it
    assert m.step()["held"][rid] == "work_mark_missing" and box.starts() == []
    assert "Not started (work_mark_missing)" in ar.load(box.root, rid)["events"][-1]["text"]
    ar.create_request(box.root, request_id=asked, frm="mc", to="claude-code", action=f"What does '{work_threads.MAY_WORK}' mean?\n\n{work_threads.ONLY_ANSWER}", thread=ONE)
    assert m.step()["delivered"]["request_id"] == asked                            # an ask that only quotes it is an ask
    m.close()


def git(where, *args, ok=True):
    done = subprocess.run(["git", "-C", str(where), "-c", "user.name=a", "-c", "user.email=a@example.com", *args], capture_output=True, text=True)
    assert not ok or done.returncode == 0, done.stderr
    return done.stdout.strip() if ok else done


class Work:
    """A shared checkout with an origin, a work root, and a sync's list."""
    def __init__(self, box):
        self.box, self.repo, self.root, self.list = box, box.tmp / "repo", box.tmp / "trees", box.tmp / "relayed.json"
        self.repo.mkdir()
        self.root.mkdir()
        self.list.write_text("[]")
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "file.txt").write_text("one")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "start")
        self.trees = T.WorkTrees(str(self.root), str(self.repo), "main", str(self.list))
        self.clone = Path(self.trees.repo)

    def manager(self, agent="claude-code", **kw):
        make = self.box.claude() if agent == "claude-code" else self.box.codex()
        return self.box.manager(make, agent, work=self.trees, make_work=kw.pop("make_work", make), **kw)

    def ask(self, seed, thread=ONE, **kw):
        rid = self.box.ask(seed, thread, kind="work", **kw)
        self.list.write_text(json.dumps([*json.loads(self.list.read_text()), rid]))
        return rid

    def tree(self, thread=ONE, agent="claude-code"):
        return Path(self.trees.path(agent, thread))


@pytest.fixture
def work(box):
    return Work(box)


def test_each_thread_works_in_its_own_worktree_and_branch_outside_the_shared_checkout(box, work):
    before = git(work.repo, "for-each-ref"), git(work.repo, "worktree", "list"), (work.repo / ".git/config").read_text(), sorted(os.listdir(work.repo / ".git/hooks"))
    m = work.manager()
    box.run(m, work.ask("a"))
    (work.tree() / "new.txt").write_text("made here")                              # as the session would, before its next turn ends
    box.run(m, box.ask("b"))
    box.run(m, work.ask("c", TWO))
    box.run(m, work.ask("d"))
    assert [os.path.relpath(s["cwd"], os.path.realpath(box.tmp)) for s in box.starts()] == [f"trees/claude-code/{ONE}", "space", f"trees/claude-code/{TWO}", f"trees/claude-code/{ONE}"]
    assert box.record()["session_id"] != box.record(ONE, "claude-code", "work")["session_id"] == box.starts()[3]["sid"] and box.starts()[3]["resumed"]
    mine = f"work/claude-code/{ONE}"
    assert git(work.tree(), "branch", "--show-current") == mine and git(work.tree(TWO), "branch", "--show-current") == f"work/claude-code/{TWO}"
    assert git(work.clone, "show", f"{mine}:new.txt") == "made here" and not (work.tree(TWO) / "new.txt").exists()
    assert git(work.clone, "log", "-1", "--format=%B", mine).endswith(f"Work-Thread: {ONE}") and git(work.clone, "rev-list", "--count", mine) == "2"
    commit = git(work.clone, "rev-parse", mine)
    assert f"branch {mine} on this Mac, at {commit}, not pushed" in handoffs(box)[-1]
    assert git(work.clone, "rev-parse", "main") == git(work.repo, "rev-parse", "main")
    assert before == (git(work.repo, "for-each-ref"), git(work.repo, "worktree", "list"), (work.repo / ".git/config").read_text(), sorted(os.listdir(work.repo / ".git/hooks")))
    assert (work.repo / "file.txt").read_text() == "one" and sorted(os.listdir(work.repo)) == [".git", "file.txt"]


def test_no_push_leaves_a_work_worktree_to_any_ref(box, work):
    box.run(work.manager(), work.ask("a"))
    (work.tree() / "new.txt").write_text("x")
    git(work.tree(), "add", "-A")
    git(work.tree(), "commit", "-q", "-m", "try")
    target = box.tmp / "target.git"
    git(box.tmp, "init", "-q", "--bare", str(target))
    for where in ("origin", str(work.repo), str(target)):
        for ref in ("HEAD:main", "HEAD:master", "HEAD:refs/heads/any", f"work/claude-code/{ONE}", "--all"):
            done = git(work.tree(), "push", where, ref, ok=False)
            assert done.returncode != 0, (where, ref)
            assert where == "origin" or "a work session never pushes" in done.stderr
    assert git(work.tree(), "push", "--no-verify", "origin", "HEAD:main", ok=False).returncode != 0     # past the hook, the remote still has no push address
    assert git(target, "for-each-ref") == "" and git(work.repo, "for-each-ref", "--format=%(refname)") == "refs/heads/main"


def test_a_cut_keeps_the_branch_and_the_next_session_goes_on_from_it(box, work):
    m = work.manager()
    box.run(m, work.ask("a"))
    (work.tree() / "new.txt").write_text("kept")
    assert T.request_cut(box.root, "claude-code", ONE, reason="superseded", by="owner", work=True)
    m.step()
    first = box.starts()[0]["sid"]
    box.run(m, work.ask("b"))
    assert box.starts()[-1]["sid"] != first and box.starts()[-1]["cwd"] == box.starts()[0]["cwd"]
    assert git(work.clone, "show", f"work/claude-code/{ONE}:new.txt") == "kept"


def test_a_work_session_is_resumed_only_in_its_worktree_with_its_rights(box, work):
    m = work.manager()
    box.run(m, work.ask("a"))
    m.close()
    m = work.manager(make_work=box.claude(tools=("Read", "Edit")))
    rid = work.ask("b")
    assert m.step()["held"][rid] == "thread_session_rights_changed" and len(box.starts()) == 1


def test_work_is_done_only_for_the_installation_whose_sync_is_named(box, work):
    m = work.manager()
    rid = box.ask("a", kind="work")                                                # in the shared ledger, but from another sync
    assert m.step()["held"][rid] == "wait" and ar.load(box.root, rid)["closed"] is None
    box.clock.advance(61)
    assert m.step()["held"][rid] == "work_not_from_the_allowed_installation" and box.starts() == []
    assert "Not started (work_not_from_the_allowed_installation)" in ar.load(box.root, rid)["events"][-1]["text"]
    late = box.ask("b", kind="work")
    (work.list.parent / "relay-pending.json").write_text(json.dumps([late]))
    box.run(m, late)


def test_a_worktree_the_session_tampered_with_is_neither_committed_nor_used_again(box, work):
    m = work.manager()
    box.run(m, work.ask("a"))
    evil = box.tmp / "ran"
    fake = work.tree() / "sub"
    git(box.tmp, "init", "-q", str(fake))
    git(fake, "config", "core.fsmonitor", f"touch {evil}")
    with pytest.raises(ValueError, match="another repository"):
        work.trees.commit("claude-code", ONE, "r-" + "0" * 24)
    link = work.tree() / ".git"
    good = link.read_text()
    link.write_text(f"gitdir: {fake}/.git")
    for call in (lambda: work.trees.commit("claude-code", ONE, "r-" + "0" * 24), lambda: work.trees.ensure("claude-code", ONE)):
        with pytest.raises(ValueError):
            call()
    link.write_text(good)
    (work.tree() / ".codex").mkdir()
    with pytest.raises(ValueError, match="tool settings"):
        work.trees.ensure("claude-code", ONE)
    assert not evil.exists()


def test_a_work_root_near_the_shared_checkout_or_a_bad_base_is_refused(box, work):
    inside = work.repo / "trees"
    inside.mkdir()
    linked = box.tmp / "linked"
    git(work.repo, "worktree", "add", "-q", str(linked), "-b", "linked")
    for root, base in ((inside, "main"), (box.tmp, "main"), (work.repo, "main"), (linked, "main"), (work.root, "--upload-pack=x"), (work.root, "a..b")):
        with pytest.raises(ValueError):
            T.WorkTrees(str(root), str(linked), base, str(work.list))              # named through a linked worktree, the shared checkout is still found
    (work.root / "codex" / ONE).mkdir(parents=True)
    with pytest.raises(ValueError):
        work.trees.ensure("codex", ONE)


# ── the cut ──
def test_a_session_past_its_turn_limit_is_archived_and_the_next_request_starts_a_new_one(box):
    m = box.manager(max_turns=2)
    for seed in "ab":
        box.run(m, box.ask(seed))
    first = box.record()["session_id"]
    doc = box.run(m, box.ask("c"))
    old = box.archived()
    assert [(o["session_id"], o["cut_reason"], o["turns"]) for o in old] == [(first, "too_many_turns", 2)]
    assert box.record()["session_id"] == box.starts()[-1]["sid"] != first and not box.starts()[-1]["resumed"]
    assert any("the one before it was closed: too_many_turns" in e.get("text", "") for e in doc["events"])


def test_a_session_whose_saved_history_is_too_large_is_cut(box, monkeypatch):
    monkeypatch.setattr(ClaudeStreamProvider, "saved_bytes", lambda self: 500)
    m = box.manager(max_bytes=400)
    box.run(m, box.ask("a"))
    box.run(m, box.ask("b"))
    assert box.archived()[0]["cut_reason"] == "too_large" and box.archived()[0]["saved_bytes"] == 500


def test_the_saved_history_is_measured_where_the_tool_keeps_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = tmp_path / ".claude/projects/-x"
    folder.mkdir(parents=True)
    assert processes.newest_size(f"~/.claude/projects/*/{SID}.jsonl") is None
    (folder / f"{SID}.jsonl").write_text("12345")
    assert processes.newest_size(f"~/.claude/projects/*/{SID}.jsonl") == 5


def test_an_operators_cut_waits_for_the_running_request_and_names_who_asked(box):
    assert T.request_cut(box.root, "claude-code", ONE, reason="superseded", by="owner") is False
    fake_controls(box.tmp, FAKE_DELAY="0.5")
    m = box.manager()
    box.run(m, box.ask("a"))
    first, rid = box.record()["session_id"], box.ask("b")
    m.step()
    assert T.request_cut(box.root, "claude-code", ONE, reason="superseded", by="owner") is True
    box.run(m, rid)
    assert wait_for(lambda: (m.step(), box.record() is None)[1])
    assert box.archived()[0]["cut_reason"] == "superseded by owner" and box.archived()[0]["session_id"] == first
    for bad in (dict(thread="T-1"), dict(reason="$(x)"), dict(by="codex")):
        with pytest.raises(ValueError):
            T.request_cut(box.root, "claude-code", **{**dict(thread=ONE, reason="x", by="mc"), **bad})


def test_a_saved_session_that_will_not_resume_is_given_up_after_two_tries_on_the_record(box):
    m = box.manager()
    box.run(m, box.ask("a"))
    fake_controls(box.tmp, FAKE_MODE="no_resume")
    for seed in "bc":
        rid = box.ask(seed)
        m.step()
        assert wait_for(lambda: (m.step(), m.threads.job is None)[1])
        assert reasons(m, rid) and ar.load(box.root, rid)["closed"] is None
        ar.cancel(box.root, rid, "mc")
    box.run(m, box.ask("d"))
    assert box.archived()[0]["cut_reason"] == "will_not_resume" and not box.starts()[-1]["resumed"]


# ── the closing handoff and the start pack (section 7) ──
def handoffs(box, thread=ONE, agent="claude-code"):
    folder = Path(box.root, "connection", agent, "threads", thread, "handoffs")
    return [p.read_text() for p in sorted(folder.glob("*.md"))]


def asked(box):
    path = Path(str(box.starts_file) + ".asked")
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def started(box, rid, agent="claude-code"):
    return subprocess.run([sys.executable, "-B", HELPER, "--root", box.root, "start", rid, "--as", agent], capture_output=True, text=True, check=True).stdout


@pytest.mark.parametrize("agent", ["claude-code", "codex"])
def test_a_cut_session_leaves_a_handoff_on_the_thread_and_the_next_one_reads_it_first(box, agent):
    anchor = box.tmp / "anchor.md"
    anchor.write_text("The anchor page.")
    m = box.manager(box.claude() if agent == "claude-code" else box.codex(), agent, max_turns=1, anchor=str(anchor))
    words = "What I did: said hello." if agent == "claude-code" else "done"
    a = box.ask("a", to=agent)
    box.run(m, a)
    first = box.record(ONE, agent)["session_id"]
    assert handoffs(box, agent=agent) == [] and "none on this thread yet" in started(box, a, agent)
    b = box.ask("b", to=agent, attachment={"name": f"thread-{ONE}-to-3.txt", "text": "The entries."})
    box.run(m, b)
    [kept] = handoffs(box, agent=agent)
    assert kept.startswith(f"Closing handoff · work thread {ONE} · {agent} · session {first} · after request {a} · ") and kept.split("\n\n", 1)[1].strip() == words
    said = [e["text"] for e in ar.load(box.root, a)["events"] if e["kind"] == "progress"]
    assert said[-1] == kept.strip() and ar.load(box.root, a)["stage"] == "returned"          # on the closed request it came from, which stays closed
    text = started(box, b, agent)
    order = [text.index(x) for x in ("The anchor page.", words, "The entries.", "say hello")]
    assert order == sorted(order) and box.archived(ONE, agent)[0]["handoff"] == "0001.md"
    assert not any(alive(s["pid"]) for s in box.starts())


def test_the_first_notice_of_a_new_session_reads_the_pack_and_a_resumed_ones_does_not(box, monkeypatch):
    seen = []
    real = ClaudeStreamProvider.deliver
    monkeypatch.setattr(ClaudeStreamProvider, "deliver", lambda self, text, rid: seen.append(text) or real(self, text, rid))
    m = box.manager()
    for seed, thread in (("a", ONE), ("b", ONE), ("c", None)):
        box.run(m, box.ask(seed, thread))
    assert [" start r-" in s for s in seen] == [True, False, False] and [" show r-" in s for s in seen] == [False, True, True]
    assert "no anchor page configured" in started(box, ar.request_id_for("a")) and "no start pack was made" in started(box, ar.request_id_for("b"))


@pytest.mark.parametrize("words, why", [("hang", "it took too long"), ("fail", "its last turn failed"), ("", "it answered with nothing")])
def test_a_handoff_that_does_not_come_is_recorded_and_never_holds_the_cut(box, words, why):
    m = box.manager(max_turns=1, handoff_timeout_s=30)
    a = box.ask("a")
    box.run(m, a)
    fake_controls(box.tmp, FAKE_HANDOFF=words)
    b = box.ask("b")
    m.step()
    assert m.threads.status()["state"] == "handoff"
    if words == "hang":
        assert wait_for(lambda: bool(asked(box)))
        box.clock.advance(31)
    box.run(m, b)
    assert box.archived()[0]["handoff_missing"] == why and handoffs(box) == []
    assert [e["text"] for e in ar.load(box.root, a)["events"] if e["kind"] == "progress"][-1].endswith(f"None was written: {why}.")
    assert f"The session before this one left none: {why}." in started(box, b)


def test_a_session_that_would_not_resume_is_not_asked_and_an_unanswered_request_gets_no_receipt_for_it(box):
    fake_controls(box.tmp, FAKE_MODE="die")
    m = box.manager()
    a = box.ask("a")
    m.step()
    assert wait_for(lambda: (m.step(), m.threads.job is None)[1])
    fake_controls(box.tmp, FAKE_MODE="ack")
    box.run(m, box.ask("b"))
    assert asked(box) == [] and box.archived()[0]["handoff_missing"] == "its first turn never finished"
    assert not [e for e in ar.load(box.root, a)["events"] if e["kind"] in ("receipt", "progress")]


def test_a_work_request_ends_with_a_handoff_from_the_same_process_and_a_cut_does_not_ask_again(box, work):
    m = work.manager()
    rid = work.ask("a")
    box.run(m, rid)
    assert len(handoffs(box)) == 1 and asked(box)[0]["pid"] == box.starts()[0]["pid"] and len(box.starts()) == 1
    assert T.request_cut(box.root, "claude-code", ONE, reason="handed over", by="mc", work=True)
    m.step()
    assert box.record(ONE, "claude-code", "work") is None and len(asked(box)) == 1 and len(box.starts()) == 1
    b = box.ask("b")
    box.run(m, b)
    assert "said hello" in started(box, b)                                         # the thread's other session starts from it too


def test_a_long_handoff_is_bounded_and_control_characters_go(box):
    fake_controls(box.tmp, FAKE_HANDOFF="x\x1b" * 9000)
    m = box.manager(max_turns=1)
    a = box.ask("a")
    box.run(m, a)
    box.run(m, box.ask("b"))
    [kept] = handoffs(box)
    assert len(kept) < T.HANDOFF_CHARS + 400 and "\x1b" not in kept and "[cut here: a closing handoff is at most 6,000 characters]" in kept


# ── stopping, and checking that it stopped ──
def test_a_cancel_stops_the_process_and_says_so_only_after_the_check(box):
    fake_controls(box.tmp, FAKE_MODE="hang")
    m = box.manager()
    rid = box.ask("a")
    m.step()
    assert wait_for(lambda: ar.load(box.root, rid)["stage"] == "acknowledged")
    ar.cancel(box.root, rid, "mc")
    m.step()
    assert not alive(box.starts()[0]["pid"]) and reasons(m, rid) == ["cancelled_and_stopped"]


def test_a_stop_that_cannot_be_verified_is_never_called_stopped_and_starts_nothing_new(box, monkeypatch):
    fake_controls(box.tmp, FAKE_MODE="hang")
    m = box.manager()
    rid, waiting = box.ask("a"), box.ask("b", TWO)
    m.step()
    real, leftover = processes.stop_child, processes.stop_leftover
    monkeypatch.setattr(processes, "stop_child", lambda proc, **kw: (real(proc, **kw), "unverified")[1])
    monkeypatch.setattr(processes, "stop_leftover", lambda *a, **k: "unverified")
    ar.cancel(box.root, rid, "mc")
    m.step()
    out = m.step()
    assert reasons(m, rid) == ["cancelled_stop_unverified"] and out["attention"] == "stop_unverified" and out["delivered"] is None
    assert m._read_json("status.json")["thread_session"]["state"] == "stop_unverified" and len(box.starts()) <= 1
    monkeypatch.setattr(processes, "stop_child", real)
    monkeypatch.setattr(processes, "stop_leftover", leftover)
    fake_controls(box.tmp, FAKE_MODE="ack")
    box.run(m, waiting)                                                            # seen to be gone: work goes on


def test_a_child_that_left_the_process_group_is_ended_too(box):
    fake_controls(box.tmp, FAKE_MODE="child")
    m = box.manager()
    rid = box.ask("a")
    m.step()
    assert wait_for(lambda: bool(box.starts()))
    below = None
    assert wait_for(lambda: bool(processes._descendants(box.starts()[0]["pid"])))
    below = processes._descendants(box.starts()[0]["pid"])
    box.run(m, rid)
    assert not any(alive(pid) for pid in below)


def test_a_turn_past_its_time_is_stopped_and_named(box):
    fake_controls(box.tmp, FAKE_MODE="hang")
    m = box.manager(turn_timeout_s=60)
    rid = box.ask("a")
    m.step()
    assert wait_for(lambda: bool(box.starts()))
    box.clock.advance(61)
    m.step()
    assert not alive(box.starts()[0]["pid"]) and reasons(m, rid) == ["turn_time_limit"] and m.step()["delivered"] is None


def test_a_restarted_manager_ends_the_process_left_behind_and_sends_nothing_twice(box):
    fake_controls(box.tmp, FAKE_MODE="hang")
    m = box.manager()
    rid = box.ask("a")
    m.step()
    assert wait_for(lambda: ar.load(box.root, rid)["stage"] == "acknowledged")
    os.close(m._lock_fd)                                                           # the manager is gone without a word: its lock is free, its child is not
    m._lock_fd = None
    box.open.remove(m)
    pid = box.starts()[0]["pid"]
    assert alive(pid)
    m2 = box.manager()
    m.threads.job.provider._proc.wait(timeout=5)
    assert not alive(pid)
    for _ in range(3):
        assert m2.step()["delivered"] is None
    assert len(box.starts()) == 1 and reasons(m2, rid)                             # it may have begun: a person decides, nothing is resent
    fake_controls(box.tmp, FAKE_MODE="ack")
    box.run(m2, box.ask("b"))
    assert asked(box) == [] and box.archived()[0]["cut_reason"] == "first_turn_never_finished"


def test_a_reused_process_id_is_never_signalled(monkeypatch):
    mine = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        assert processes.stop_leftover(mine.pid, "1 some other start time") == "stopped" and mine.poll() is None
        assert processes.stop_leftover(mine.pid, None) == "unverified" and mine.poll() is None
    finally:
        mine.kill()
        mine.wait()


# ── cost ──
def test_what_a_thread_session_costs_counts_in_the_day_and_not_twice(box):
    m = box.manager()
    for seed, thread in (("a", ONE), ("b", TWO)):
        box.run(m, box.ask(seed, thread))
    assert abs(m._day_totals()["spent_usd"] - 0.02) < 1e-6


# ── the operator's side ──
def test_the_standing_session_is_put_away_and_put_back_never_deleted(box):
    mgr(box.root, Fake()).close()
    kept = T.retire_standing(box.root, "claude-code")
    assert json.load(open(kept))["session_id"] == SID
    with pytest.raises(IdentityMismatch):
        mgr(box.root, Fake())                                                      # the old one cannot come back by itself
    m = box.manager()
    with pytest.raises(ValueError):
        T.restore_standing(box.root, "claude-code")                                # not under a running connection
    m.close()
    T.restore_standing(box.root, "claude-code")
    mgr(box.root, Fake()).close()


def cli(box, *args):
    return [sys.executable, "-B", CLI, "--root", box.root, "--agent", "claude-code", "--provider", "claude-stream", "--claude-bin", box.bins["claude"],
            "--claude-bin-sha256", pin_of(box.bins["claude"]), "--cwd", str(box.space), "--allowed-tools", "Read,Grep", "--interval", "0.2", *args]


def test_the_command_runs_thread_sessions_with_no_standing_one_and_cuts_on_request(box):
    env = {"PATH": os.environ["PATH"], "HOME": str(box.tmp / "home")}
    a = box.ask("a")
    proc = subprocess.Popen(cli(box, "--thread-sessions", "run", "--start"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        assert wait_for(lambda: ar.load(box.root, a)["stage"] == "returned", 25)
        assert wait_for(lambda: (box.record() or {}).get("turns") == 1) and ar.connection_owner(box.root, "claude-code")["session_id"] == ar.ON_DEMAND
        assert "ledger-helper" in box.record()["rights"]["allowed_tools"]
        assert subprocess.run(cli(box, "cut", "--thread", ONE), env=env, capture_output=True, text=True).stdout.startswith("asked")
        assert wait_for(lambda: bool(box.archived()), 25)
        assert subprocess.run(cli(box, "retire-standing"), env=env, capture_output=True, text=True).returncode == 2
    finally:
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=20)
    assert proc.returncode == 0, err
    refused = subprocess.run(cli(box, "--session-id", SID, "run", "--start"), env=env, capture_output=True, text=True)
    assert refused.returncode == 2 and "restore-standing" in refused.stderr


MAIN = ["--root", "/r", "--agent", "codex", "--provider", "codex-app-server", "--cwd", "/c"]


@pytest.mark.parametrize("given, work", [(["--thread", "T-x"], False), (["--thread=T-x"], False), (["--thread", "T-x", "--work"], True)])
def test_cut_takes_its_own_options_on_every_python(given, work):
    """Before Python 3.12 these are refused as ambiguous (--thread-id, --thread-sessions; the --work-... options) unless the main parser takes no shortened ones."""
    from scripts import agent_connection as C
    a = C.build_parser().parse_args([*MAIN, "cut", *given])
    assert (a.cmd, a.thread, a.work, a.thread_id, a.thread_sessions, a.work_root) == ("cut", "T-x", work, None, False, None)


def test_a_shortened_main_option_is_refused_by_name(capsys):
    from scripts import agent_connection as C
    with pytest.raises(SystemExit) as stopped:
        C.build_parser().parse_args([*MAIN, "--thread-s", "run"])                  # would otherwise be read as --thread-sessions
    assert stopped.value.code == 2 and "unrecognized arguments: --thread-s" in capsys.readouterr().err


@pytest.mark.parametrize("agent", ["claude-code", "codex"])
def test_the_launch_file_decides_and_a_work_session_gets_only_its_worktree(box, work, monkeypatch, agent):
    from scripts import agent_connection as C
    other = ["--provider", "codex-app-server", "--codex-bin", box.bins["codex"], "--codex-bin-sha256", "0" * 64, "--sandbox", "read-only", "--writable-root", str(box.space)]
    args = cli(box, "--thread-sessions")[3:]
    if agent == "codex":
        args = ["--root", box.root, "--agent", "codex", *other, "--cwd", str(box.space), "--thread-sessions"]
    given = ["--work-root", str(work.root), "--work-repo", str(work.repo), "--work-base", "main", "--work-requests", str(work.list)]
    parse = lambda *more: C.build_threads(C.build_parser().parse_args([*args, *more, "run", "--start"]), {})[0]
    monkeypatch.delenv(ar.WORK_SWITCH)
    assert parse(*given).work is None                                              # the options without the switch
    monkeypatch.setenv(ar.WORK_SWITCH, "1")
    with pytest.raises(ValueError):
        parse()                                                                    # the switch without the options
    threads = parse(*given)
    path = threads.work.ensure(agent, ONE)
    p = threads.make_work(session_id=None, cwd=path, thread=ONE)
    tmp = f"{os.path.realpath(work.root)}/{agent}-builder-tmp/{ONE}"
    if agent == "codex":
        assert (p.cwd, p.sandbox, p.writable_roots) == (path, "workspace-write", [box.root, tmp]) and p._turn_policy()["networkAccess"] is False
    else:
        argv = p.argv(1.0)
        after = lambda flag: argv[argv.index(flag) + 1]
        held = json.loads(after("--settings"))["sandbox"]
        assert held["enabled"] and held["failIfUnavailable"] and not held["allowUnsandboxedCommands"] and not held["autoAllowBashIfSandboxed"]
        assert held["network"]["allowedDomains"] == [] and held["filesystem"]["allowWrite"] == ["/" + tmp, "/" + box.root] and held["filesystem"]["denyWrite"] == ["/" + threads.work.repo]
        assert after("--permission-mode") == "acceptEdits" and after("--setting-sources") == "user" and "--strict-mcp-config" in argv
        assert "Bash(git push:*)" in after("--disallowedTools") and "git" not in after("--allowedTools") and "Edit" not in after("--allowedTools")
        assert "allowed_tools" in p.rights() and p.rights() == threads.make_work(session_id=None, cwd=path, thread=ONE).rights()
    assert not {k for k in p.child_env() if k not in {"PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR", "USER", "SHELL", "MINIMOI_AGENT_REQUESTS_DIR", "DISABLE_AUTOUPDATER", "MINIMOI_THREAD"}}


def test_the_start_text_of_a_work_session_says_what_is_public(work):
    text = work.trees.start_text("codex", ONE)
    for said in (str(work.tree(ONE, "codex")), f"work/codex/{ONE}", "Do not commit, push, merge or deploy", "This repository is public", "write no planning documents here"):
        assert said in text


# ── a meeting never meets a thread's session ──
def test_the_meeting_runners_never_read_or_resume_a_threads_session():
    """The meeting seats start their own sessions: neither runner knows the store, and neither resumes a saved session."""
    folder = Path(REPO, "services", "rooms_connector")
    text = {p.name: p.read_text() for p in folder.glob("*.py")}
    assert text and not any("thread_sessions" in t or '"threads"' in t or "active.json" in t for t in text.values())
    claude, codex = text["claude_runner.py"], text["codex_runner.py"]
    assert "--no-session-persistence" in claude and '"--resume"' not in claude and "'--resume'" not in claude
    assert '"ephemeral": True' in codex and "thread/resume" not in codex
