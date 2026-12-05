"""Phone push front end (#787): the Home Screen app's manifest, icons and head tags, the push-only service worker, the
⋯ menu control (the same for Master Craftsman and Chief of Staff), the re-sync and visible report (phone_push.test.mjs),
and Chief of Staff's /app/cos/?c=<id> link. Loads the real minimoi_portal/app.py (floor_helpers)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader, PrefixLoader, select_autoescape
from markupsafe import Markup

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "guild" / "shop_floor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from floor_helpers import load_portal  # noqa: E402,F401  (pytest fixture)
from minimoi_portal import proxy as proxy_mod  # noqa: E402
from minimoi_portal import push as push_mod  # noqa: E402
from test_push_portal import pushed  # noqa: E402,F401  (pytest fixture)

PYTEST_FIXTURES = (load_portal, pushed)
STATIC = ROOT / "minimoi_portal/push/static"
TAGS = ('<link rel="manifest" href="/manifest.webmanifest">', '<meta name="apple-mobile-web-app-capable" content="yes">',
        '<meta name="theme-color" content="#0b2c24">',
        '<link rel="apple-touch-icon" href="/push/icons/apple-touch-icon.png">',
        '<meta name="minimoi-push" content="on">')


def _node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable")
    return node


# ---- manifest and icons ---------------------------------------------------------------------------------------------

def test_the_manifest_installs_a_standalone_app_with_real_icons(pushed):
    client = pushed.client()                                                  # signed out: Safari fetches it so
    data = client.get("/manifest.webmanifest").get_json(force=True)
    assert (data["id"], data["scope"], data["display"]) == ("/", "/", "standalone")
    assert data["start_url"] == "/guild-next/guild/build" and data["theme_color"] == "#0b2c24"
    sizes = {(i["sizes"], i["purpose"]) for i in data["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    for icon in data["icons"]:
        r = client.get(icon["src"])
        assert r.status_code == 200 and r.mimetype == "image/png" and "Location" not in r.headers
        assert r.data[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = int.from_bytes(r.data[16:20], "big"), int.from_bytes(r.data[20:24], "big")
        assert f"{width}x{height}" == icon["sizes"], icon["src"]


def test_only_the_four_icons_are_served(pushed):
    client = pushed.client()
    for name in ("apple-touch-icon.png", "badge-96.png"):
        assert client.get(f"/push/icons/{name}").status_code == 200
    for name in ("sw.js", "icon-1024.png", "manifest.webmanifest"):
        assert client.get(f"/push/icons/{name}").status_code == 404, name
    for path in ("/push/icons/../routes.py", "/push/icons/%2e%2e%2froutes.py"):   # folded to /push/routes.py: sign-in
        r = client.get(path)
        assert r.status_code != 200 and b"def attach" not in r.data


def test_the_icon_maker_is_kept_with_the_icons():
    text = (ROOT / "minimoi_portal/push/make_icons.py").read_text()
    assert "minimoi_portal/push/static/icons" in text and "playfair-display-600.ttf" in text


# ---- head tags ------------------------------------------------------------------------------------------------------

def test_head_tags_only_while_push_is_on(pushed, monkeypatch):
    html = str(push_mod.head_html())
    for tag in TAGS:
        assert tag in html
    monkeypatch.setattr(push_mod, "_SERVICE", None)
    assert push_mod.head_tags() == [] and str(push_mod.head_html()) == ""


def test_guild_pages_carry_the_head_tags_while_push_is_on(pushed):
    client = pushed.owner()
    page = client.get("/guild-next/guild/build")
    assert page.status_code == 200
    head = page.get_data(as_text=True).split("</head>")[0]
    for tag in TAGS:
        assert tag in head


def test_guild_pages_carry_none_while_push_is_off(load_portal, monkeypatch):
    monkeypatch.delenv("MINIMOI_PUSH", raising=False)
    portal = load_portal()
    head = portal.owner().get("/guild-next/guild/build").get_data(as_text=True).split("</head>")[0]
    assert "manifest" not in head and "minimoi-push" not in head and "apple-touch-icon" not in head


def test_chief_of_staff_pages_get_the_head_tags_from_the_proxy(pushed, monkeypatch):
    forwarded = []
    monkeypatch.setattr(pushed.module._proxy, "proxy_to", lambda *a, **kw: forwarded.append((a, kw)) or ("ok", 200))
    client = pushed.owner()
    for path in ("/app/cos/", "/app/cos/ui"):
        assert client.get(path).status_code == 200
        tags = forwarded[-1][1].get("head_tags")
        assert ("meta", {"name": "minimoi-push", "content": "on"}) in tags
        assert ("link", {"rel": "manifest", "href": "/manifest.webmanifest"}) in tags


def test_the_proxy_adds_head_tags_after_its_url_rewrite(monkeypatch):
    """The manifest and icon stay at the site root on Chief of Staff's page (the rewrite would make them /app/cos/...),
    and a backend's own manifest link is replaced."""
    from flask import Flask
    page = (b'<html><head><link rel="manifest" href="/theirs.json"><link rel="stylesheet" href="/static/cos.css">'
            b'</head><body><p>Confer</p></body></html>')
    answer = SimpleNamespace(status_code=200, headers={"content-type": "text/html; charset=utf-8"}, content=page,
                             text=page.decode())
    monkeypatch.setattr(proxy_mod.requests, "request", lambda **kw: answer)
    app = Flask(__name__)
    with app.test_request_context("/app/cos/?c=cosc-0123456789ab"):
        response = proxy_mod.proxy_to("http://cos", "ui", "/app/cos", user=None,
                                      head_tags=[("link", {"rel": "manifest", "href": "/manifest.webmanifest"}),
                                                 ("meta", {"name": "minimoi-push", "content": "on"})])
    html = response.get_data(as_text=True)
    assert '<link href="/manifest.webmanifest" rel="manifest"/>' in html
    assert "/theirs.json" not in html and "/app/cos/manifest.webmanifest" not in html
    assert '<meta content="on" name="minimoi-push"/>' in html
    assert 'href="/app/cos/static/cos.css"' in html                          # the page's own URLs are still rewritten


# ---- the ⋯ menu control, the same for both twins -------------------------------------------------------------------

def _menu(partner):
    env = Environment(loader=PrefixLoader({"founders_ui": FileSystemLoader(ROOT / "core/founders_ui/templates")}),
                      autoescape=select_autoescape(["html"]))
    macro = env.get_template("founders_ui/_partner_menu.html").module.partner_menu
    return str(macro(partner, dictate=Markup(""), private=Markup("")))


def test_the_menu_has_one_quiet_push_control_for_both_twins():
    mc, cos = _menu("mc"), _menu("cos")
    assert mc.replace('data-partner="mc"', "") == cos.replace('data-partner="cos"', "")
    block = re.search(r'<div class="partner-menu-push" data-push-control hidden>.*?</div>', mc, re.S).group(0)
    for part in ("data-push-state", "data-push-on", "data-push-test", "data-push-off", "data-push-note"):
        assert part in block
    assert ">Turn on notifications<" in block and ">Send a test<" in block


def test_both_pages_load_the_one_push_module_only_when_push_is_on():
    mc = (ROOT / "minimoi_portal/guild_ui/static/js/conversation.js").read_text()
    cos = (ROOT / "domains/cos/templates/cos_ui.html").read_text()
    assert "import(`/founders-ui/phone-push.js${revision ? `?v=${encodeURIComponent(revision)}` : ''}`)" in mc
    assert "await import('/founders-ui/phone-push.js?v={{ founders_ui_version }}')" in cos
    for page, partner in ((mc, "mc"), (cos, "cos")):
        assert "document.querySelector('meta[name=\"minimoi-push\"]')" in page
        assert re.search(rf"initPhonePush\(\{{\s*partner: '{partner}'", page)
    assert "/^(shop-floor-thread|c-[0-9a-f]{12})$/" in mc                    # the floor's own ids (guild_ui.conversations)
    assert "window.cosHistory?.conversationId" in cos


def test_the_module_never_writes_a_fetch_literal_the_cos_proxy_would_rewrite():
    js = (ROOT / "core/founders_ui/static/phone-push.js").read_text()
    rewritten = proxy_mod._rewrite_js(js, "/app/cos")
    assert rewritten == js
    assert "const API = '/push/v1';" in js and "const WORKER = '/sw.js';" in js


def test_the_shared_ui_revision_covers_the_push_module():
    from core import founders_ui
    source = Path(founders_ui.__file__).read_text()
    assert "rglob('*')" in source                                            # every file in static/, phone-push.js too


def test_the_front_end_scripts_pass_under_node():
    node = _node()
    run = subprocess.run([node, str(Path(__file__).with_name("phone_push.test.mjs"))], capture_output=True, text=True,
                         timeout=60, env=dict(os.environ), check=False)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "phone push front end checks passed" in run.stdout


# ---- service worker -------------------------------------------------------------------------------------------------

def test_the_service_worker_is_push_only():
    sw = (STATIC / "sw.js").read_text()
    assert "addEventListener('fetch'" not in sw and "caches" not in sw and "importScripts" not in sw
    assert "event.waitUntil(self.registration.showNotification(title, options))" in sw
    assert "url.origin === self.location.origin" in sw


# ---- Chief of Staff's link ------------------------------------------------------------------------------------------

def test_chief_of_staff_opens_the_linked_conversation_before_the_usual_selection():
    js = (ROOT / "domains/cos/static/cos-history-ui.js").read_text()
    assert "(async()=>{try{await openLinked();const d=await api('history/selection?device='" in js
    assert "/^cosc-[0-9a-f]{12,32}$|^cos-before-1-2$/" in js                 # domains.cos.history._CONVERSATION_ID
    from domains.cos.history import _CONVERSATION_ID
    assert _CONVERSATION_ID.pattern == r"^cosc-[0-9a-f]{12,32}$|^cos-before-1-2$"


def test_the_manifest_file_is_valid_json():
    assert json.loads((STATIC / "manifest.webmanifest").read_text())["name"] == "mini-moi"


def test_chief_of_staffs_menu_stays_open_for_the_notification_buttons_as_master_craftsmans_does():
    js = (ROOT / "domains/cos/static/cos-history-ui.js").read_text()
    assert "if (e.target.closest('button') && !e.target.closest('[data-push-control]')) options.open = false;" in js
    mc = (ROOT / "minimoi_portal/guild_ui/static/js/conversation.js").read_text()
    body = mc[mc.index("function wireOptionsMenu("):]
    assert "closest('button')" not in body[:body.index("\n}\n")]              # MC never closes on a button inside
