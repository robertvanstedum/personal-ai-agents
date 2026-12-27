"""specs/action-log.md: the owner's Actions page and its routes. The portal holds no rows; each route is one call to the
task service as the owner. Here the signed client is replaced by one that calls the real store as the owner, so the
page's own layer is what is tested (the signing is covered by the task-owner route tests)."""
from __future__ import annotations

import re

import pytest

from floor_helpers import load_portal, staging, write_headers  # noqa: F401  (pytest fixtures)
from services.partnership_tasks import action_log as AL
from services.partnership_tasks.client import TaskServiceRefused, TaskServiceUnavailable
from tests.partnership.synth import service as task_service

PAGE = "/guild-next/guild/actions"
API = "/guild-next/api/v1/action-log"


class OwnerClient:
    def __init__(self, log):
        self.log, self.down = log, False

    def action_log(self, operation, arguments, *, operation_id=None):
        if self.down:
            raise TaskServiceUnavailable("no answer")
        try:
            if operation in AL.READS:
                return self.log.read("owner", operation, arguments)
            return self.log.write("owner", operation, arguments, operation_id)
        except AL.Refused as exc:
            raise TaskServiceRefused(exc.code) from exc


@pytest.fixture
def on(staging, monkeypatch, tmp_path):
    from minimoi_portal.guild_ui import tasks_owner_api
    svc = task_service(tmp_path / "tasks")
    (tmp_path / "al").mkdir()
    log = AL.ActionLog(tmp_path / "al", environment="synthetic", installation="home", clock=svc._clock)
    staging.tasks = OwnerClient(log)
    staging.log = log
    monkeypatch.setenv("MINIMOI_ACTION_LOG", "1")
    monkeypatch.setattr(tasks_owner_api, "_client", lambda user=None: staging.tasks)
    return staging


def _tabs(page):
    start = page.index('<div class="mm-domain-row workshop-row">')
    nav = page[start:page.index("</details>", start)]
    return re.findall(r'<a href="([^"]+)" class="mm-domain-tab subnav-link([^"]*)" data-section="([a-z-]+)"[^>]*>([^<]+)</a>', nav)


def _post(client, token, operation, arguments, key):
    return client.post(API, json={"operation": operation, "arguments": arguments, "idempotency_key": key},
                       headers=write_headers(token))


def test_off_by_default_no_page_no_tab_no_routes(staging, monkeypatch):
    monkeypatch.delenv("MINIMOI_ACTION_LOG", raising=False)
    owner = staging.owner()
    assert owner.get(PAGE).status_code == 404 and owner.get(API).status_code == 404
    labels = [t[3] for t in _tabs(owner.get("/guild-next/guild/board").get_data(as_text=True))]
    assert labels == ["Craft", "Board", "Build Log", "Guildhall"]


def test_on_the_tab_sits_after_board_and_the_page_loads_its_script(on):
    r = on.owner().get(PAGE)
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    tabs = _tabs(page)
    assert [t[3] for t in tabs] == ["Craft", "Board", "Actions", "Build Log", "Guildhall"]
    assert [(t[0], "subnav-active" in t[1]) for t in tabs if t[3] == "Actions"] == [(PAGE, True)]
    assert "data-al-list" in page and 'data-al-view="daily"' in page and "css/action_log.css" in page


def test_the_owner_adds_sees_changes_and_closes_an_action(on):
    c = on.owner()
    token = on.csrf(c)
    made = _post(c, token, "open", {"title": "Call the bank", "party": "mc", "due": "2026-12-28"}, "form-0001")
    assert made.status_code == 200 and made.get_json()["result"] == "saved", made.data
    a = made.get_json()["action"]
    assert (a["party"], a["visible_to"], a["made_by"]) == ("mc", ["owner", "mc"], "owner")
    again = _post(c, token, "open", {"title": "Call the bank", "party": "mc", "due": "2026-12-28"}, "form-0001")
    assert again.get_json()["action"]["id"] == a["id"]                       # the same form sent twice: one action
    listed = c.get(API).get_json()
    assert listed["total"] == 1 and listed["agents"] == ["mc"] and listed["items"][0]["title"] == "Call the bank"
    assert c.get(API + "?view=daily").get_json()["total"] == 0               # MC's to do, not picked
    assert _post(c, token, "pick", {"id": a["id"], "revision": 1, "picked": True}, "form-0002").status_code == 200
    assert c.get(API + "?view=daily").get_json()["total"] == 1
    assert _post(c, token, "comment", {"id": a["id"], "revision": 2, "text": "Before noon."}, "form-0003").status_code == 200
    one = c.get(f"{API}/{a['id']}").get_json()
    assert one["comments"][0]["text"] == "Before noon." and one["reminder"]["due"] == "2026-12-28"
    stale = _post(c, token, "close", {"id": a["id"], "revision": 1, "outcome": "done"}, "form-0004")
    assert stale.status_code == 409 and "Nothing was changed" in stale.get_json()["message"]
    assert _post(c, token, "close", {"id": a["id"], "revision": 3, "outcome": "done"}, "form-0005").status_code == 200
    assert c.get(API).get_json()["total"] == 0 and c.get(API + "?open_only=0").get_json()["total"] == 1


def test_the_owner_sees_every_agents_actions_and_can_narrow_to_one(on):
    on.log.write("mc", "open", {"title": "From MC"}, "mc-open-0001")
    on.log.write("cos", "open", {"title": "From CoS"}, "cos-open-001")
    on.log.write("worker-a", "open", {"title": "From a helper"}, "wka-open-001")
    c = on.owner()
    everything = c.get(API).get_json()
    assert everything["total"] == 3 and everything["agents"] == ["cos", "mc", "worker-a"]
    assert [i["title"] for i in c.get(API + "?agent=cos").get_json()["items"]] == ["From CoS"]
    assert [i["title"] for i in c.get(API + "?query=helper").get_json()["items"]] == ["From a helper"]


def test_only_the_owners_page_operations_pass_and_a_write_needs_the_write_token(on):
    c = on.owner()
    token = on.csrf(c)
    assert _post(c, token, "reminder_sent", {"id": "act-" + "0" * 32}, "form-0006").status_code == 422
    assert _post(c, token, "open", "not an object", "form-0007").status_code == 422
    no_token = c.post(API, json={"operation": "open", "arguments": {"title": "x", "party": "mc"},
                                 "idempotency_key": "form-0008"})
    assert no_token.status_code == 403 and on.log.read("owner", "list", {})["total"] == 0
    assert c.get(f"{API}/not-an-id").status_code == 404
    assert c.get(API + "?view=everything").status_code == 422


def test_no_answer_is_said_as_unknown_and_never_as_an_empty_list(on):
    c = on.owner()
    token = on.csrf(c)
    on.tasks.down = True
    read = c.get(API)
    assert read.status_code == 503 and "items" not in read.get_json()
    write = _post(c, token, "open", {"title": "x", "party": "mc"}, "form-0009")
    assert write.status_code == 503 and write.get_json()["error"] == "uncertain"


def test_not_connected_says_so(on, monkeypatch):
    from minimoi_portal.guild_ui import tasks_owner_api
    monkeypatch.setattr(tasks_owner_api, "_client", lambda user=None: None)
    assert on.owner().get(API).status_code == 409


def test_a_guest_never_reaches_the_page_or_the_routes(on):
    guest = on.guest()
    assert guest.get(PAGE).status_code in (302, 403, 404)
    assert guest.get(API).status_code in (401, 403, 404)
    assert on.client().get(API).status_code in (401, 403, 404)


# ── the same page in Chief of Staff's Actions tab (cos_actions.py) ──

COS = "/guild-next/cos-actions"


def test_coss_tab_opens_on_her_actions_and_uses_the_guilds_own_parts(on):
    r = on.owner().get(COS)
    page = r.get_data(as_text=True)
    assert r.status_code == 200 and "frame-ancestors 'self'" in r.headers["Content-Security-Policy"]
    assert '<option value="cos" selected>CoS</option>' in page and 'name="party"' in page and 'value="cos"' in page
    assert f'"api": "{COS}/api/v1"' in page and "js/cos_actions.js" in page and "css/action_log.css" in page
    guild = on.owner().get(PAGE)
    assert "frame-ancestors 'none'" in guild.headers["Content-Security-Policy"]          # only her tab may be framed
    body = lambda text: re.sub(r"\s+", " ", text[text.index('<div class="al-tool">'):text.index("</section>", text.index("data-al-detail"))])
    plain = body(page).replace('<option value="cos" selected>CoS</option>', "").replace('value="cos" aria-label', 'value="mc" aria-label')
    assert plain == body(guild.get_data(as_text=True))                                    # one markup, two openings
    assert on.owner().get(COS + "/assets/js/cos_actions.js").status_code == 200


def test_from_coss_tab_the_owner_lists_adds_and_closes_what_she_saved(on):
    saved = on.log.write("cos", "open", {"title": "From CoS"}, "cos-open-001")["action"]
    on.log.write("mc", "open", {"title": "From MC"}, "mc-open-0001")
    c = on.owner()
    token = on.csrf(c)
    assert [i["title"] for i in c.get(COS + "/api/v1/action-log?agent=cos").get_json()["items"]] == ["From CoS"]
    assert c.get(COS + "/api/v1/action-log").get_json()["total"] == 2                     # he sees everything on either page

    def post(operation, arguments, key, headers=None):
        return c.post(COS + "/api/v1/action-log", json={"operation": operation, "arguments": arguments, "idempotency_key": key},
                      headers=write_headers(token) if headers is None else headers)
    assert post("open", {"title": "Without the token", "party": "cos"}, "form-0101", headers={}).status_code == 403
    assert post("open", {"title": "Mine", "party": "cos"}, "form-0102").get_json()["action"]["made_by"] == "owner"
    assert post("close", {"id": saved["id"], "revision": 1, "outcome": "done"}, "form-0103").status_code == 200
    assert on.log.read("cos", "get", {"id": saved["id"]})["action"]["status"] == "done"
    assert [i["title"] for i in on.log.read("cos", "list", {})["items"]] == ["Mine"]      # she sees his, and not MC's


def test_coss_tab_is_the_owners_and_off_with_the_action_log(on, monkeypatch):
    for client in (on.guest(), on.client()):
        assert client.get(COS).status_code in (302, 401, 403)
        assert client.get(COS + "/api/v1/action-log").status_code in (302, 401, 403)
    monkeypatch.delenv("MINIMOI_ACTION_LOG")
    r = on.owner().get(COS)
    assert r.status_code == 404 and "not switched on" in r.get_data(as_text=True)
    assert on.owner().get(COS + "/api/v1/action-log").status_code == 404
