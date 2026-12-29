"""29 Dec 2026 (issue 1034): a pull request's diff on a work thread is cut to what one message holds, and says so.

Before: the diff is fetched up to 60 KiB, one thread message holds 16,000 characters, and the whole ask was refused as too
long. A result on the thread route also carried no "attached" fact, so MC's words could say "No diff went with it" when
one did. A pasted hand-off is still never cut."""
from types import SimpleNamespace

import pytest

from minimoi_portal.guild_ui import cos_delivery, work_delegation, work_threads as wt

PR = "pr-1033-0123456789ab.diff"


class Store:
    def __init__(self):
        self.posted = []

    def open(self, *a):
        return {"work": "w-1"}

    def member(self, *a):
        return {}

    def post(self, work, actor, command, kind, body, target=None, request_kind="ask", **kw):
        self.posted.append(body)
        return {"work": work, "no": len(self.posted), "created": True, "ref": "T-12345678"}


@pytest.fixture
def store(monkeypatch):
    s = Store()
    monkeypatch.setattr(wt, "client", lambda: s)
    monkeypatch.setattr(wt, "find", lambda cid, store=None: None)
    monkeypatch.setattr(wt, "_state", lambda store, work: "open")
    monkeypatch.setattr(wt.release, "refusal", lambda who: None)
    monkeypatch.setattr(work_delegation, "refusal", lambda: None)
    monkeypatch.setattr(cos_delivery, "return_binding", lambda *a: None)
    monkeypatch.setenv("MINIMOI_WORK_THREADS", "test")
    return s


def svc():
    return SimpleNamespace(scrub=lambda t: t, listening=lambda who: True, root="/nowhere", link_base=None)


def ask(attachment):
    who = next(iter(wt.AGENTS))
    return who, wt.ask(svc(), {"id": "c-1"}, {"text": "Please review PR 1033."}, "n-1", [who], attachment=attachment)


def test_a_long_pull_request_diff_is_cut_to_fit_and_says_so(store):
    who, made = ask({"name": PR, "text": "HEAD commit 0123456789ab\n" + "+line\n" * 9000})
    assert made[0]["ok"] is True and made[0]["attached"] == {"name": PR, "bytes": made[0]["attached"]["bytes"], "cut": True}
    body = store.posted[0]
    assert len(body) <= wt.BODY_MAX and body.endswith(wt.DIFF_CUT) and "HEAD commit 0123456789ab" in body
    assert "cut to fit one thread message" in wt.words(made)


def test_a_short_diff_goes_whole_and_the_result_says_what_went(store):
    who, made = ask({"name": PR, "text": "+one line\n"})
    assert made[0]["attached"] == {"name": PR, "bytes": 10}
    assert store.posted[0].endswith("+one line\n") and "cut to fit" not in wt.words(made)


def test_a_pasted_hand_off_that_is_too_long_is_still_refused_whole(store):
    who, made = ask({"name": "handoff.md", "text": "x" * 20000})
    assert made[0]["ok"] is False and "Nothing" not in store.posted and store.posted == []
    assert "longer than one thread message" in made[0]["error"]


def test_an_ask_with_no_attachment_carries_no_attached_fact(store):
    who, made = ask(None)
    assert made[0]["ok"] is True and "attached" not in made[0]
