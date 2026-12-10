"""scripts/ci/release_base.sh: the diff base for release classification must
survive a rebase and force-push (#256: "fatal: bad object <before-sha>")."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts/ci/release_base.sh"
ZERO = "0" * 40


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def _commit(cwd, name):
    (cwd / name).write_text(name)
    _git(cwd, "add", name)
    _git(cwd, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name)
    return _git(cwd, "rev-parse", "HEAD")


def _base(cwd, before, head="HEAD", base_ref=""):
    r = subprocess.run(["bash", str(SCRIPT), before, head, base_ref], cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout.strip(), r.stderr


def _clone(tmp_path):
    """origin with main (a, b) and a PR branch (c on b), then a clone like CI's."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _commit(origin, "a")
    b = _commit(origin, "b")
    _git(origin, "checkout", "-q", "-b", "pr")
    c = _commit(origin, "c")
    _git(origin, "checkout", "-q", "main")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    _git(clone, "checkout", "-q", "pr")
    return origin, clone, b, c


def test_a_reachable_before_is_used(tmp_path):
    _origin, clone, b, _c = _clone(tmp_path)
    assert _base(clone, b)[:2] == (0, b)


def test_an_unreachable_before_after_a_force_push_falls_back_to_the_merge_base(tmp_path):
    _origin, clone, b, _c = _clone(tmp_path)
    gone = "1234567890abcdef1234567890abcdef12345678"          # a pre-rebase head this clone never had
    code, out, err = _base(clone, gone, "HEAD", "main")
    assert (code, out) == (0, b) and "not in this clone" in err and "merge-base with origin/main" in err


def test_an_empty_or_zero_before_falls_back_too(tmp_path):
    _origin, clone, b, _c = _clone(tmp_path)
    assert _base(clone, "")[:2] == (0, b)
    assert _base(clone, ZERO, "HEAD", "main")[:2] == (0, b)


def test_a_push_to_main_with_an_empty_before_uses_head_parent(tmp_path):
    _origin, clone, _b, _c = _clone(tmp_path)
    _git(clone, "checkout", "-q", "main")
    a = _git(clone, "rev-parse", "HEAD^")
    code, out, err = _base(clone, "")
    assert (code, out) == (0, a) and "HEAD^" in err


def test_a_push_to_main_with_a_missing_before_is_a_full_release(tmp_path):
    """Main's history was rewritten: HEAD^ could hide changed services (PR #260 review)."""
    _origin, clone, _b, _c = _clone(tmp_path)
    _git(clone, "checkout", "-q", "main")
    code, out, err = _base(clone, "1234567890abcdef1234567890abcdef12345678")
    assert (code, out) == (3, "") and "full release" in err


def test_the_workflow_uses_the_script_and_never_diffs_the_raw_before():
    text = (REPO / ".github/workflows/deploy.yml").read_text()
    # A push's starting point is the last successful deploy when there is one (#518), else event.before; either way
    # it goes through release_base.sh, never straight into the diff.
    assert 'PUSH_BEFORE="${{ github.event.before }}"' in text
    assert 'BEFORE=$(bash scripts/ci/release_base.sh "$PUSH_BEFORE" "${{ github.sha }}" "${{ github.base_ref }}") || rc=$?' in text
    assert 'if [ "$rc" = 3 ]; then\n            echo "release_class=full"' in text
    assert '[ "$rc" = 0 ] || exit "$rc"' in text
    assert '\n          BEFORE="${{ github.event.before }}"' not in text
    assert 'git diff --name-only "${{ github.event.before }}"' not in text
    assert 'git diff --name-only "$BEFORE" "${{ github.sha }}"' in text


def _release_base_step(tmp_path, runs, jobs):
    """Run deploy.yml's own lines that choose the base, on a push to main, against a stand-in for ``gh``.

    main is a (deployed), b (its run failed or was cancelled), c (this push). ``runs`` lists the successful runs,
    newest first, as commit names, or is None when GitHub cannot be read; ``jobs`` gives each one's deploy job
    conclusion, or None when it cannot be read. Returns (return code, base commit name, the step's outputs)."""
    repo = tmp_path / "repo"
    (repo / "scripts/ci").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "scripts/ci/release_base.sh").write_text(SCRIPT.read_text())
    sha = {name: _commit(repo, name) for name in ("a", "b", "c")}
    listing = "exit 1" if runs is None else "printf '%s\\n' " + " ".join(f"{n}:{sha[n]}" for n in runs)
    cases = "".join(f"  */runs/{n}/jobs) " + ("echo '{\"message\": \"error\"}'; exit 1" if c is None else f"echo {c}") + " ;;\n"
                    for n, c in jobs.items())
    fake = tmp_path / "bin/gh"
    fake.parent.mkdir()
    fake.write_text(f'#!/bin/bash\ncase "$2" in\n  */workflows/*) {listing} ;;\n{cases}esac\n')
    fake.chmod(0o755)
    text = (REPO / ".github/workflows/deploy.yml").read_text()
    settings = "".join(line + "\n" for line in text.splitlines()
                       if line.strip().startswith(('ALL_SERVICES="', "FULL_STACKS=$'")))
    script = settings + text[text.index('          PUSH_BEFORE="${{ github.event.before }}"'):
                             text.index('          [ "$rc" = 0 ] || exit "$rc"')]
    for expression, value in {"github.event.before": sha["b"], "github.event_name": "push", "github.sha": sha["c"],
                              "github.repository": "o/r", "github.base_ref": ""}.items():
        script = script.replace("${{ " + expression + " }}", value)
    output = tmp_path / "output"
    done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script + 'echo "$rc ${BEFORE:-}"'],
                          cwd=repo, capture_output=True, text=True, check=True,
                          env={**os.environ, "PATH": f"{fake.parent}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(output)})
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {}
    if outputs.get("release_class") == "full":     # the step writes its full-release outputs and stops there
        return 3, None, outputs
    rc, _, before = done.stdout.splitlines()[-1].partition(" ")
    return int(rc), {value: key for key, value in sha.items()}.get(before), outputs


def test_a_failed_or_cancelled_runs_changes_are_still_counted(tmp_path):
    rc, base, _ = _release_base_step(tmp_path, ["a"], {"a": "success"})
    assert (rc, base) == (0, "a")                  # not b, the previous push: b never deployed


def test_an_unreadable_run_history_is_a_full_release_not_the_previous_push(tmp_path):
    assert _release_base_step(tmp_path, None, {})[:2] == (3, None)


def test_an_unreadable_history_also_builds_the_workers_image(tmp_path):
    """Nothing says what changed, so the workers cannot be left on their old image (PR 901 review)."""
    outputs = _release_base_step(tmp_path, None, {})[2]
    assert (outputs["rooms_worker_image"], outputs["guildhall"]) == ("true", "true")
    assert outputs["stacks"] == "main guildhall" and "portal" in outputs["services"]


def test_unreadable_jobs_never_move_the_base_forward(tmp_path):
    assert _release_base_step(tmp_path / "older", ["b", "a"], {"b": None, "a": "success"})[:2] == (0, "a")
    assert _release_base_step(tmp_path / "none", ["b", "a"], {"b": None, "a": None})[:2] == (3, None)


def test_a_readable_history_with_no_deploy_still_uses_the_previous_push(tmp_path):
    assert _release_base_step(tmp_path, ["b"], {"b": "skipped"})[:2] == (0, "b")


def test_the_script_itself_redeploys_nothing():
    import sys
    sys.path.insert(0, str(REPO / "scripts/ci"))
    from classify_release import classify
    assert classify(["scripts/ci/release_base.sh"]) == ("documents", ())


def test_pr_update_compares_all_branch_commits_not_only_latest_push(tmp_path):
    _origin, clone, base, previous_head = _clone(tmp_path)
    latest = _commit(clone, 'd')
    code, out, _err = _base(clone, previous_head, latest, 'main')
    assert (code, out) == (0, base)
    assert _git(clone, 'diff', '--name-only', out, latest).splitlines() == ['c', 'd']


def test_pr_merge_commit_compares_against_target_branch(tmp_path):
    _origin, clone, base, previous_head = _clone(tmp_path)
    _commit(clone, 'd')
    _git(clone, 'checkout', '-q', 'main')
    _git(clone, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '--no-ff', '-qm', 'PR test merge', 'pr')
    code, out, _err = _base(clone, previous_head, 'HEAD', 'main')
    assert (code, out) == (0, base)
    assert _git(clone, 'diff', '--name-only', out, 'HEAD').splitlines() == ['c', 'd']


def test_pr_without_its_target_ref_requires_full_classification(tmp_path):
    _origin, clone, _base_sha, previous_head = _clone(tmp_path)
    _commit(clone, 'd')
    code, out, err = _base(clone, previous_head, 'HEAD', 'missing-target')
    assert (code, out) == (3, '')
    assert 'full release' in err
