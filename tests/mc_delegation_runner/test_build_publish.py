"""A delegated build, finished by the runner (#693): its own branch, the runner's commit, the runner's own test run,
and the optional push and draft pull request. Fakes only: no real push to GitHub, no real GitHub call, no real token.
The agent CLI is a short Python script; git runs for real against temporary repositories."""
import base64
import json
import os
import re
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_runner as R  # noqa: E402
from core.mc_delegation_runner import cli, commands, cost, publish, runner, workspace  # noqa: E402
from core.mc_delegation_runner.dispatcher_adapter import OUTPUT_MAX, output_of  # noqa: E402

mirror = R.mirror
NOW, git, env_doc, cfg, FakeDispatcher, fake_cli = R.NOW, R.git, R.env_doc, R.cfg, R.FakeDispatcher, R.fake_cli
TOKEN = "github_pat_SENTINEL0123456789abcdefSENTINEL"          # a sentinel, not a token
TOKEN_B64 = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
BRANCH = re.compile(r"^mc/[0-9a-f]{8}-g1$")
EDIT_AND_TEST = "import os; os.makedirs('tests', exist_ok=True); open('tests/test_new.py','w').write('def test_a(): pass\\n'); print('done')"
EDIT_README = "open('README.md','a').write('added\\n'); print('done')"
PASSING = (sys.executable, "-c", "print('collected'); print('2 passed in 0.01s')")
FAILING = (sys.executable, "-c", "print('1 failed, 1 passed in 0.02s'); raise SystemExit(1)")


def probe_cli(monkeypatch, tmp_path, edit=EDIT_README):
    """A fake agent that also writes down what its checkout looks like while it runs."""
    out = tmp_path / "probe.json"
    script = ("import subprocess, json\n"
              "g = lambda *a: subprocess.run(['git', *a], capture_output=True, text=True)\n"
              f"open({str(out)!r}, 'w').write(json.dumps({{'branch': g('rev-parse', '--abbrev-ref', 'HEAD').stdout.strip(),"
              " 'remote': g('remote').stdout.strip(), 'push': g('push').returncode,"
              " 'push_default': g('config', 'push.default').stdout.strip(),"
              " 'env': sorted(__import__('os').environ)}))\n" + edit)
    fake_cli(monkeypatch, script)
    return out


class RecordingPublisher:
    """Stands in for publish.Publisher: records each call and what the branch looks like at that moment."""

    def __init__(self, answer=None, ref=None):
        self.calls, self.answer, self.ref = [], answer, ref

    def publish(self, task_dir, branch, *, title, body, base_branch="main", commit=None):
        call = {"branch": branch, "commit": commit, "title": title, "body": body, "base": base_branch,
                "head": git(task_dir, "rev-parse", "HEAD"), "on": git(task_dir, "rev-parse", "--abbrev-ref", "HEAD"),
                "log": git(task_dir, "log", "-1", "--format=%an|%ae|%cn|%ce|%B"),
                "remote": git(task_dir, "remote")}
        if self.ref:
            call["commits"] = git(task_dir, "rev-list", "--count", f"{self.ref}..HEAD")
        self.calls.append(call)
        return self.answer or {"state": "published", "pr_url": "https://github.com/o/r/pull/7", "pr_number": 7}


def run(tmp_path, path, doc, **over):
    d = over.pop("dispatcher", None) or FakeDispatcher([doc])
    out = runner.run_once(d, cfg(tmp_path, path, **over), now=lambda: NOW)
    return out, d


def artifact(tmp_path, result, kind):
    ref = next(a for a in result["artifacts"] if a["kind"] == kind)["ref"]
    return (tmp_path / "artifacts" / ref).read_bytes()


# ── branch and commit ───────────────────────────────────────────────────────────────────────────────────────────

def test_a_build_runs_on_its_own_branch_and_the_runner_commits_it(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    probe = probe_cli(monkeypatch, tmp_path)
    doc = env_doc(ref, brief="Add a line to README for issue #693.")
    pub = RecordingPublisher(ref=ref)
    out, d = run(tmp_path, path, doc, publisher=pub)
    seen = json.loads(probe.read_text())
    branch = f"mc/{doc['request_id'].replace('-', '')[:8]}-g1"
    # while the agent ran: on the branch, with no remote, pushes refused
    assert seen["branch"] == branch and BRANCH.match(branch)
    assert seen["remote"] == "" and seen["push"] != 0 and seen["push_default"] == "nothing"
    assert out["state"] == "completed"
    detail = d.results[0]["detail"]
    assert detail["branch"] == branch and detail["changed"] is True and re.fullmatch(r"[0-9a-f]{40}", detail["commit"])
    assert detail["commit"] != ref and detail["base_ref"] == ref and detail["exit_code"] == 0
    assert pub.calls == []  # legacy direct publication is closed, including missing tests
    assert detail["publish"]["code"] == "publication_checks_not_passed"
    assert b"+added" in artifact(tmp_path, d.results[0], "patch")        # the patch artifact is kept
    assert (path / "README.md").read_text() == "hello\n" and git(path, "branch", "--list", "mc/*") == ""




def test_research_is_unchanged_detached_no_commit_no_tests_no_publish(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    probe = probe_cli(monkeypatch, tmp_path, edit="print('the answer')")
    pub = RecordingPublisher()
    out, d = run(tmp_path, path, env_doc(ref, scope="research"), publisher=pub)
    assert json.loads(probe.read_text())["branch"] == "HEAD"              # detached, as before
    assert out["state"] == "completed" and pub.calls == []
    assert [a["kind"] for a in d.results[0]["artifacts"]] == ["output"]
    assert d.results[0]["detail"] == {"exit_code": 0, "base_ref": ref}
    assert output_of(tmp_path / "artifacts", d.results[0]["artifacts"])[0] == "the answer"


def test_a_build_that_changed_nothing_makes_no_commit(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, "print('nothing to do')")
    pub = RecordingPublisher()
    out, d = run(tmp_path, path, env_doc(ref), publisher=pub, test_command=PASSING)
    detail = d.results[0]["detail"]
    assert out["state"] == "completed" and pub.calls == []
    assert detail["changed"] is False and detail["commit"] is None
    assert detail["tests"]["note"] == "no_changes" and detail["publish"] == {"state": "skipped", "code": "no_changes"}


def test_workspace_branch_names_are_strict(tmp_path, mirror):
    path, ref = mirror
    rid = "0f3a9c2e-1111-4222-8333-444455556666"
    assert workspace.branch_name(rid, 3) == "mc/0f3a9c2e-g3"
    for bad in ("main", "mc/x", "mc/0f3a9c2e-g0", "mc/0f3a9c2e-g1/..", "-mc/0f3a9c2e-g1", "mc/0F3A9C2E-g1"):
        with pytest.raises(workspace.WorkspaceError):
            workspace.prepare(tmp_path / "ws", path, rid + "-g1", ref, branch=bad)
    with pytest.raises(workspace.WorkspaceError):
        workspace.branch_name("not-a-uuid-at-all", 1)


# ── the runner's own test run ───────────────────────────────────────────────────────────────────────────────────

def test_the_runners_test_run_is_recorded_when_it_passes(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    monkeypatch.setenv("GH_TOKEN", "must-not-reach-the-tests")
    fake_cli(monkeypatch, EDIT_AND_TEST)
    show = (sys.executable, "-c", "import os, sys; print('GH' if 'GH_TOKEN' in os.environ else 'clean', sys.argv[1:]); print('1 passed in 0.01s')")
    out, d = run(tmp_path, path, env_doc(ref), test_command=show)
    tests = d.results[0]["detail"]["tests"]
    assert out["state"] == "completed"
    assert tests["command"] == [*show, "tests/test_new.py"] and tests["exit_code"] == 0 and tests["timed_out"] is False
    assert "clean ['tests/test_new.py']" in tests["summary"] and tests["summary"].endswith("1 passed in 0.01s")
    assert isinstance(tests["duration_s"], float) and "note" not in tests
    recorded = json.loads(artifact(tmp_path, d.results[0], "tests"))
    assert recorded["exit_code"] == 0 and recorded["command"] == tests["command"]
    kinds = {a["kind"]: a for a in d.results[0]["artifacts"]}
    assert list(kinds) == ["output", "patch", "tests", "summary"] and kinds["tests"]["author"] == "runner"


def test_a_failing_test_run_is_reported_and_the_job_stays_completed(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_AND_TEST)
    pub = RecordingPublisher()
    out, d = run(tmp_path, path, env_doc(ref), test_command=FAILING, publisher=pub)
    assert out["state"] == "completed" and d.results[0]["status"] == "completed"
    assert d.results[0]["detail"]["tests"]["exit_code"] == 1
    assert "1 failed, 1 passed" in d.results[0]["detail"]["tests"]["summary"]
    assert pub.calls == []
    assert d.results[0]["detail"]["publish"]["code"] == "publication_checks_not_passed"


def test_a_test_run_past_its_timeout_is_stopped_and_recorded(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_AND_TEST)
    slow = (sys.executable, "-c", "import time; print('started', flush=True); time.sleep(60)")
    out, d = run(tmp_path, path, env_doc(ref), test_command=slow, test_timeout_s=0.5)
    tests = d.results[0]["detail"]["tests"]
    assert out["state"] == "completed" and tests["timed_out"] is True and tests["exit_code"] is None
    assert "started" in tests["summary"] and tests["duration_s"] < 30


def test_no_test_paths_found_is_said_plainly(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_README)
    out, d = run(tmp_path, path, env_doc(ref), test_command=FAILING)       # would fail if it ran
    tests = d.results[0]["detail"]["tests"]
    assert out["state"] == "completed"
    assert tests == {"command": None, "exit_code": None, "summary": "", "duration_s": 0.0, "timed_out": False,
                     "note": "no_tests_selected"}
    assert "Tests: not run (no_tests_selected)" in artifact(tmp_path, d.results[0], "summary").decode()


def test_a_test_command_that_cannot_start_is_recorded_not_raised(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_AND_TEST)
    out, d = run(tmp_path, path, env_doc(ref), test_command=(str(tmp_path / "no-such-python"), "-m", "pytest"))
    assert out["state"] == "completed" and d.results[0]["detail"]["tests"]["note"] == "test_command_unavailable"


def test_the_test_run_never_outlives_the_jobs_deadline(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_AND_TEST)
    clock = iter([NOW] * 3)
    late = NOW + timedelta(hours=2)
    out = runner.run_once(FakeDispatcher([env_doc(ref)]), cfg(tmp_path, path, test_command=FAILING, tick_s=5.0),
                          now=lambda: next(clock, late), sleep=lambda s: None)
    d_record = json.loads(next((tmp_path / "artifacts").glob("*.result.json")).read_text())
    if out["state"] == "completed":                                       # the agent finished before the deadline
        assert d_record["detail"]["tests"]["note"] == "deadline_reached"


def test_select_tests_takes_the_matching_directories_and_changed_test_files(tmp_path):
    for d in ("tests/mc_delegation_runner", "tests/guild", "tests/other"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "tests/other/test_x.py").write_text("")
    (tmp_path / "tests/mc_delegation_runner/test_y.py").write_text("")
    (tmp_path / "tests/other/helper.py").write_text("")
    changed = ["core/mc_delegation_runner/runner.py", "minimoi_portal/guild/x/y.py", "tests/other/test_x.py",
               "tests/mc_delegation_runner/test_y.py", "tests/other/helper.py", "tests/other/test_gone.py",
               "-p/evil.py", "../tests/other/test_x.py", "docs/readme.md", "README.md"]
    assert runner.select_tests(tmp_path, changed) == ["tests/mc_delegation_runner", "tests/guild", "tests/other/test_x.py"]
    assert runner.select_tests(tmp_path, ["README.md"]) == []
    assert runner.DEFAULT_TEST_COMMAND == (sys.executable, "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider")
    assert runner.RunnerConfig.__dataclass_fields__["test_timeout_s"].default == 600.0


def test_stop_during_the_test_run_ends_the_job_cancelled_and_publishes_nothing(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_AND_TEST)
    marker = tmp_path / "tests-started"
    slow = (sys.executable, "-c", f"import time; open({str(marker)!r}, 'w').write('1'); time.sleep(60)")
    d = FakeDispatcher([env_doc(ref)])
    d.cancel_requested = lambda request_id, generation: marker.exists()
    pub = RecordingPublisher()
    out, _ = run(tmp_path, path, None, dispatcher=d, test_command=slow, publisher=pub)
    assert out["state"] == "cancelled" and pub.calls == []
    detail = d.results[0]["detail"]
    assert detail["tests"]["note"] == "cancelled" and detail["publish"] == {"state": "skipped", "code": "not_completed"}


def test_a_lost_lease_during_the_test_run_posts_nothing_and_publishes_nothing(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_AND_TEST)
    marker = tmp_path / "tests-started"
    slow = (sys.executable, "-c", f"import time; open({str(marker)!r}, 'w').write('1'); time.sleep(60)")
    d = FakeDispatcher([env_doc(ref)])
    d.renew = lambda request_id, generation: not marker.exists()
    pub = RecordingPublisher()
    out, _ = run(tmp_path, path, None, dispatcher=d, test_command=slow, publisher=pub)
    assert out["state"] == "lease_lost" and d.results == [] and pub.calls == []


def test_the_runners_test_run_goes_on_through_a_short_outage(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_AND_TEST)
    marker = tmp_path / "tests-started"
    slow = (sys.executable, "-c", f"import time; open({str(marker)!r}, 'w').write('1'); time.sleep(0.6)")
    d, failed = FakeDispatcher([env_doc(ref)]), []
    def cancel(request_id, generation):
        if marker.exists() and len(failed) < 5:
            failed.append(1)
            raise ConnectionError("portal restarting")
        return False
    d.cancel_requested = cancel
    out, _ = run(tmp_path, path, None, dispatcher=d, test_command=slow)
    assert out["state"] == "completed" and len(failed) == 5 and d.results[0]["detail"]["tests"]["exit_code"] == 0


# ── publishing: only a completed build with a commit ────────────────────────────────────────────────────────────

def test_completed_build_also_refuses_legacy_publication(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    cases = (("exit1", "open('README.md','a').write('x\\n'); raise SystemExit(1)", {}, "failed"),
             ("sleep", "open('README.md','a').write('x\\n'); import time; time.sleep(30)", {"cancel_after": 2}, "cancelled"),
             ("nochange", "print('nothing')", {}, "completed"))
    for name, script, dargs, state in cases:
        fake_cli(monkeypatch, script)
        pub = RecordingPublisher()
        d = FakeDispatcher([env_doc(ref)], **dargs)
        out, _ = run(tmp_path / name, path, None, dispatcher=d, publisher=pub)
        assert out["state"] == state and pub.calls == [], name
        if state != "completed":                          # the runner's own steps never ran: no branch claims
            assert set(d.results[0]["detail"]) == {"exit_code", "base_ref"}, name
            assert {a["kind"] for a in d.results[0]["artifacts"]} == {"output", "patch"}, name
    fake_cli(monkeypatch, EDIT_README)
    pub = RecordingPublisher()
    out, d = run(tmp_path / "ok", path, env_doc(ref), publisher=pub)
    assert out["state"] == "completed" and pub.calls == []
    assert 'pr_url' not in d.results[0]['detail']
    assert d.results[0]['detail']['publish'] == {'state': 'refused', 'code': 'publication_checks_not_passed'}


def test_without_a_publisher_nothing_is_published_and_the_result_says_so(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_README)
    out, d = run(tmp_path, path, env_doc(ref))
    detail = d.results[0]["detail"]
    assert out["state"] == "completed" and "pr_url" not in detail
    assert detail["publish"] == {"state": "skipped", "code": "publisher_not_configured"}
    assert set(detail) == {"exit_code", "base_ref", "branch", "commit", "changed", "tests", "publish"}






# ── publish.Publisher itself ────────────────────────────────────────────────────────────────────────────────────

class Git:
    """``run`` for a Publisher: real git for the local steps, and a recorded, never-run push."""

    def __init__(self, push=(0, "", "")):
        self.calls, self.push = [], push

    def __call__(self, argv, *, cwd, env, timeout):
        self.calls.append({"argv": list(argv), "env": dict(env), "cwd": cwd})
        if "push" in argv:
            return self.push
        r = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr


class GitHub:
    """``http`` for a Publisher: one repository's pull requests, in memory."""

    def __init__(self, post_status=201, get_status=200):
        self.calls, self.pulls, self.post_status, self.get_status = [], [], post_status, get_status

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        if method == "GET":
            return self.get_status, list(self.pulls) if self.get_status == 200 else None
        doc = json.loads(body)
        if self.post_status != 201:
            return self.post_status, {"message": "refused " + TOKEN}
        self.pulls.append({"number": 41 + len(self.pulls), "head": {"ref": doc["head"]}, "draft": doc["draft"]})
        return 201, self.pulls[-1]

    def posts(self):
        return [c for c in self.calls if c["method"] == "POST"]


def a_built_workspace(tmp_path, mirror):
    path, ref = mirror
    rid = "0f3a9c2e-1111-4222-8333-444455556666"
    task = workspace.prepare(tmp_path / "ws", path, rid + "-g1", ref, branch="mc/0f3a9c2e-g1")
    (task / "README.md").write_text("hello\nmore\n")
    done = workspace.commit_all(task, ref, "Delegated build 0f3a9c2e-g1\n")
    return task, done["commit"]


def publisher(tmp_path, run=None, http=None, **over):
    return publish.Publisher("robertvanstedum/personal-ai-agents", lambda: TOKEN, run=run or Git(), http=http or GitHub(),
                             base_env=workspace.child_env, workdir=tmp_path, **over)














# ── the token end to end, and resume ────────────────────────────────────────────────────────────────────────────



def _crash_in(monkeypatch, where):
    class Crash(BaseException):
        pass
    real = runner._write_json

    def write(path, doc):
        if path.name.endswith(".stage.json") and doc.get("stage") == where[0] and where[1] == "before":
            raise Crash()
        real(path, doc)
        if path.name.endswith(".stage.json") and doc.get("stage") == where[0] and where[1] == "after":
            raise Crash()
    monkeypatch.setattr(runner, "_write_json", write)
    return Crash




# ── what the owner reads ────────────────────────────────────────────────────────────────────────────────────────

def test_the_answer_ends_with_the_fixed_footer(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_AND_TEST.replace("print('done')", "print('I changed one file.')"))
    out, d = run(tmp_path, path, env_doc(ref), publisher=RecordingPublisher(), test_command=PASSING)
    detail = d.results[0]["detail"]
    text, _ = output_of(tmp_path / "artifacts", d.results[0]["artifacts"])
    assert text == "\n".join(["I changed one file.", "", "--- Delegated build ---",
                              f"Branch: {detail['branch']}", f"Commit: {detail['commit']}", "Changed: yes",
                              f"Tests: {' '.join(PASSING)} tests/test_new.py | exit 0 | 2 passed in 0.01s",
                              "Pull request: not published: trusted_publisher_required"])


def test_the_footer_survives_an_answer_at_the_output_bound(tmp_path):
    (tmp_path / "t.output").write_bytes(("é" * OUTPUT_MAX).encode())
    footer = runner.build_footer({"branch": "mc/0f3a9c2e-g1", "commit": None, "changed": False,
                                  "tests": runner._no_tests("no_changes"),
                                  "publish": {"state": "skipped", "code": "no_changes"}})
    (tmp_path / "t.summary").write_text(footer)
    text, cost_seen = output_of(tmp_path, [{"kind": "output", "ref": "t.output"}, {"kind": "summary", "ref": "t.summary"}])
    assert text.endswith(footer) and len(text.encode()) <= OUTPUT_MAX and len(text) <= 64 * 1024 and cost_seen is None
    assert footer.splitlines() == ["--- Delegated build ---", "Branch: mc/0f3a9c2e-g1", "Commit: none", "Changed: no",
                                   "Tests: not run (no_changes)", "Pull request: not published: no_changes"]
    assert output_of(tmp_path, [{"kind": "summary", "ref": "t.summary"}])[0] == footer
    assert output_of(tmp_path, [{"kind": "summary", "ref": "../t.summary"}]) == (None, None)


def test_the_detail_always_fits_the_doors_bound(tmp_path, mirror):
    _, ref = mirror
    env = runner.env_mod.parse(env_doc(ref), allowed_repositories={"personal-ai-agents": "x"}, max_cost_usd=5.0, now=NOW)
    tests = {"command": [sys.executable, "-m", "pytest"] + ["tests/" + "p" * 400] * 20, "exit_code": 1,
             "summary": "\n".join("é\"\\ line %d " % i + "ü" * 90 for i in range(40))[-4000:], "duration_s": 3.2,
             "timed_out": False}
    build = {"branch": "mc/0f3a9c2e-g1", "commit": "a" * 40, "changed": True, "tests": tests,
             "publish": {"state": "published", "pr_url": "https://github.com/o/r/pull/7", "pr_number": 7}}
    detail = runner._detail(env, 0, build)
    assert len(json.dumps({**detail, "cost_usd": 4.9999})) <= 8192          # door.py: _small_json(detail, 8192)
    assert detail["tests"]["exit_code"] == 1 and detail["pr_url"].endswith("/pull/7")
    assert len(tests["summary"]) > len(detail["tests"]["summary"])          # cut from its start; the record keeps it all
    assert tests["summary"].endswith(detail["tests"]["summary"])


# ── command line, cap and installer ─────────────────────────────────────────────────────────────────────────────

def test_claude_code_may_run_a_fixed_list_in_a_build_and_still_cannot_push(tmp_path):
    c = commands.argv("claude-code", "build", "Do the thing.", tmp_path)
    assert c[:2] == ["claude", "-p"] and c[c.index("--permission-mode") + 1] == "acceptEdits"
    allowed = c[c.index("--allowedTools") + 1:c.index("--disallowedTools")]
    denied = c[c.index("--disallowedTools") + 1:]
    assert allowed == ["Bash(python -m pytest:*)", "Bash(python3 -m pytest:*)", "Bash(pytest:*)", "Bash(git add:*)",
                       "Bash(node --check:*)"]
    assert not any(a.startswith(("Bash(git status", "Bash(git diff", "Bash(git log", "Bash(git show")) for a in allowed)
    assert denied == ["Bash(git push:*)", "Bash(gh:*)", "WebFetch", "WebSearch", "Bash(curl:*)", "Bash(wget:*)"]
    assert not any(a in ("Bash", "Bash(*)", "Bash(git:*)", "Bash(git commit:*)") for a in allowed)
    assert "bypassPermissions" not in c and "--dangerously-skip-permissions" not in c
    prompt = c[2]
    assert prompt.startswith(commands.PREAMBLE) and prompt.endswith("Do the thing.")
    assert "Do not commit" in prompt and "pytest" in prompt and "real results" in prompt
    # the budget flag still binds after the lists (cost.ClaudeBudget)
    bound, _ = cost.ClaudeBudget().apply(c, {}, 5.0)
    assert bound[-2:] == ["--max-budget-usd", "5.00"]
    # research is exactly what it was
    assert commands.argv("claude-code", "research", "x", tmp_path) == [
        "claude", "-p", commands.PREAMBLE + "x", "--output-format", "json", "--permission-mode", "dontAsk",
        "--tools", "Read,Grep,Glob", "--allowedTools", "Read", "Grep", "Glob"]


def test_with_the_runners_test_interpreter_the_builder_runs_its_exact_pytest_and_installs_nothing(tmp_path):
    py = "/Users/someone/project/venv/bin/python"
    c = commands.argv("claude-code", "build", "Do the thing.", tmp_path, test_python=py)
    allowed = c[c.index("--allowedTools") + 1:c.index("--disallowedTools")]
    denied = c[c.index("--disallowedTools") + 1:]
    cmd = f"{py} -I -B {commands.BUILDER_PYTEST}"
    assert allowed[0] == f"Bash({cmd}:*)" and "Bash(git show:*)" not in allowed
    assert allowed == [f"Bash({cmd}:*)", "Bash(git add:*)", "Bash(node --check:*)"]
    assert set(commands.BUILD_DISALLOWED) < set(denied)
    assert {"Bash(pip:*)", "Bash(pip3:*)", "Bash(uv:*)", "Bash(python3 -m pip:*)", f"Bash({py} -m pip:*)"} <= set(denied)
    assert not any(a in ("Bash", "Bash(*)", "Bash(git:*)", "Bash(git fetch:*)", "Bash(git commit:*)") for a in allowed)
    assert not any(a.startswith(f"Bash({py} -B -m pytest") or a.startswith(f"Bash({py} -m") for a in allowed)
    assert not any("pip" in a or "uv" in a or "fetch" in a for a in allowed)
    prompt = c[2]
    assert f"`{cmd} <paths>`" in prompt and "no remote" in prompt and "git show" in prompt
    assert "Do not commit" in prompt and "real results" in prompt and prompt.endswith("Do the thing.")
    bound, _ = cost.ClaudeBudget().apply(c, {}, 5.0)
    assert bound[-2:] == ["--max-budget-usd", "5.00"]


def test_the_runner_hands_the_builder_its_own_test_interpreter(tmp_path, mirror, monkeypatch):
    path, ref = mirror
    fake_cli(monkeypatch, EDIT_README)
    seen, real = [], commands.argv
    monkeypatch.setattr(runner.commands, "argv", lambda *a, **kw: seen.append(kw.get("test_python")) or real(*a, **kw))
    run(tmp_path, path, env_doc(ref), test_command=PASSING)
    run(tmp_path / "second", path, env_doc(ref))
    assert seen == [PASSING[0], None]


@pytest.mark.parametrize("bad", [None, "", "python3", "venv/bin/python", "/a b/python", "/a/../b/python", "/a/$(x)/python",
                                 "/a/python;rm", "/a/py*"])
def test_a_test_interpreter_a_rule_cannot_hold_exactly_leaves_the_build_as_it_was(tmp_path, bad):
    assert commands.test_command(bad) is None
    assert commands.argv("claude-code", "build", "x", tmp_path, test_python=bad) == commands.argv("claude-code", "build", "x",
                                                                                                    tmp_path)


def test_research_ignores_the_test_interpreter(tmp_path):
    py = "/v/bin/python"
    for actor, scope in (("codex", "research"), ("claude-code", "research")):     # a Codex build uses it (10 Dec)
        assert commands.argv(actor, scope, "x", tmp_path, test_python=py) == commands.argv(actor, scope, "x", tmp_path)


def test_the_relay_caps_a_build_at_10_usd_and_research_at_2():
    from core.mc_delegation_dispatcher.relay import DelegationRelay
    seen = []

    class Store:
        def enqueue(self, **kw):
            seen.append(kw)
            return "accepted"
    relay = DelegationRelay(Store(), ref_for=lambda repo: "a" * 40)
    relay.start({"agent": "claude-code", "job_id": "j1", "task": "t", "scope": "build", "deadline_s": 1800})
    relay.start({"agent": "claude-code", "job_id": "j2", "task": "t", "scope": "research", "deadline_s": 1800})
    relay.start({"agent": "claude-code", "job_id": "j3", "task": "t"})
    relay.start({"agent": "codex", "job_id": "j4", "task": "t"})
    assert [(s["scope"], s["cost_cap_usd"], s["deadline_s"]) for s in seen] == [
        ("build", 10.0, 3600), ("research", 2.0, 1800), ("research", 2.0, 1800), ("research", 2.0, 1800)]
    assert relay.start({"agent": "codex", "job_id": "j5", "task": "t", "scope": "build"})[0] == "refused"






def test_the_installer_turns_builds_on_and_never_reads_a_publish_credential():
    text = (Path(__file__).resolve().parents[2] / "scripts" / "mc_host" / "install_delegation_runner.sh").read_text()
    assert "<string>--scopes</string><string>research,build</string>" in text
    assert "<string>--max-cost-usd</string><string>10</string>" in text
    assert "<string>--publish-repo</string><string>$PUBLISH_REPO</string>" in text
    assert "PUBLISH_REPO=robertvanstedum/personal-ai-agents" in text
    assert "<string>--publish-credential</string><string>$PUBLISH_CREDENTIAL</string>" in text
    assert 'PUBLISH_CREDENTIAL="${MINIMOI_PUBLISH_CREDENTIAL:-gh}"' in text
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert not any("gh auth" in line and "echo" not in line for line in code)       # the installer never asks gh
    touching = [line for line in code if "minimoi_delegation_publish" in line]
    assert touching and all("find-generic-password" in line and "-w" not in line.split() for line in touching)


def test_the_pull_request_title_is_the_approved_designs_title_not_the_briefs_header():
    """First live run, 27 Nov 2026: the title was the brief's fixed header line."""
    from types import SimpleNamespace
    from core.mc_delegation_runner import runner as R
    brief = ("Build task from Robert, started by his own yes in MiniMoi. Build the approved design below.\n\n"
             "--- Robert's message ---\nAdd the sentence.\n\n"
             "--- Approved design: Test sentence in supervision runbook (revision 1, sha256 " + "a" * 64 + ") ---\n# Design\n")
    env = SimpleNamespace(request_id="30ff5b4d-b96b-517f-85eb-5b0b3f9b250d", generation=1, brief=brief, ref="b" * 40)
    build = {"branch": "mc/30ff5b4d-g1", "commit": "c" * 40, "changed": True,
             "tests": {"command": None, "exit_code": None, "summary": "", "duration_s": 0.0, "timed_out": False,
                       "note": "no_tests_selected"}}
    title, body = R.pr_text(env, build)
    assert title == "Test sentence in supervision runbook (delegated build 30ff5b4d-g1)"
    assert "Draft: not reviewed, not merged." in body
    env.brief = "Plain first line\nmore"
    assert R.pr_text(env, build)[0] == "Plain first line (delegated build 30ff5b4d-g1)"


@pytest.mark.parametrize("edit,command,timeout,code", [
    (EDIT_AND_TEST, PASSING, 1, "trusted_publisher_required"),
    (EDIT_AND_TEST, FAILING, 1, "publication_checks_not_passed"),
    (EDIT_README, PASSING, 1, "publication_checks_not_passed"),
    (EDIT_AND_TEST, (sys.executable, "-c", "import time;time.sleep(5)"), .1, "publication_checks_not_passed"),
])
def test_legacy_worker_never_calls_publisher_even_for_draft(tmp_path, mirror, monkeypatch, edit, command, timeout, code):
    path, ref = mirror
    fake_cli(monkeypatch, edit)
    pub = RecordingPublisher()
    _, d = run(tmp_path, path, env_doc(ref), publisher=pub, test_command=command, test_timeout_s=timeout)
    assert pub.calls == []
    assert d.results[0]["detail"]["publish"] == {"state": "refused", "code": code}


@pytest.mark.parametrize("branch,commit", [("mc/0f3a9c2e-g1", "a"*40), ("main", None), (None, "HEAD")])
def test_legacy_publisher_refuses_before_any_credential_or_io(branch, commit):
    def forbidden(*args, **kwargs):
        raise AssertionError("must not consult credentials, git or HTTP")
    pub = publish.Publisher("o/r", forbidden, run=forbidden, http=forbidden)
    assert pub.publish("/unused", branch, title="t", body="b", commit=commit) == {
        "state": "refused", "code": "trusted_publisher_required"}


def test_cli_never_reads_owner_signin_for_legacy_publish(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("must not read owner sign-in")
    monkeypatch.setattr(cli.subprocess, "run", forbidden)
    assert cli._gh_token("dev") is None
    assert cli._keychain_publish_token("dev") is None
    pub = cli._publisher("o/r", "dev", sources={"gh": forbidden})
    assert pub.publish("/unused", "mc/0f3a9c2e-g1", title="t", body="b")["code"] == "trusted_publisher_required"


def test_offline_executor_environment_does_not_inherit_credentials_or_home(tmp_path, monkeypatch):
    from core.mc_delegation_runner.launch import offline_executor_env
    monkeypatch.setenv("GH_TOKEN", "synthetic-canary")
    monkeypatch.setenv("HOME", "/owner-home")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/owner-socket")
    env = offline_executor_env(tmp_path)
    assert env["HOME"] == str(tmp_path)
    assert not {"GH_TOKEN", "SSH_AUTH_SOCK", "AWS_ACCESS_KEY_ID", "PYTHONPATH"} & env.keys()
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
