"""Build Log item 177 (PRs 888, 889 and the cross-review fixes): the legacy
/guild/build page under the stage + condition model.

Every save test renders the page first and posts the form the browser would
post: the digest, CSRF token and idempotency key the HTML actually contains,
and the option each select has selected (a disabled option is never posted).
"""
from __future__ import annotations

import html as html_lib
import json
import re
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent
OWNER = {"username": "owner", "tier": "owner", "display_name": "Robert", "auth_id": 1}
STAGES = ["idea", "design", "backlog", "spec_ready", "in_build", "done", "deferred", "cancelled", "superseded"]


@pytest.fixture(autouse=True)
def _fresh_session(portal_client):
    yield
    with portal_client.session_transaction() as session:
        session.pop("user", None)
        session.pop("queue_csrf", None)


def _login_owner(client):
    with client.session_transaction() as session:
        session["user"] = OWNER


@pytest.fixture
def queue_file(tmp_path, monkeypatch):
    import minimoi_portal.app as portal_app
    from domains.guild import queue_store

    path = tmp_path / "build_queue.json"
    monkeypatch.setattr(portal_app, "_GUILD_QUEUE_PATH", str(path))
    monkeypatch.setattr(queue_store, "_running_in_container", lambda: False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    def write(items):
        path.write_text(json.dumps(items), encoding="utf-8")
        return path

    write.path = path
    write.journal = tmp_path / queue_store.JOURNAL_NAME
    return write


def _item(item_id, status, title="Item", transitioned="2026-09-01T00:00:00Z", **extra):
    d = {"id": item_id, "spec_title": title, "status": status, "last_transition_at": transitioned}
    d.update(extra)
    return d


def _stored(path, item_id=1):
    return next(i for i in json.loads(path.read_text(encoding="utf-8")) if i["id"] == item_id)


def _page(client, query=""):
    _login_owner(client)
    r = client.get("/guild/build" + query)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def _form(page, item_id, action):
    """The fields a browser would post from one of the row's forms."""
    m = re.search(rf'<form method="POST" action="/guild/build/items/{item_id}/{action}"[^>]*>(.*?)</form>',
                  page, re.DOTALL)
    assert m, f"{action} form for #{item_id} not found"
    body = m.group(1)
    fields = {}
    for tag in re.findall(r"<input\b[^>]*>", body):
        name = re.search(r'name="([^"]+)"', tag)
        value = re.search(r'value="([^"]*)"', tag)
        if name:
            fields[name.group(1)] = html_lib.unescape(value.group(1)) if value else ""
    for name, options in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', body, re.DOTALL):
        opts = re.findall(r"<option\b([^>]*)>", options)
        assert not any("disabled" in o for o in opts), f"{name}: a disabled option is never posted"
        chosen = next((o for o in opts if re.search(r"\bselected\b", o)), opts[0] if opts else None)
        fields[name] = html_lib.unescape(re.search(r'value="([^"]*)"', chosen).group(1)) if chosen else ""
    return fields


def _post(client, item_id, action, fields, referrer="http://localhost/guild/build?status=all"):
    r = client.post(f"/guild/build/items/{item_id}/{action}", data=fields, headers={"Referer": referrer})
    assert r.status_code == 302
    return r.headers["Location"]


def _journal_count(queue_file):
    return len(queue_file.journal.read_text().splitlines()) if queue_file.journal.exists() else 0


# ── Blocking 1: the digest the page renders matches the stored item ──────────

class TestRenderedDigest:
    def test_status_save_with_the_rendered_digest(self, portal_client, queue_file):
        path = queue_file([_item(1, "idea")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        fields["status"] = "design"
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        assert _stored(path)["status"] == "design"

    def test_rendered_digest_of_a_blocked_item_is_the_stored_items_digest(self, portal_client, queue_file):
        from domains.guild import queue_store
        item = _item(1, "blocked", trouble_from="in_build", trouble_reason="waiting", blocked_reason="waiting",
                     trouble_since="2026-09-01T00:00:00Z", github_issue=41)
        queue_file([item])
        page = _page(portal_client, "?status=all")
        for action in ("status", "comment", "edit"):
            assert _form(page, 1, action)["expect_item_digest"] == queue_store.item_digest(item)

    def test_comment_with_the_rendered_digest(self, portal_client, queue_file):
        path = queue_file([_item(1, "blocked", trouble_from="in_build", trouble_reason="waiting")])
        fields = _form(_page(portal_client, "?status=all"), 1, "comment")
        fields["comment"] = "Asked Robert"
        assert "save=saved" in _post(portal_client, 1, "comment", fields)
        assert _stored(path)["comments"][0]["text"] == "Asked Robert"
        assert _stored(path)["status"] == "blocked"

    def test_edit_with_the_rendered_digest(self, portal_client, queue_file):
        path = queue_file([_item(1, "rework", trouble_from="design", trouble_reason="redo")])
        fields = _form(_page(portal_client, "?status=all"), 1, "edit")
        fields["github_issue"] = "#52"
        assert "save=saved" in _post(portal_client, 1, "edit", fields)
        assert _stored(path)["github_issue"] == "#52"

    def test_the_page_never_adds_keys_to_the_stored_item(self, portal_client, queue_file):
        path = queue_file([_item(1, "blocked", trouble_from="in_build", trouble_reason="w")])
        before = path.read_text()
        _page(portal_client, "?status=all")
        assert path.read_text() == before


# ── Saves under the condition model ──────────────────────────────────────────

class TestStatusSaves:
    def test_unblock_clears_the_condition_and_returns_to_the_stage(self, portal_client, queue_file):
        path = queue_file([_item(1, "blocked", trouble_from="in_build", trouble_reason="waiting",
                                 blocked_reason="waiting", trouble_since="2026-09-01T00:00:00Z")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        assert fields["status"] == "in_build" and fields["condition"] == "blocked"
        assert fields["note"] == "waiting"                     # the current reason is prefilled
        fields["condition"] = ""
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        saved = _stored(path)
        assert saved["status"] == "in_build"
        assert not any(k in saved for k in ("trouble_from", "trouble_reason", "trouble_since"))

    def test_rework_save_records_the_stage(self, portal_client, queue_file):
        path = queue_file([_item(1, "in_build")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        fields.update(condition="rework", note="tests fail")
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        saved = _stored(path)
        assert (saved["status"], saved["trouble_from"], saved["trouble_reason"]) == ("rework", "in_build", "tests fail")

    def test_rework_without_a_reason_is_refused(self, portal_client, queue_file):
        path = queue_file([_item(1, "in_build")])
        before = path.read_text()
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        fields.update(condition="rework", note="")
        assert "save=invalid" in _post(portal_client, 1, "status", fields)
        assert path.read_text() == before

    def test_backlog_item_preselects_backlog_and_saves(self, portal_client, queue_file):
        path = queue_file([_item(1, "backlog")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        assert fields["status"] == "backlog" and fields["condition"] == ""
        fields["status"] = "spec_ready"
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        assert _stored(path)["status"] == "spec_ready"

    def test_stage_change_with_a_new_condition_keeps_both(self, portal_client, queue_file):
        path = queue_file([_item(1, "in_build")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        fields.update(status="spec_ready", condition="blocked", note="needs a decision")
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        saved = _stored(path)
        assert (saved["status"], saved["trouble_from"]) == ("blocked", "spec_ready")

    def test_stage_change_while_the_condition_holds(self, portal_client, queue_file):
        path = queue_file([_item(1, "blocked", trouble_from="in_build", trouble_reason="waiting",
                                 blocked_reason="waiting", trouble_since="2026-09-01T00:00:00Z")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        fields["status"] = "design"                            # condition and reason left as rendered
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        saved = _stored(path)
        assert (saved["status"], saved["trouble_from"], saved["trouble_reason"]) == ("blocked", "design", "waiting")
        assert saved["trouble_since"] == "2026-09-01T00:00:00Z"

    def test_an_unchanged_save_writes_nothing(self, portal_client, queue_file):
        path = queue_file([_item(1, "blocked", trouble_from="in_build", trouble_reason="waiting",
                                 blocked_reason="waiting", trouble_since="2026-09-01T00:00:00Z")])
        before = path.read_text()
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        assert "save=unchanged" in _post(portal_client, 1, "status", fields)
        assert path.read_text() == before and _journal_count(queue_file) == 0

    def test_an_unchanged_plain_save_keeps_last_transition_at(self, portal_client, queue_file):
        path = queue_file([_item(1, "design")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        assert "save=unchanged" in _post(portal_client, 1, "status", fields)
        assert _stored(path)["last_transition_at"] == "2026-09-01T00:00:00Z"


# ── Blocking 4: a trouble row with no recorded stage ─────────────────────────

class TestMissingTroubleFrom:
    def _page_and_form(self, client, queue_file):
        path = queue_file([_item(1, "blocked", blocked_reason="old reason")])
        page = _page(client, "?status=all")
        return path, page, _form(page, 1, "status")

    def test_the_stage_select_asks_for_a_stage(self, portal_client, queue_file):
        _, page, fields = self._page_and_form(portal_client, queue_file)
        assert fields["status"] == "" and fields["condition"] == "blocked"
        assert "Choose a stage" in page and "data-stage-missing" in page
        assert 'selected disabled' not in page

    def test_clearing_without_a_stage_is_refused_with_a_clear_message(self, portal_client, queue_file):
        path, _, fields = self._page_and_form(portal_client, queue_file)
        before = path.read_text()
        fields["condition"] = ""
        location = _post(portal_client, 1, "status", fields)
        assert "save=pick_stage" in location
        assert path.read_text() == before                      # never silently written as idea
        banner = portal_client.get(location.replace("http://localhost", "")).get_data(as_text=True)
        assert "Choose a stage for #1" in banner

    def test_clearing_with_a_chosen_stage_saves_it(self, portal_client, queue_file):
        path, _, fields = self._page_and_form(portal_client, queue_file)
        fields.update(condition="", status="design")
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        assert _stored(path)["status"] == "design"

    def test_keeping_the_condition_and_choosing_a_stage_records_it(self, portal_client, queue_file):
        path, _, fields = self._page_and_form(portal_client, queue_file)
        assert fields["note"] == "old reason"
        fields["status"] = "in_build"
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        saved = _stored(path)
        assert (saved["status"], saved["trouble_from"]) == ("blocked", "in_build")

    def test_the_badge_shows_the_condition_alone(self, portal_client, queue_file):
        _, page, _ = self._page_and_form(portal_client, queue_file)
        badge = re.search(r'<span class="status-badge[^"]*"[^>]*>\s*(.*?)\s*</span>', page, re.DOTALL).group(1)
        assert badge == "blocked"


# ── Smaller findings on the legacy page ──────────────────────────────────────

class TestLegacyDisplay:
    def test_stage_badge_is_stage_then_condition(self, portal_client, queue_file):
        queue_file([_item(1, "blocked", trouble_from="in_build", trouble_reason="w")])
        page = _page(portal_client, "?status=all")
        badge = re.search(r'<span class="status-badge[^"]*"[^>]*>\s*(.*?)\s*</span>', page, re.DOTALL).group(1)
        assert re.sub(r"\s+", " ", badge) == "in build · blocked"
        assert "blocked · blocked" not in page

    def test_stage_select_order(self, portal_client, queue_file):
        queue_file([_item(1, "idea")])
        page = _page(portal_client, "?status=all")
        select = re.search(r'<select name="status" id="ls-1">(.*?)</select>', page, re.DOTALL).group(1)
        assert re.findall(r'value="([^"]*)"', select) == STAGES

    def test_filter_order_done_then_deferred(self, portal_client, queue_file):
        queue_file([_item(1, "idea")])
        page = _page(portal_client)
        order = [s for s in re.findall(r'href="/guild/build\?status=([a-z_]+)"', page) if s != "all"]
        assert order == STAGES + ["blocked", "rework"]

    def test_stage_filter_includes_items_held_there_by_a_condition(self, portal_client, queue_file):
        queue_file([_item(1, "in_build", "Plain build"), _item(2, "blocked", "Held build", trouble_from="in_build",
                                                              trouble_reason="w"),
                    _item(3, "blocked", "Held design", trouble_from="design", trouble_reason="w")])
        page = _page(portal_client, "?status=in_build")
        assert "Plain build" in page and "Held build" in page and "Held design" not in page
        page = _page(portal_client, "?status=blocked")
        assert "Held build" in page and "Held design" in page and "Plain build" not in page

    def test_new_spec_offers_the_full_stage_list(self, portal_client, queue_file):
        queue_file([])
        page = _page(portal_client)
        form = re.search(r'<form method="POST" action="/guild/build/items/new">(.*?)</form>', page, re.DOTALL).group(1)
        assert re.findall(r'<option value="([^"]+)"', form) == [
            "idea", "design", "backlog", "spec_ready", "in_build", "deferred", "cancelled"]

    def test_one_updated_column_with_the_date(self, portal_client, queue_file):
        queue_file([_item(1, "idea", transitioned="2026-09-03T10:00:00Z")])
        page = _page(portal_client, "?status=all")
        assert page.count("<th>Updated</th>") == 1 and "<th>Age</th>" not in page
        assert "2026-09-03" in page


class TestIssueLinks:
    @pytest.mark.parametrize("value", [41, "41", "#41", "https://github.com/robertvanstedum/personal-ai-agents/issues/41"])
    def test_this_repositorys_issue_is_linked_as_number(self, portal_client, queue_file, value):
        queue_file([_item(1, "idea", github_issue=value)])
        page = _page(portal_client, "?status=all")
        assert re.search(r'<a href="https://github.com/robertvanstedum/personal-ai-agents/issues/41"\s+target="_blank"'
                         r' rel="noopener noreferrer" class="gh-badge">#41</a>', page)
        assert "issues/https" not in page

    @pytest.mark.parametrize("value", ["https://github.com/someone/else/issues/41", "see the thread", "#41a"])
    def test_anything_else_is_text_not_a_link(self, portal_client, queue_file, value):
        queue_file([_item(1, "idea", github_issue=value)])
        page = _page(portal_client, "?status=all")
        assert 'class="gh-badge"' not in page
        assert html_lib.escape(value) in page or value in page

    def test_issue_link_rules(self):
        from minimoi_portal.guild_ui.adapters.queue_reader import issue_link
        want = {"href": "https://github.com/robertvanstedum/personal-ai-agents/issues/41", "label": "#41"}
        assert issue_link(41) == issue_link("41") == issue_link("#41") == issue_link(" #41 ") == want
        assert issue_link("https://github.com/robertvanstedum/personal-ai-agents/issues/41") == want
        for bad in (None, "", 0, "0", True, "https://github.com/x/y/issues/41", "41 and 42", 4.5,
                    "https://github.com/robertvanstedum/personal-ai-agents/pull/41"):
            assert issue_link(bad) is None


class TestSpecLink:
    def test_a_working_file_is_never_linked_to_github(self):
        from minimoi_portal.guild_ui.adapters import queue_reader
        from minimoi_portal.guild_ui import references

        class FakePath:
            def relative_to(self, root):
                return Path("_working/private_notes.md")

        original = references.resolve
        references.resolve = lambda ref: FakePath()
        try:
            assert queue_reader.spec_github("private_notes.md") is None
        finally:
            references.resolve = original


# ── History ──────────────────────────────────────────────────────────────────

class TestHistory:
    def _csrf_post(self, client, path_item, fields):
        return _post(client, 1, path_item, fields)

    def test_status_comment_and_edit_rows_are_readable_text(self, portal_client, queue_file):
        queue_file([_item(1, "in_build", github_issue="#4")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        fields.update(condition="blocked", note="waiting on API")
        assert "save=saved" in _post(portal_client, 1, "status", fields)
        fields = _form(_page(portal_client, "?status=all"), 1, "edit")
        fields["github_issue"] = "#5"
        assert "save=saved" in _post(portal_client, 1, "edit", fields)
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        fields["condition"] = ""
        assert "save=saved" in _post(portal_client, 1, "status", fields)

        r = portal_client.get("/guild/build/items/1/history")
        assert r.status_code == 200
        rows = r.get_json()
        whats = [h["what"] for h in rows]
        assert whats[0] == "set condition blocked (stage in build)"
        assert whats[1] == 'Edited: github issue "#4" → github issue "#5"'
        assert whats[2] == "cleared condition blocked · in build"
        assert all(isinstance(w, str) and "{" not in w and "object" not in w for w in whats)
        assert rows[0]["reason"] == "waiting on API" and rows[0]["by"] == "owner"

    def test_an_unreadable_journal_is_an_error_not_empty(self, portal_client, queue_file, monkeypatch):
        from domains.guild import queue_store
        queue_file([_item(1, "idea")])

        def boom(self, item_id):
            raise OSError("journal unreadable")

        monkeypatch.setattr(queue_store.QueueStore, "item_journal", boom)
        _login_owner(portal_client)
        r = portal_client.get("/guild/build/items/1/history")
        assert r.status_code == 503 and r.get_json()["error"] == "unreadable"

    def test_the_page_renders_history_as_text(self, portal_client, queue_file):
        queue_file([_item(1, "idea")])
        page = _page(portal_client, "?status=all")
        script = page[page.index("function loadLogHistory"):]
        assert "innerHTML" not in script and "textContent" in script
        assert "no transitions yet" not in script


# ── Second review of PR 891 ─────────────────────────────────────────────────

class TestSecondReview:
    def test_same_key_with_another_stage_is_refused_not_answered_with_the_first_receipt(
            self, portal_client, queue_file):
        path = queue_file([_item(1, "blocked", trouble_from="in_build", trouble_reason="waiting",
                                 blocked_reason="waiting", trouble_since="2026-09-01T00:00:00Z")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        first = dict(fields, status="design")
        assert "save=saved" in _post(portal_client, 1, "status", first)
        assert _stored(path)["trouble_from"] == "design"
        # The same rendered form (same key, old digest) resubmitted with another stage.
        before = path.read_text()
        again = dict(fields, status="spec_ready")
        assert "save=idempotency_mismatch" in _post(portal_client, 1, "status", again)
        assert path.read_text() == before and _stored(path)["trouble_from"] == "design"
        # The identical request is a repeat: the first receipt, nothing written twice.
        location = _post(portal_client, 1, "status", first)
        assert "save=saved" in location and path.read_text() == before

    def test_same_key_with_another_condition_is_refused(self, portal_client, queue_file):
        path = queue_file([_item(1, "in_build")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        assert "save=saved" in _post(portal_client, 1, "status", dict(fields, condition="blocked", note="w"))
        before = path.read_text()
        assert "save=idempotency_mismatch" in _post(portal_client, 1, "status",
                                                   dict(fields, condition="rework", note="w"))
        assert path.read_text() == before

    def test_unknown_status_without_a_stage_gets_an_accurate_message(self, portal_client, queue_file):
        path = queue_file([_item(1, "shipped")])
        before = path.read_text()
        page = _page(portal_client, "?status=all")
        fields = _form(page, 1, "status")
        assert fields["status"] == "" and fields["condition"] == ""
        assert "stage is not one the page knows" in page
        location = _post(portal_client, 1, "status", fields)
        assert "save=pick_stage_unknown" in location and path.read_text() == before
        banner = portal_client.get(location.replace("http://localhost", "")).get_data(as_text=True)
        assert "its stored status is not a stage the page knows" in banner
        assert "never recorded" not in banner
        assert "save=saved" in _post(portal_client, 1, "status", dict(_form(_page(portal_client, "?status=all"),
                                                                             1, "status"), status="backlog"))
        assert _stored(path)["status"] == "backlog"


# ── Third review of PR 891 ──────────────────────────────────────────────────

class TestThirdReview:
    @pytest.mark.parametrize("condition", ["blocked", "rework"])
    def test_condition_on_an_unknown_status_without_a_stage_is_refused(self, portal_client, queue_file, condition):
        path = queue_file([_item(1, "shipped")])
        before = path.read_text()
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        assert fields["status"] == ""                         # left on "Choose a stage"
        location = _post(portal_client, 1, "status", dict(fields, condition=condition, note="why"))
        assert "save=pick_stage_unknown" in location
        assert path.read_text() == before and _journal_count(queue_file) == 0

    def test_condition_on_an_unknown_status_with_a_stage_records_the_stage(self, portal_client, queue_file):
        path = queue_file([_item(1, "shipped")])
        fields = _form(_page(portal_client, "?status=all"), 1, "status")
        assert "save=saved" in _post(portal_client, 1, "status",
                                     dict(fields, condition="blocked", note="why", status="in_build"))
        saved = _stored(path)
        assert (saved["status"], saved["trouble_from"]) == ("blocked", "in_build")


# ── Reader ───────────────────────────────────────────────────────────────────

class TestNormalizeConditionFields:
    def test_blocked_item_has_condition_and_stage(self):
        from minimoi_portal.guild_ui.adapters.queue_reader import normalize
        row = normalize({"id": 1, "spec_title": "T", "status": "blocked", "trouble_from": "in_build",
                         "trouble_reason": "stuck", "github_issue": "#7"})
        assert (row["condition"], row["condition_from"], row["stage"]) == ("blocked", "in_build", "in_build")
        assert row["github_link"]["label"] == "#7"

    def test_missing_or_odd_trouble_from_is_blank(self):
        from minimoi_portal.guild_ui.adapters.queue_reader import normalize
        for tf in (None, "", "blocked", "shipped"):
            row = normalize({"id": 2, "spec_title": "T", "status": "rework", "trouble_from": tf})
            assert row["condition"] == "rework" and row["condition_from"] == "" and row["stage"] == ""

    def test_normal_item_has_no_condition(self):
        from minimoi_portal.guild_ui.adapters.queue_reader import normalize
        row = normalize({"id": 3, "spec_title": "T", "status": "idea"})
        assert (row["condition"], row["condition_from"], row["stage"]) == ("", "", "idea")
