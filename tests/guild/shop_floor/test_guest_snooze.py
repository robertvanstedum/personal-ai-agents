"""Snooze a pending guest request on /guild/operate (#821, migration 011).

The owner's Snooze button sets guild.guest_requests.snoozed_until; Chief of Staff's hourly guest reminder (Loop G)
skips the request until then. Before migration 011 is applied the column is missing: the page hides Snooze, the route
says so, and the reminder runs without the snooze filter, as before.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from floor_helpers import load_portal  # noqa: F401


class _MissingColumn(Exception):
    pgcode = "42703"


def _pending(**extra):
    row = {"id": 5, "name": "Ana", "email": "ana@example.com", "reason": "", "domain": "portuguese",
           "requested_at": datetime(2026, 12, 1, tzinfo=timezone.utc), "status": "requested", "actioned_at": None}
    row.update(extra)
    return row


def _wire(portal, monkeypatch, *, rows=None, missing_column=False):
    module = portal.module
    queries, executes = [], []

    def query(sql, params=None):
        queries.append(sql)
        if missing_column and "snoozed_until" in sql:
            raise _MissingColumn("column snoozed_until does not exist")
        return [dict(r) for r in (rows or [])]

    def execute(sql, params=None, **_kw):
        executes.append((sql, params))
        if missing_column and "snoozed_until" in sql:
            raise _MissingColumn("column snoozed_until does not exist")

    monkeypatch.setattr(module, "_guild_db_query", query)
    monkeypatch.setattr(module, "_guild_db_execute", execute)
    monkeypatch.setattr(module._auth, "list_guests", lambda: [])
    monkeypatch.setattr(module._auth, "load_reset_requests", lambda: [])

    class _Ops:
        def json(self):
            return {"state": "ok"}

    monkeypatch.setattr(module._requests, "get", lambda *a, **k: _Ops())
    return queries, executes


def _token(client):
    """The form token the Operate page puts in its owner forms (the build queue's, shared by the Guild pages)."""
    with client.session_transaction() as sess:
        sess.setdefault("queue_csrf", "t0ken-for-tests")
        return sess["queue_csrf"]


# ── the Operate page ────────────────────────────────────────────────────────

def test_pending_request_shows_snooze_once_migrated(load_portal, monkeypatch):
    portal = load_portal()
    _wire(portal, monkeypatch, rows=[_pending(snoozed_until=None)])
    html = portal.owner().get("/guild/operate").get_data(as_text=True)
    assert 'action="/guild/guest-requests/5/snooze"' in html
    assert "Snooze 7d" in html
    assert 'name="csrf_token"' in html


def test_page_hides_snooze_before_migration(load_portal, monkeypatch):
    portal = load_portal()
    queries, _ = _wire(portal, monkeypatch, rows=[_pending()], missing_column=True)
    response = portal.owner().get("/guild/operate")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Ana" in html, "the guest list must not vanish before migration 011"
    assert "/snooze" not in html
    assert any("snoozed_until" in q for q in queries) and any("snoozed_until" not in q for q in queries)


def test_snoozed_request_says_until_when(load_portal, monkeypatch):
    portal = load_portal()
    until = datetime.now(timezone.utc) + timedelta(days=3)
    _wire(portal, monkeypatch, rows=[_pending(snoozed_until=until)])
    html = portal.owner().get("/guild/operate").get_data(as_text=True)
    assert f"Snoozed until {until.date().isoformat()}" in html


def test_expired_snooze_is_not_shown(load_portal, monkeypatch):
    portal = load_portal()
    _wire(portal, monkeypatch, rows=[_pending(snoozed_until=datetime.now(timezone.utc) - timedelta(days=1))])
    assert "Snoozed until" not in portal.owner().get("/guild/operate").get_data(as_text=True)


# ── the snooze route ────────────────────────────────────────────────────────

def test_snooze_sets_seven_days_on_a_pending_request(load_portal, monkeypatch):
    portal = load_portal()
    _, executes = _wire(portal, monkeypatch, rows=[_pending(snoozed_until=None)])
    client = portal.owner()
    response = client.post("/guild/guest-requests/5/snooze", data={"csrf_token": _token(client)})
    assert response.status_code == 302 and response.headers["Location"].endswith("/guild/operate")
    (sql, params), = executes
    assert "snoozed_until = NOW() + make_interval(days => %s)" in sql
    assert "status = 'requested'" in sql, "only a pending request can be snoozed"
    assert params == [7, 5]


def test_snooze_refuses_without_the_form_token(load_portal, monkeypatch):
    portal = load_portal()
    _, executes = _wire(portal, monkeypatch, rows=[_pending(snoozed_until=None)])
    client = portal.owner()
    _token(client)
    assert client.post("/guild/guest-requests/5/snooze", data={"csrf_token": "wrong"}).status_code == 403
    assert client.post("/guild/guest-requests/5/snooze", data={}).status_code == 403
    assert executes == []


def test_snooze_is_owner_only(load_portal, monkeypatch):
    portal = load_portal()
    _, executes = _wire(portal, monkeypatch)
    for client in (portal.client(), portal.guest()):
        response = client.post("/guild/guest-requests/5/snooze", data={"csrf_token": "x"})
        assert response.status_code in (302, 401, 403, 404)
    assert executes == []


def test_snooze_before_migration_says_so(load_portal, monkeypatch):
    portal = load_portal()
    _wire(portal, monkeypatch, rows=[_pending()], missing_column=True)
    client = portal.owner()
    response = client.post("/guild/guest-requests/5/snooze", data={"csrf_token": _token(client)})
    assert response.status_code == 409
    assert "migration 011" in response.get_data(as_text=True)


def test_other_database_errors_are_not_swallowed_as_missing_column(load_portal, monkeypatch):
    portal = load_portal()
    _wire(portal, monkeypatch, rows=[_pending(snoozed_until=None)])

    def broken(sql, params=None, **_kw):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(portal.module, "_guild_db_execute", broken)
    portal.app.config["PROPAGATE_EXCEPTIONS"] = False
    client = portal.owner()
    assert client.post("/guild/guest-requests/5/snooze", data={"csrf_token": _token(client)}).status_code == 500


# ── a re-opened request starts unsnoozed (Grok review) ───────────────────────

def test_reopened_request_clears_its_snooze(load_portal, monkeypatch):
    portal = load_portal()
    calls = []

    def execute(sql, params=None, *, returning=False):
        calls.append((sql, params))
        return [(5, "2026-12-10")] if returning else None

    monkeypatch.setattr(portal.module, "_guild_db_execute", execute)
    assert portal.module._log_guest_request("Ana", "ana@example.com", "") == {"id": 5, "requested_at": "2026-12-10"}
    assert calls[1] == ("UPDATE guild.guest_requests SET snoozed_until = NULL WHERE id = %s", [5])


def test_reopen_works_before_migration(load_portal, monkeypatch):
    portal = load_portal()

    def execute(sql, params=None, *, returning=False):
        if "snoozed_until" in sql:
            raise _MissingColumn("column snoozed_until does not exist")
        return [(5, "2026-12-10")]

    monkeypatch.setattr(portal.module, "_guild_db_execute", execute)
    assert portal.module._log_guest_request("Ana", "ana@example.com", "")["id"] == 5


def test_no_reopen_clears_nothing(load_portal, monkeypatch):
    portal = load_portal()
    calls = []
    monkeypatch.setattr(portal.module, "_guild_db_execute",
                        lambda sql, params=None, *, returning=False: calls.append(sql) or [])
    assert portal.module._log_guest_request("Ana", "ana@example.com", "") is None
    assert len(calls) == 1
