"""The merge runner acts only on exactly what was approved, once, and never into main. GitHub is a stand-in here."""
import json

import pytest

from scripts.mc_host import merge_runner as mr

SHA = "b" * 40
REPO = "robertvanstedum/personal-ai-agents"
TARGET = f"{REPO}#12@{SHA}>feature-base"


class Hub:
    def __init__(self, merge=(0, ""), **pr):
        self.pr = {"state": "OPEN", "isDraft": False, "baseRefName": "feature-base", "headRefOid": SHA, **pr}
        self.merge, self.calls = merge, []

    def __call__(self, args):
        self.calls.append(args)
        if args[:2] == ["repo", "view"]:
            return 0, json.dumps({"defaultBranchRef": {"name": "main"}}), ""
        if args[:2] == ["pr", "view"]:
            return (0, json.dumps(self.pr), "") if self.pr else (1, "", "boom")
        code, error = self.merge
        if code == 0:
            self.pr["state"] = "MERGED"
        return code, "", error

    @property
    def merges(self):
        return [a for a in self.calls if a[:2] == ["pr", "merge"]]


def _run(hub, target=TARGET):
    started = []
    return (*mr.carry_out(target, lambda: started.append(1), hub), started)


def test_merges_exactly_the_approved_commit_and_nothing_more():
    hub = Hub()
    assert _run(hub) == ("done", "Merged.", [1])
    assert hub.merges == [["pr", "merge", "12", "--repo", REPO, "--merge", "--match-head-commit", SHA]]


@pytest.mark.parametrize("target,pr", [
    (f"{REPO}#12@{SHA}>main", {"baseRefName": "main"}),
    (f"someone/else#12@{SHA}>feature-base", {}),
    ("nonsense", {}),
    (TARGET, {"headRefOid": "c" * 40}),
    (TARGET, {"baseRefName": "main"}),
    (TARGET, {"state": "CLOSED"}),
    (TARGET, {"isDraft": True}),
])
def test_anything_different_from_what_was_approved_is_refused_without_trying(target, pr):
    hub = Hub(**pr)
    outcome, words, started = _run(hub, target)
    assert outcome == "failed" and not hub.merges and not started and words


def test_a_refusal_by_github_is_not_done_and_no_answer_is_unknown():
    assert _run(Hub(merge=(1, "Pull request is not mergeable")))[:2] == \
        ("failed", "GitHub refused it: Pull request is not mergeable")
    assert _run(Hub(merge=(None, "")))[0] == "held"


def _effect():
    return {"work": "0f0f0f0f-0000-0000-0000-000000000001", "no": 4, "approval_no": 5, "target": TARGET, "digest": "d"}


class Portal:
    def __init__(self, effect, fail_results=0):
        self.effect, self.fail_results, self.results = effect, fail_results, []

    def __call__(self, body):
        if body["phase"] == "effect_claim":
            return {"effect": self.effect}
        if self.fail_results:
            self.fail_results -= 1
            raise OSError("no network")
        self.results.append(body)
        return {"ok": True}


def test_one_approval_is_carried_out_once_even_when_the_report_is_lost_or_the_claim_repeats(tmp_path):
    hub, portal = Hub(), Portal(_effect(), fail_results=1)
    runner = mr.Runner(str(tmp_path), portal, hub)
    with pytest.raises(OSError):
        runner.step()
    assert len(hub.merges) == 1 and not portal.results
    runner.step()                                  # reports from its note; the same claim offered again does nothing
    runner.step()
    assert len(hub.merges) == 1 and [r["outcome"] for r in portal.results] == ["done"]


def test_after_a_stop_mid_merge_it_only_looks(tmp_path):
    hub, portal = Hub(), Portal(None)
    runner = mr.Runner(str(tmp_path), portal, hub)
    runner._save({**_effect(), "started": True})
    runner.step()
    assert not hub.merges and portal.results[0]["outcome"] == "held"
