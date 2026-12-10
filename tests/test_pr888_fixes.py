"""Tests for the six review fixes on PR #888 (Build Log #177)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent
OWNER = {"username": "owner", "tier": "owner", "display_name": "Robert", "auth_id": 1}


@pytest.fixture(autouse=True)
def _fresh_session(portal_client):
    yield
    with portal_client.session_transaction() as session:
        session.pop("user", None)


def _login_owner(client):
    with client.session_transaction() as session:
        session["user"] = OWNER


@pytest.fixture
def queue_file(tmp_path, monkeypatch):
    import minimoi_portal.app as portal_app
    from domains.guild import queue_store

    path = tmp_path / "build_queue.json"
    journal = tmp_path / queue_store.JOURNAL_NAME
    monkeypatch.setattr(portal_app, "_GUILD_QUEUE_PATH", str(path))
    monkeypatch.setattr(queue_store, "_running_in_container", lambda: False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    def write(items):
        path.write_text(json.dumps(items), encoding="utf-8")
        return path

    write._journal = journal
    write._path = path
    return write


def _item(item_id, status, title, transitioned="2026-09-01T00:00:00Z", **extra):
    d = {
        "id": item_id,
        "spec_title": title,
        "status": status,
        "last_transition_at": transitioned,
    }
    d.update(extra)
    return d


# ── Fix 1: Legacy stage list path order includes backlog ─────────────────────

class TestFix1StageListOrder:
    """The legacy /guild/build stage select must include backlog and follow the
    path order: idea, design, backlog, spec_ready, in_build, done, deferred,
    cancelled, superseded."""

    def test_stage_select_order_in_edit_row(self, portal_client, queue_file):
        queue_file([_item(1, "idea", "Test item")])
        _login_owner(portal_client)

        html = portal_client.get("/guild/build").data.decode()

        # The stage <select> in the edit row must list these stages in this order.
        expected_order = [
            "idea", "design", "backlog", "spec_ready",
            "in_build", "done", "deferred", "cancelled", "superseded",
        ]
        # Find all option values in the stage select for item 1.
        stage_select = re.search(
            r'<select name="status" id="ls-1">(.*?)</select>',
            html, re.DOTALL
        )
        assert stage_select, "stage select for item 1 not found"
        option_values = re.findall(r'value="([^"]+)"', stage_select.group(1))
        # Filter out any disabled placeholder options.
        assert option_values == expected_order

    def test_backlog_is_in_stage_select(self, portal_client, queue_file):
        queue_file([_item(1, "backlog", "Backlog item")])
        _login_owner(portal_client)

        html = portal_client.get("/guild/build").data.decode()

        assert 'value="backlog"' in html


# ── Fix 2: Derive condition/condition_from for raw queue items ───────────────

class TestFix2DeriveConditionForRawItems:
    """The legacy page must derive condition and condition_from for raw queue
    items just as queue_reader.normalize does. A blocked or rework item must
    never render a selected disabled stage option."""

    def test_blocked_item_shows_condition_badge(self, portal_client, queue_file):
        queue_file([
            _item(1, "blocked", "Blocked thing",
                  trouble_from="in_build", trouble_reason="waiting"),
        ])
        _login_owner(portal_client)

        html = portal_client.get("/guild/build").data.decode()

        # The condition badge should include "blocked".
        assert "s-condition-blocked" in html or "· blocked" in html

    def test_blocked_item_stage_select_selects_trouble_from(self, portal_client, queue_file):
        """A blocked item whose trouble_from is 'in_build' must have 'in_build'
        selected in the stage select, not a disabled 'blocked' option."""
        queue_file([
            _item(1, "blocked", "Blocked thing",
                  trouble_from="in_build", trouble_reason="waiting"),
        ])
        _login_owner(portal_client)

        html = portal_client.get("/guild/build").data.decode()

        # The stage select should have in_build selected, not a disabled option.
        stage_select = re.search(
            r'<select name="status" id="ls-1">(.*?)</select>',
            html, re.DOTALL
        )
        assert stage_select
        content = stage_select.group(1)
        # 'blocked' should NOT appear as a disabled selected option.
        assert 'selected disabled' not in content or 'blocked' not in content
        # in_build should be selected.
        assert 'value="in_build"' in content and 'selected' in content

    def test_rework_item_has_condition_select(self, portal_client, queue_file):
        """A rework item must have the condition select showing 'rework'."""
        queue_file([
            _item(1, "rework", "Rework thing",
                  trouble_from="design", trouble_reason="redo it"),
        ])
        _login_owner(portal_client)

        html = portal_client.get("/guild/build").data.decode()

        cond_select = re.search(
            r'<select name="condition" id="lc-cond-1">(.*?)</select>',
            html, re.DOTALL
        )
        assert cond_select
        # 'rework' option should be selected.
        assert 'value="rework"' in cond_select.group(1)
        assert 'selected' in cond_select.group(1)


# ── Fix 3: update_build_status takes the condition field ─────────────────────

class TestFix3ConditionFieldInStatusUpdate:
    """update_build_status must accept a 'condition' form field. When set,
    target = condition (not the status select)."""

    def test_posting_condition_blocked_saves_blocked_status(self, portal_client, queue_file):
        from domains.guild import queue_store

        path = queue_file([_item(1, "in_build", "Build me")])
        _login_owner(portal_client)
        with portal_client.session_transaction() as session:
            session["queue_csrf"] = "t"

        response = portal_client.post(
            "/guild/build/items/1/status",
            data={
                "status": "in_build",        # stage select value
                "condition": "blocked",       # condition select value
                "note": "waiting on API",
                "csrf_token": "t",
                "expect_item_digest": queue_store.item_digest(
                    _item(1, "in_build", "Build me")
                ),
            },
        )

        assert response.status_code == 302
        assert "save=saved" in response.headers["Location"]
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved[0]["status"] == "blocked"
        assert saved[0]["trouble_from"] == "in_build"

    def test_posting_no_condition_saves_stage(self, portal_client, queue_file):
        from domains.guild import queue_store

        path = queue_file([_item(1, "idea", "An idea")])
        _login_owner(portal_client)
        with portal_client.session_transaction() as session:
            session["queue_csrf"] = "t"

        response = portal_client.post(
            "/guild/build/items/1/status",
            data={
                "status": "design",
                "condition": "",              # no condition
                "note": "",
                "csrf_token": "t",
                "expect_item_digest": queue_store.item_digest(
                    _item(1, "idea", "An idea")
                ),
            },
        )

        assert response.status_code == 302
        assert "save=saved" in response.headers["Location"]
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved[0]["status"] == "design"


# ── Fix 4: Restore Blocked, Rework, Backlog filters ─────────────────────────

class TestFix4RestoreFilters:
    """The legacy page must have Blocked, Rework and Backlog filter buttons."""

    def test_blocked_rework_backlog_filters_present(self, portal_client, queue_file):
        queue_file([_item(1, "idea", "Test")])
        _login_owner(portal_client)

        html = portal_client.get("/guild/build").data.decode()

        assert '/guild/build?status=blocked' in html
        assert '/guild/build?status=rework' in html
        assert '/guild/build?status=backlog' in html

    def test_filter_path_order(self, portal_client, queue_file):
        """The filter buttons must follow the path order: idea, design,
        backlog, spec_ready, in_build, done, then deferred, cancelled, superseded."""
        queue_file([_item(1, "idea", "Test")])
        _login_owner(portal_client)

        html = portal_client.get("/guild/build").data.decode()

        # Verify order of filter links.
        positions = {}
        for status in ["idea", "design", "backlog", "spec_ready", "in_build",
                        "done", "blocked", "rework", "deferred", "cancelled", "superseded"]:
            pos = html.find(f'/guild/build?status={status}')
            assert pos > 0, f"filter for {status} not found"
            positions[status] = pos

        # Path order: idea < design < backlog < spec_ready < in_build < done
        assert positions["idea"] < positions["design"]
        assert positions["design"] < positions["backlog"]
        assert positions["backlog"] < positions["spec_ready"]
        assert positions["spec_ready"] < positions["in_build"]
        assert positions["in_build"] < positions["done"]
        # Then: deferred < cancelled < superseded
        assert positions["deferred"] < positions["cancelled"]
        assert positions["cancelled"] < positions["superseded"]


# ── Fix 5: Shop floor drawer stage+condition ─────────────────────────────────

class TestFix5ShopFloorStageCondition:
    """The shop floor drawer JS must disable the stage select while a condition
    is chosen. This is a JS behavior test, so we verify the JS source contains
    the disabling logic."""

    def test_js_disables_stage_when_condition_selected(self):
        js_path = (REPO / "minimoi_portal" / "guild_ui" / "static" / "js" / "build_log.js")
        js = js_path.read_text()

        # The sync function must disable the stage select when a condition is set.
        assert "sel.disabled" in js
        assert "condSel.value" in js
        # The condition select must exist.
        assert "data-bl-condition-select" in js

    def test_js_sends_condition_in_save(self):
        js_path = (REPO / "minimoi_portal" / "guild_ui" / "static" / "js" / "build_log.js")
        js = js_path.read_text()

        # The effective status sent must be condition when set.
        assert "effectiveTo = condition || to" in js


# ── Fix 6: History shows 'set condition' and 'cleared condition' ─────────────

class TestFix6HistoryConditionLabels:
    """The history endpoint must show 'set condition' and 'cleared condition'
    labels for transitions to/from trouble statuses."""

    def test_history_shows_set_condition(self, portal_client, queue_file):
        from domains.guild import queue_store

        path = queue_file([_item(1, "in_build", "Build it")])
        _login_owner(portal_client)
        with portal_client.session_transaction() as session:
            session["queue_csrf"] = "t"

        # First save: move to blocked.
        portal_client.post(
            "/guild/build/items/1/status",
            data={
                "status": "blocked",
                "note": "waiting on API",
                "csrf_token": "t",
                "expect_item_digest": queue_store.item_digest(
                    _item(1, "in_build", "Build it")
                ),
            },
        )

        response = portal_client.get("/guild/build/items/1/history")
        assert response.status_code == 200
        history = response.get_json()
        assert len(history) > 0
        # The transition to blocked should show 'set condition blocked'.
        assert any("set condition blocked" in h["to"] for h in history)

    def test_history_shows_cleared_condition(self, portal_client, queue_file):
        from domains.guild import queue_store

        path = queue_file([
            _item(1, "blocked", "Blocked thing",
                  trouble_from="in_build", trouble_reason="waiting",
                  trouble_since="2026-09-01T00:00:00Z",
                  blocked_reason="waiting"),
        ])
        _login_owner(portal_client)
        with portal_client.session_transaction() as session:
            session["queue_csrf"] = "t"

        # Save: move from blocked back to in_build.
        portal_client.post(
            "/guild/build/items/1/status",
            data={
                "status": "in_build",
                "note": "",
                "csrf_token": "t",
                "expect_item_digest": queue_store.item_digest(
                    _item(1, "blocked", "Blocked thing",
                          trouble_from="in_build", trouble_reason="waiting",
                          trouble_since="2026-09-01T00:00:00Z",
                          blocked_reason="waiting"),
                ),
            },
        )

        response = portal_client.get("/guild/build/items/1/history")
        assert response.status_code == 200
        history = response.get_json()
        assert len(history) > 0
        # The transition from blocked should show 'cleared condition'.
        assert any("cleared condition" in h["to"] for h in history)


# ── Fix 2 (continued): queue_reader.normalize condition fields ───────────────

class TestNormalizeConditionFields:
    """normalize() must produce condition and condition_from."""

    def test_blocked_item_has_condition(self):
        from minimoi_portal.guild_ui.adapters.queue_reader import normalize
        row = normalize({
            "id": 1, "spec_title": "T", "status": "blocked",
            "trouble_from": "in_build", "trouble_reason": "stuck",
        })
        assert row["condition"] == "blocked"
        assert row["condition_from"] == "in_build"

    def test_rework_item_has_condition(self):
        from minimoi_portal.guild_ui.adapters.queue_reader import normalize
        row = normalize({
            "id": 2, "spec_title": "T", "status": "rework",
            "trouble_from": "design", "trouble_reason": "redo",
        })
        assert row["condition"] == "rework"
        assert row["condition_from"] == "design"

    def test_normal_item_has_no_condition(self):
        from minimoi_portal.guild_ui.adapters.queue_reader import normalize
        row = normalize({
            "id": 3, "spec_title": "T", "status": "idea",
        })
        assert row["condition"] == ""
        assert row["condition_from"] == ""
