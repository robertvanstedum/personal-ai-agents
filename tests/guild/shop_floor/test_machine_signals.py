"""Staging-only Machine Signals gallery and control permissions."""
from floor_helpers import load_portal  # noqa: F401
from minimoi_portal.guild_ui import machine_signals as ms

GALLERY = "/guild-next/guild/experiment"
PAGE = GALLERY + "/machine-signals"
API = "/guild-next/api/v1/experiment/machine-signals"


def test_owner_lab(load_portal, monkeypatch, tmp_path):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    monkeypatch.setattr(ms, "SOCKET", str(tmp_path / "missing"))
    site = load_portal()
    for client in (site.client(), site.guest()):
        assert client.get(PAGE).status_code in (302, 403)
        assert client.get(API).status_code in (401, 403)
        assert client.post(API, json={"action": "start"}).status_code in (401, 403)
    owner = site.owner()
    gallery = owner.get(GALLERY).data
    assert PAGE.encode() in gallery
    assert b"Machine faults to one timely alert" not in gallery        # one card here: the live lab's
    page = owner.get(PAGE)
    assert page.status_code == 200 and b"Start guided case" in page.data
    assert API.encode() in page.data
    assert owner.get(API).status_code == 503
    assert owner.post(API, json={"action": "start"}).status_code == 403
    headers = {"X-CSRF-Token": site.csrf(owner), "X-Record-Mode": "on_record",
               "Origin": "https://dev.minimoi.ai"}
    assert owner.post(API, headers=headers, json={"bad": "x"}).status_code == 400
    assert owner.post(API, headers=headers, json={"action": "start"}).status_code == 503


def test_only_the_paused_listing_elsewhere(load_portal, monkeypatch):
    monkeypatch.setenv("MINIMOI_ENV", "production")
    site = load_portal()
    assert API not in {r.rule for r in site.app.url_map.iter_rules()}
    assert PAGE.encode() in site.owner().get(GALLERY).data
    page = site.owner().get(PAGE).get_data(as_text=True)
    assert "Paused" in page and "Start guided case" not in page and "data-endpoint" not in page
