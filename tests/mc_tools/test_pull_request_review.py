"""A pull request review carries the diff and head commit from GitHub (chain break 18, 9 Dec)."""
import json

from core.mc_tools import github_api as G
from core.mc_tools.service import _pull_request_named

SHA = "a" * 40


class Resp:
    def __init__(self, code, body):
        self.status_code, self._body = code, body
        self.content = json.dumps(body).encode()
        self.headers = {}

    def json(self):
        return self._body


def reader(routes, token="tok-secret"):
    calls = []

    def get(url, **kw):
        calls.append((url, kw.get("params"), kw.get("headers", {}).get("Authorization")))
        for suffix, resp in routes.items():
            if url.endswith(suffix):
                return resp
        return Resp(404, {})
    r = G.GitHubRepoReader(get, token=token)
    return r, calls


PR = {"title": "Snooze button", "html_url": "https://github.com/x/pull/867", "state": "open", "changed_files": 2,
      "head": {"sha": SHA, "ref": "claude/snooze"}, "base": {"ref": "main"}}
FILES = [{"filename": "a.py", "status": "modified", "additions": 1, "deletions": 0, "patch": "@@ -1 +1 @@\n-x\n+y"},
         {"filename": "img.png", "status": "added", "additions": 0, "deletions": 0}]


def test_the_pr_is_named_once_in_words_or_not_at_all():
    assert _pull_request_named("review PR 867 please") == 867
    assert _pull_request_named("pull request #867, see https://github.com/o/r/pull/867") == 867
    assert _pull_request_named("PR 867 and PR 868") is None and _pull_request_named("no pull here") is None


def test_the_diff_and_head_commit_come_back_and_the_token_never_does():
    r, calls = reader({"/pulls/867": Resp(200, PR), "/pulls/867/files": Resp(200, FILES)})
    state, meta, text = G.pull_diff(r, 867)
    assert state == "ok" and meta["head_sha"] == SHA and meta["head_ref"] == "claude/snooze" and meta["files_shown"] == 2
    assert "diff --git a/a.py b/a.py" in text and "+y" in text and "no textual patch" in text and not meta["cut"]
    assert all(u.startswith(G.API + "/repos/robertvanstedum/personal-ai-agents/pulls/867") for u, _, _ in calls)
    assert "tok-secret" not in text + json.dumps(meta)


def test_a_large_diff_is_cut_and_says_so_and_a_missing_pr_sends_nothing(monkeypatch):
    monkeypatch.setattr(G, "PR_DIFF_MAX", 120)
    r, _ = reader({"/pulls/867": Resp(200, PR), "/pulls/867/files": Resp(200, FILES * 5)})
    state, meta, text = G.pull_diff(r, 867)
    assert state == "ok" and meta["cut"] and meta["files_shown"] < meta["files_total"] and len(text.encode()) <= 120
    r, _ = reader({})
    assert G.pull_diff(r, 867) == ("not_found", None, "")
    assert G.pull_diff(r, True)[0] == "path_invalid" and G.pull_diff(r, -1)[0] == "path_invalid"


def test_the_build_reply_says_master_craftsman_reports_back_only_when_woken(monkeypatch):
    from core.mc_tools.proposals import _after_build
    monkeypatch.delenv("MINIMOI_MC_WAKE", raising=False)
    assert "not told" in _after_build()
    monkeypatch.setenv("MINIMOI_MC_WAKE", "1")
    assert "reports on it here by itself" in _after_build()


def test_the_owners_words_naming_one_pr_send_its_diff_and_a_pasted_handoff_wins():
    from types import SimpleNamespace
    from core.mc_tools.service import ToolService
    r, _ = reader({"/pulls/870": Resp(200, {**PR, "title": "Hot fix"}), "/pulls/870/files": Resp(200, FILES)})
    fake = SimpleNamespace(github_api=r, agent_ask=SimpleNamespace(scrub=lambda t: t), _github_taint=lambda caller, b: b)
    b, att, words = ToolService._pr_attachment(fake, None, "b", "Ask Claude Code to review PR #870 independently")
    assert att["name"] == "pr-870-aaaaaaaaaaaa.diff" and "diff --git a/a.py" in att["text"] and SHA in att["text"]
    assert "went with it" in words
    assert ToolService._pr_attachment(fake, None, "b", "review it please")[1] is None
    assert ToolService._pr_attachment(fake, None, "b", "PR 870 or PR 869?")[1] is None
    from minimoi_portal.guild_ui.mc_tools_wiring import AgentAsker
    sent = []
    asks = SimpleNamespace(ask=lambda conv, note, nid, to, attachment=None: sent.append(attachment) or [], words=lambda made: "ok")
    AgentAsker(asks)("c-1", "review PR 870", "n-1", ["claude-code"], pr_attachment=att)
    AgentAsker(asks, handoffs=lambda cid, text: {"name": "handoff.md", "text": "pasted"})("c-1", "x", "n-1", ["grok"], pr_attachment=att)
    assert sent[0] is att and sent[1]["name"] == "handoff.md"
