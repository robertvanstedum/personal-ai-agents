"""Ticket 959 / annex 60A R3 and R6: the All work list at volume. Pure: no database, no page."""
from jinja2 import Environment, FileSystemLoader
from pathlib import Path

from minimoi_portal.guild_ui import work_threads


def _work(n, state="open", needs=False, day="2026-12-10", title=None, decision=None):
    return {"ref": f"T-{n:08x}", "title": title or f"Thing {n}", "state": state, "at": f"{day}T10:00:00+00:00",
            "needs_owner": needs, "decision": decision, "conversation": f"c-{n:012x}"}


def _many():
    works = [_work(i, "open", needs=(i < 12)) for i in range(12)]
    works += [_work(100 + i, "concluded", day="2026-11-%02d" % (1 + i % 28), decision="Shipped the thing" if i % 10 == 0 else None)
              for i in range(300)]
    works += [_work(1000 + i, "stopped", title=f"Stopped {i}") for i in range(20)]
    return works


def test_waiting_is_always_first_and_complete_whatever_the_filter_or_page():
    works = _many()
    for kw in ({}, {"q": "zzz-nothing"}, {"state": "concluded"}, {"since": "2027-01-01"}, {"page": 3}, {"page": 99}):
        got = work_threads.browse(works, **kw)
        assert len(got["waiting"]) == 12 and got["counts"]["waiting"] == 12
        assert all(w["needs_owner"] for w in got["waiting"])


def test_paging_covers_every_other_thread_once():
    works = _many()
    seen = []
    first = work_threads.browse(works)
    assert first["size"] == 50 and first["pages"] == 7
    for page in range(1, first["pages"] + 1):
        seen += [w["ref"] for w in work_threads.browse(works, page=page)["rows"]]
    others = [w["ref"] for w in works if not w["needs_owner"]]
    assert sorted(seen) == sorted(others) and len(seen) == len(set(seen))


def test_search_state_and_dates():
    works = _many()
    assert [w["title"] for w in work_threads.browse(works, q="stopped 7")["rows"]] == ["Stopped 7"]
    assert work_threads.browse(works, q="t-00000064")["rows"][0]["ref"] == "T-00000064"     # by label
    assert len(work_threads.browse(works, q="shipped the thing")["rows"]) == 30             # by conclusion
    assert {w["state"] for w in work_threads.browse(works, state="stopped", size=200)["rows"]} == {"stopped"}
    nov = work_threads.browse(works, since="2026-11-01", until="2026-11-30", size=200)
    assert nov["matched"] == 312 and nov["pages"] == 2          # 300 in November, plus the 12 that always show
    assert work_threads.browse(works, since="2026-12-01", state="concluded")["rows"] == []
    assert work_threads.browse(works, state="rubbish")["counts"]["all"] == len(works)       # an unknown state is ignored
    assert work_threads.browse(works, since="not a date")["matched"] == len(works)          # so is a bad date


def test_counts_ignore_filters_and_waiting_only_hides_the_rest():
    works = _many()
    got = work_threads.browse(works, q="zzz")
    assert got["counts"] == {"waiting": 12, "all": 332, "open": 12, "stopped": 20, "concluded": 300}
    only = work_threads.browse(works, waiting=True)
    assert only["rows"] == [] and len(only["waiting"]) == 12


def test_the_database_limit_is_said_not_hidden():
    assert work_threads.browse(_many())["capped"] is (len(_many()) >= work_threads.LIST_MAX)


def test_the_list_renders_with_paging_links_and_a_clear_empty_state():
    env = Environment(loader=FileSystemLoader(str(Path(work_threads.__file__).parent / "templates")), autoescape=True)
    t = env.get_template("guild_floor/_work_list_body.html")
    url = lambda name, **kw: f"/x/{name}?" + "&".join(f"{k}={v}" for k, v in kw.items())
    html = t.render(result=work_threads.browse(_many(), page=2), filters={"q": "", "state": "", "since": "", "until": "", "waiting": ""},
                    qs={}, url_for=url)
    assert "Waiting for you · 12" in html and "page 2 of 7" in html and "Newer" in html and "Older" in html
    empty = t.render(result=work_threads.browse(_many(), q="zzz"), filters={"q": "zzz", "state": "", "since": "", "until": "", "waiting": ""},
                     qs={"q": "zzz"}, url_for=url)
    assert "Waiting for you · 12" in empty                       # nothing matches, and what waits is still there
    failed = t.render(result=None, filters={}, qs={}, url_for=url)
    assert "could not be read" in failed


class _NoStep7:
    def works_page(self, *a, **k):
        err = RuntimeError("function work_threads.list_page_v1 does not exist")
        err.pgcode = "42883"
        raise err

    def works(self, actor, limit):
        return [{"ref": "T-1", "title": "One", "state": "open", "at": "2026-12-10T10:00:00+00:00", "needs_owner": True,
                 "decision": None, "source_kind": "conversation", "source_key": "c-1"}]


def test_the_page_falls_back_to_the_short_list_before_the_database_has_step_7(monkeypatch):
    monkeypatch.setattr(work_threads, "client", lambda: _NoStep7())
    got = work_threads.page_of()
    assert got["full"] is False and [w["ref"] for w in got["waiting"]] == ["T-1"]
    assert work_threads.waiting_count(max_age=0) == 1


def test_any_other_database_error_is_not_hidden(monkeypatch):
    class Broken:
        def works_page(self, *a, **k):
            raise RuntimeError("connection lost")
    monkeypatch.setattr(work_threads, "client", lambda: Broken())
    try:
        work_threads.page_of()
    except RuntimeError:
        return
    raise AssertionError("a real failure was swallowed")


def test_unavailable_questions_leave_work_visible_without_a_false_count(monkeypatch):
    class Unavailable(_NoStep7):
        def pending(self, actor):
            raise OSError("offline")

    monkeypatch.setattr(work_threads, "client", lambda: Unavailable())
    page = work_threads.page_of(root="test")
    assert page["questions_incomplete"] and page["waiting"][0]["ref"] == "T-1"
    assert work_threads.waiting_count(max_age=0, root="test") is None


def test_unreadable_request_does_not_pin_or_hide_other_threads(monkeypatch):
    class Store:
        def pending(self, actor):
            return [{"target": "codex", "work": w, "no": n, "source_key": "c"} for n, w in enumerate(("x", "y"))]

    monkeypatch.setattr(work_threads, "client", lambda: Store())
    valid = {"request": {"from": "mc", "to": "codex", "conversation_id": "c"},
             "closed": None, "needs_you": {"actor": "codex"}}
    reads = iter([None, ("id", valid)])
    monkeypatch.setattr(work_threads, "_inspect_request", lambda root, rid: next(reads))
    assert work_threads._owner_questions("test") == ({"y"}, True)
