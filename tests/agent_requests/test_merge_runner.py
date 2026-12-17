"""The merge runner acts only on exactly what was approved, once, and never into main. GitHub is a stand-in here."""
import json

import pytest

from scripts.mc_host import merge_runner as mr

SHA = "b" * 40
REPO = "robertvanstedum/personal-ai-agents"
TARGET = f"{REPO}#12@{SHA}>feature-base"


class Hub:
    def __init__(self, merge=(0, 201, ""), **pr):
        self.pr = {"state": "OPEN", "isDraft": False, "baseRefName": "feature-base", "headRefOid": SHA, **pr}
        self.merge, self.calls = merge, []

    def __call__(self, args):
        self.calls.append(args)
        if args[:2] == ["repo", "view"]:
            return 0, json.dumps({"defaultBranchRef": {"name": "main"}}), ""
        if args[:2] == ["pr", "view"]:
            return (0, json.dumps(self.pr), "") if self.pr else (1, "", "boom")
        code, status, error = self.merge
        if code == 0:
            self.pr["state"] = "MERGED"
        return code, f"HTTP/2.0 {status} Text\nX: y\n\n{{}}" if status else "", error

    @property
    def merges(self):
        return [a for a in self.calls if a[0] == "api"]


def _run(hub, target=TARGET, stands=True):
    started = []
    return (*mr.carry_out(target, lambda: started.append(1) or stands, hub), started)


def test_merges_exactly_the_approved_commit_into_the_approved_branch_and_nothing_more():
    hub = Hub()
    assert _run(hub) == ("done", "Merged.", [1])
    (sent,) = hub.merges
    assert sent[:5] == ["api", "-i", "--method", "POST", f"repos/{REPO}/merges"]
    assert f"base=feature-base" in sent and f"head={SHA}" in sent           # named in the request itself


@pytest.mark.parametrize("target,pr", [
    (f"{REPO}#12@{SHA}>main", {"baseRefName": "main"}),
    (f"{REPO}#12@{SHA}>refs/heads/main", {"baseRefName": "refs/heads/main"}),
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


def test_nothing_is_sent_when_the_approval_no_longer_stands():
    hub = Hub()
    assert _run(hub, stands=False)[0] == "skipped" and not hub.merges


@pytest.mark.parametrize("merge,outcome", [
    ((0, 204, ""), "done"),
    ((1, 409, "gh: Merge conflict (HTTP 409)"), "failed"),
    ((1, 403, "gh: Resource not accessible (HTTP 403)"), "failed"),
    ((1, None, "Post: read: connection reset by peer"), "held"),    # it may have arrived: never offered again
    ((1, None, "gh: proxy said (HTTP 409)"), "held"),               # words are not a status
    ((1, 502, "gh: Server Error (HTTP 502)"), "held"),
    ((0, None, ""), "held"),
    ((None, None, ""), "held"),
])
def test_only_a_clear_no_from_github_counts_as_not_done(merge, outcome):
    assert _run(Hub(merge=merge))[0] == outcome


def test_a_result_from_before_any_start_does_not_carry_the_execution(tmp_path):
    hub, portal = Hub(isDraft=True), Portal(_effect())
    mr.Runner(str(tmp_path), portal, hub).step()
    assert portal.results[0]["outcome"] == "failed" and portal.results[0]["execution"] == mr.NO_RUN


def _effect():
    return {"work": "0f0f0f0f-0000-0000-0000-000000000001", "no": 4, "approval_no": 5, "target": TARGET, "digest": "d"}


class Portal:
    def __init__(self, effect, fail_results=0, stands=True):
        self.effect, self.fail_results, self.stands, self.results = effect, fail_results, stands, []

    def __call__(self, body):
        if body["phase"] == "effect_claim":
            return {"effect": self.effect}
        if body["phase"] == "effect_start":
            return {"ok": self.stands}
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


def test_after_a_stop_mid_merge_it_only_looks_and_a_broken_note_stops_nothing(tmp_path):
    hub, portal = Hub(), Portal(None)
    runner = mr.Runner(str(tmp_path), portal, hub)
    (tmp_path / "broken.json").write_text("{")
    runner._save({**_effect(), "execution": "e", "started": True})
    runner.step()
    assert not hub.merges and portal.results[0]["outcome"] == "held"


def test_a_lost_go_ahead_is_not_acted_on_later(tmp_path):
    hub, portal = Hub(), Portal(None, stands=False)          # asked before; the portal will not say yes twice
    runner = mr.Runner(str(tmp_path), portal, hub)
    runner._save({**_effect(), "execution": "e", "asked": True})
    runner.step()
    assert not hub.merges and [r["outcome"] for r in portal.results] == ["held"]


def test_an_unstarted_note_asks_again_before_acting(tmp_path):
    hub, portal = Hub(), Portal(None, stands=False)
    runner = mr.Runner(str(tmp_path), portal, hub)
    runner._save({**_effect(), "execution": "e"})           # saved, then the Mac slept past the approval
    runner.step()
    assert not hub.merges and not portal.results


@pytest.mark.parametrize("wanted,pr,detail", [
    ({"repo": "someone/else", "number": 3}, {}, "may not merge"),
    ({"repo": REPO, "number": "3; rm -rf /"}, {}, "may not merge"),
    ({"repo": REPO, "number": 3}, {"state": "CLOSED"}, "not open"),
])
def test_a_lookup_reads_nothing_it_should_not(wanted, pr, detail):
    hub = Hub(**pr)
    got = mr.look_up({"key": "r-1", **wanted}, hub)
    assert detail in got["detail"] and not got["commit"] and not hub.merges


def test_a_lookup_returns_the_commit_and_branch_and_changes_nothing():
    hub = Hub()
    got = mr.look_up({"key": "r-1", "repo": REPO, "number": 12}, hub)
    assert (got["commit"], got["branch"], got["detail"]) == (SHA, "feature-base", "") and not hub.merges
