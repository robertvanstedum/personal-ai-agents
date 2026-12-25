"""The Work-Thread commit trailer (specs/mm13-path2.md section 2), against real git in temporary repositories: the real installer, the real hook."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from core import agent_requests as ar  # noqa: E402

REF, OTHER = "T-0a1b2c3d", "T-99999999"
INSTALL = REPO / "scripts/agents/install_thread_trailer.sh"
HELPER = REPO / "scripts/agent_requests.py"
SESSION = "11111111-2222-3333-4444-555555555555"


class Box:
    def __init__(self, tmp):
        self.tmp, self.dir, self.ledger = tmp, tmp / "repo", str(tmp / "ledger")
        self.env = {"PATH": os.environ["PATH"], "HOME": str(tmp), "GIT_CONFIG_NOSYSTEM": "1", "GIT_EDITOR": "true",
                    "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@example.com",
                    "CLAUDE_CODE_SESSION_ID": SESSION}
        self.dir.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "start")
        self.sh("sh", INSTALL, self.dir)

    def sh(self, *args, cwd=None, ok=True, **env):
        done = subprocess.run([str(a) for a in args], cwd=cwd or self.dir, env={**self.env, **env}, capture_output=True, text=True)
        assert not ok or done.returncode == 0, done.stderr
        return done

    def git(self, *args, **kw):
        return self.sh("git", *args, **kw)

    def commit(self, message="A change", *args, **kw):
        self.git("commit", "-q", "--allow-empty", "-m", message, *args, **kw)
        return self.message(**kw)

    def message(self, **kw):
        return self.git("log", "-1", "--format=%B", **{k: v for k, v in kw.items() if k == "cwd"}).stdout.strip()

    def ask(self, seed, thread=REF):
        rid = ar.request_id_for(seed)
        ar.create_request(self.ledger, request_id=rid, frm="mc", to="codex", action="Do it.", thread=thread)
        return rid

    def helper(self, *args, **kw):
        return self.sh(sys.executable, "-B", HELPER, "--root", self.ledger, *args, "--as", "codex", **kw)

    @property
    def marker(self):
        return self.dir / ".git" / "minimoi-thread.json"


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def trailers(message):
    return [line for line in message.splitlines() if line.lower().startswith("work-thread")]


def test_a_commit_with_no_thread_is_left_exactly_as_it_was(box):
    assert box.commit("A change\n\nWhy.") == "A change\n\nWhy."


def test_the_receipt_marks_the_worktree_and_the_result_ends_it(box):
    rid = box.ask("a")
    box.helper("receipt", rid)
    assert box.commit() == f"A change\n\nWork-Thread: {REF}"
    assert box.git("status", "--porcelain").stdout == ""                    # the marker is never in the tree
    box.helper("result", rid, "done")
    assert not box.marker.exists() and box.commit() == "A change"
    box.helper("receipt", rid)                                              # a receipt repeated after the close marks nothing
    assert not box.marker.exists()


def test_a_cancel_ends_it_and_a_request_without_a_thread_ends_it(box):
    first = box.ask("a")
    box.helper("receipt", first)
    box.sh(sys.executable, "-B", HELPER, "--root", box.ledger, "cancel", first, "--as", "mc")
    assert not box.marker.exists()
    box.helper("receipt", box.ask("b"))
    assert box.marker.exists()
    box.helper("receipt", box.ask("c", thread=None))
    assert not box.marker.exists()


def test_closing_one_request_leaves_the_marker_of_the_next(box):
    first, second = box.ask("a"), box.ask("b", OTHER)
    box.helper("receipt", first)
    box.helper("receipt", second)
    box.helper("result", first, "done")
    assert trailers(box.commit()) == [f"Work-Thread: {OTHER}"]


def test_the_receipt_works_outside_a_repository(box):
    rid = box.ask("a")
    box.helper("receipt", rid, cwd=box.tmp)
    assert ar.load(box.ledger, rid)["stage"] == "acknowledged"


def test_only_the_session_that_picked_it_up_is_labelled_and_only_in_its_worktree(box):
    box.git("worktree", "add", "-q", box.tmp / "second", "-b", "second")
    box.helper("receipt", box.ask("a"))
    assert trailers(box.commit())
    assert not trailers(box.commit(CLAUDE_CODE_SESSION_ID="another-session"))
    assert not trailers(box.commit(CLAUDE_CODE_SESSION_ID=""))              # a person's own commit in the same folder
    assert not trailers(box.commit(cwd=box.tmp / "second"))
    box.helper("receipt", box.ask("b", OTHER), cwd=box.tmp / "second")      # the one install serves every worktree
    assert trailers(box.commit(cwd=box.tmp / "second")) == [f"Work-Thread: {OTHER}"]


# A session is named by Claude Code's variable or by one of Codex's two: the same rules for each.
TOOLS = ({"CLAUDE_CODE_SESSION_ID": SESSION}, *({"CLAUDE_CODE_SESSION_ID": "", name: SESSION} for name in ("CODEX_THREAD_ID", "CODEX_SESSION_ID")))


@pytest.mark.parametrize("tool", TOOLS)
def test_a_repeated_receipt_never_displaces_a_newer_assignment(box, tool):
    box.env.update(tool)
    first, second = box.ask("a"), box.ask("b", OTHER)
    box.helper("receipt", first)
    box.helper("receipt", second)
    assert '"recorded": false' in box.helper("receipt", first).stdout.lower()
    assert trailers(box.commit()) == [f"Work-Thread: {OTHER}"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_request_closed_from_another_worktree_ends_the_marker(box, tool):
    box.env.update(tool)
    box.git("worktree", "add", "-q", box.tmp / "second", "-b", "second")
    rid = box.ask("a")
    box.helper("receipt", rid, cwd=box.tmp / "second")
    assert trailers(box.commit(cwd=box.tmp / "second"))
    box.sh(sys.executable, "-B", HELPER, "--root", box.ledger, "cancel", rid, "--as", "mc", CLAUDE_CODE_SESSION_ID="", CODEX_THREAD_ID="", CODEX_SESSION_ID="")
    assert (box.dir / ".git/worktrees/second/minimoi-thread.json").exists() and not trailers(box.commit(cwd=box.tmp / "second"))


def test_a_handoff_written_by_the_working_session_gets_its_thread_and_loses_it_when_the_request_closes(box):
    from scripts.agents import handoffs
    script, store = REPO / "scripts/agents/handoffs.py", box.tmp / "handoffs"
    ask = json.dumps({**handoffs.TEMPLATE, "title": "t", "request": "Go on.", "recipient": "builder", "conversation_id": "c-1", "job_id": "j-1"})
    (box.tmp / "ask.json").write_text(ask)
    handoffs.Store(store, durable_roots=()).init()
    made = lambda **env: json.loads(box.sh(sys.executable, "-B", script, "--root", store, "create", "--role", "mc", "--request-json", box.tmp / "ask.json", **env).stdout)["request"].get("thread")
    rid = box.ask("a")
    assert made() is None and made(MINIMOI_THREAD=OTHER) == OTHER
    box.helper("receipt", rid)
    assert made() == REF and made(CLAUDE_CODE_SESSION_ID="another-session") is None
    box.helper("result", rid, "done")
    assert made() is None


def test_a_session_its_tool_does_not_name_gets_no_marker_and_uses_none(box):
    rid = box.ask("a")
    box.helper("receipt", rid, CLAUDE_CODE_SESSION_ID="")
    assert ar.load(box.ledger, rid)["stage"] == "acknowledged" and not box.marker.exists()
    box.helper("receipt", box.ask("b"))
    box.marker.write_text(json.dumps({**json.loads(box.marker.read_text()), "session": ""}))
    assert not trailers(box.commit(CLAUDE_CODE_SESSION_ID=""))
    assert trailers(box.commit(CLAUDE_CODE_SESSION_ID="", MINIMOI_THREAD=REF)) == [f"Work-Thread: {REF}"]


def test_a_ledger_that_cannot_be_read_adds_nothing(box):
    rid = box.ask("a")
    box.helper("receipt", rid)
    (Path(box.ledger) / "requests" / rid / "events.jsonl").write_text("{")
    assert box.commit() == "A change"


@pytest.mark.parametrize("doc", ["", "{", "[]", {"thread": "T-XYZ"}, {"thread": REF + "0"}, {"thread": REF + "\n"}, {"thread": None}, {"at": 0}, {"at": "now"}])
def test_a_missing_damaged_or_old_marker_adds_nothing_and_never_fails(box, doc):
    box.helper("receipt", box.ask("a"))
    good = json.loads(box.marker.read_text())
    box.marker.write_text(doc if isinstance(doc, str) else json.dumps({**good, **doc}))
    assert box.commit() == "A change"


def test_the_environment_setting_comes_first_and_an_invalid_one_adds_nothing(box):
    box.helper("receipt", box.ask("a"))
    assert trailers(box.commit(MINIMOI_THREAD=OTHER)) == [f"Work-Thread: {OTHER}"]
    assert not trailers(box.commit(MINIMOI_THREAD="T-0a1b2c3d; rm -rf x"))


def test_amend_and_an_existing_trailer_never_give_a_second(box):
    box.commit(MINIMOI_THREAD=REF)
    box.git("commit", "-q", "--amend", "--no-edit", "--allow-empty", MINIMOI_THREAD=REF)
    box.git("commit", "-q", "--amend", "--no-edit", "--allow-empty", MINIMOI_THREAD=OTHER)
    assert trailers(box.message()) == [f"Work-Thread: {REF}"]
    early = f"A change\n\nwork-thread: {OTHER}\n\nMore words."
    assert box.commit(early, MINIMOI_THREAD=REF) == early


def test_existing_trailers_stay_and_the_co_author_line_stays_last(box):
    got = box.commit("fix: it\n\nWhy.\n---\nMore.\n\nCo-Authored-By: B <b@example.com>", MINIMOI_THREAD=REF)
    assert got == f"fix: it\n\nWhy.\n---\nMore.\n\nWork-Thread: {REF}\nCo-Authored-By: B <b@example.com>"


def test_merges_cherry_picks_and_rebases_are_left_alone_even_after_a_conflict(box):
    def write(text, message):
        (box.dir / "f").write_text(text)
        box.git("add", "f")
        box.git("commit", "-q", "-m", message)
    write("0", "base")
    box.git("switch", "-q", "-c", "side")
    write("1", "side")
    box.git("switch", "-q", "main")
    write("2", "main")
    on = {"MINIMOI_THREAD": REF}
    for command, finish in ((["merge", "side"], ["commit", "-q", "--no-edit"]), (["cherry-pick", "side"], ["cherry-pick", "--continue"]),
                            (["rebase", "side"], ["rebase", "--continue"])):
        start = box.git("rev-parse", "HEAD").stdout.strip()
        assert box.git(*command, ok=False, **on).returncode != 0
        (box.dir / "f").write_text("3")
        box.git("add", "f")
        box.git(*finish, **on)
        assert not trailers(box.message()), command
        box.git("reset", "-q", "--hard", start)
    box.git("switch", "-q", "-c", "clean", "HEAD~1")
    box.git("commit", "-q", "--allow-empty", "-m", "clean")
    box.git("merge", "-q", "--no-ff", "-m", "Merge side", "side", **on)
    assert box.message() == "Merge side"


def test_an_abandoned_commit_stays_abandoned(box):
    done = box.git("commit", "--allow-empty", ok=False, MINIMOI_THREAD=REF)   # the editor closed with nothing written
    assert done.returncode != 0 and "empty commit message" in done.stderr


def test_a_verbose_commit_keeps_the_trailer_and_drops_the_diff(box):
    (box.dir / "f").write_text("Work-Thread: words in a file\n")
    box.git("add", "f")
    editor = box.tmp / "editor"
    editor.write_text('#!/bin/sh\n{ echo "A change"; cat "$1"; } > "$1.x" && mv "$1.x" "$1"\n')
    editor.chmod(0o755)
    box.git("commit", "-q", "-v", MINIMOI_THREAD=REF, GIT_EDITOR=str(editor))
    assert box.message() == f"A change\n\nWork-Thread: {REF}"


def test_a_broken_hook_script_never_fails_a_commit(box):
    (box.dir / ".git/hooks/minimoi-thread-trailer.py").write_text("raise SystemExit(3)")
    assert box.commit(MINIMOI_THREAD=REF) == "A change"


def test_the_installer_repeats_removes_and_never_replaces_another_hook(box):
    hook = box.dir / ".git/hooks/commit-msg"
    box.sh("sh", INSTALL, box.dir)
    box.sh("sh", INSTALL, "--remove", box.dir)
    assert not hook.exists() and not (box.dir / ".git/hooks/minimoi-thread-trailer.py").exists()
    hook.write_text("#!/bin/sh\nexit 0\n")
    for args in ([box.dir], ["--remove", box.dir]):
        assert box.sh("sh", INSTALL, *args, ok=False).returncode == 1
    assert hook.read_text() == "#!/bin/sh\nexit 0\n"
