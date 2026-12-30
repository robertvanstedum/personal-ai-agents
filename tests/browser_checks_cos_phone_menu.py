"""Staging test A1, 28 Nov: on a 375px phone CoS's ⋯ menu ran about 9px past the right edge, because it hung from the ⋯
(which sits past ＋) at a fixed 320px. Offline Chromium, as browser_checks_founders: every row inside the screen and on top,
once scrolled to: with the voice name and delivery the open menu is taller than a small phone and scrolls inside itself."""
import json
from pathlib import Path
from urllib.parse import urlsplit
import pytest
from flask import Flask, render_template
from playwright.sync_api import sync_playwright
from domains.cos.history import History
from domains.cos.history_api import create_blueprint
from core.founders_ui import install
ROOT = Path(__file__).resolve().parents[1]
ROWS = ['#btn-dictate', '[data-partner-voice]', '[data-partner-voice-name]', '[data-partner-delivery]', '[data-partner-names-detail]', '[data-partner-model-row]', '[data-partner-model]', '[data-partner-default-set]', '[data-partner-default-clear]', '[data-partner-default-detail]', '#cos-private', '[data-partner-last]', '[data-partner-call]',
        '.partner-menu-foot']
MEASURE = """(rows) => { const box = (e) => { const b = e.getBoundingClientRect();
    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return {left: b.left, top: b.top, right: b.right, bottom: b.bottom, on_top: !!(hit && e.contains(hit))}; };
  const out = {body: box(document.querySelector('.cos-options-body'))};
  for (const sel of rows) { const e = document.querySelector('[data-cos-options] ' + sel); e.scrollIntoView({block: 'nearest'}); out[sel] = box(e); }
  return out; }"""
# The settings read on a host with voice: both rows shown, a long model label and the fallback line (the widest case).
SETTINGS = {'revision': 1, 'voice': {'selected': 'openai', 'options': [
    {'provider': 'openai', 'label': 'OpenAI', 'available': True}, {'provider': 'xai', 'label': 'Grok', 'available': False}]},
    'voice_choice': {'provider': 'openai', 'revision': 2, 'names': [
        {'id': None, 'text': 'Card default: Ballad', 'available': True, 'selected': False, 'detail': ''},
        {'id': 'marin', 'text': 'Marin · feminine', 'available': False, 'reason': "Master Craftsman's own voice", 'selected': False, 'detail': ''},
        {'id': 'sage', 'text': 'Sage', 'available': True, 'selected': True, 'detail': 'Male or female is not recorded for this voice.'}],
        'deliveries': [{'id': None, 'text': 'As the voice card says', 'selected': False},
                       {'id': 'accent-austrian-german', 'text': 'Austrian accent in German (requested, not guaranteed)', 'selected': True}],
        'note': 'Each provider has its own voices. Grok keeps Eve.'},
    'last_call': {'text': 'Last call: OpenAI, gpt-realtime-2.1, voice Sage, delivery Austrian accent in German · API', 'at': '2026-12-30T12:00:00Z'},
    'model': {'text': 'GPT-5.5 on your ChatGPT plan, then the API if it is down'},
    'model_revision': 1, 'model_options': [
        {'id': None, 'text': 'Default: GPT-5.5 on your ChatGPT plan, then the API if it is down', 'available': True, 'selected': False,
         'detail': 'Billing: Plan. If unavailable, falls back to GPT-5.5 with a long name (API).'},
        {'id': 'x', 'text': 'Claude Opus 5 · Plan', 'available': False, 'selected': False, 'detail': '',
         'reason': 'CoS needs its own sign-in to this plan, then proof on CoS with real tools'},
        {'id': 'y', 'text': 'Grok 4.7 with a long name · API', 'available': True, 'selected': True, 'detail': 'Billing: API, rate not recorded.',
         'as_default': 'For all CoS chats without their own model: Grok 4.7 with a long name, billed per use (API), rate not recorded.'}],
    'partner_default': {'id': 'x', 'revision': 1, 'in_use': True, 'note': '', 'partner_label': 'CoS',
                        'standard': 'Standard default: GPT-5.5 on your ChatGPT plan, then the API if it is down · Plan.'},
    'last_answer': 'Last answer: GPT-5.5 on the API (fallback)'}


@pytest.mark.parametrize('width,height', [(320, 700), (375, 812), (390, 844), (639, 800), (1280, 800)])
def test_the_open_cos_menu_stays_inside_the_screen(tmp_path, width, height):
    app = Flask(__name__, template_folder=str(ROOT/'domains/cos/templates'), static_folder=str(ROOT/'domains/cos/static'))
    history = History(tmp_path/'history', 'dev'); install(app)
    app.register_blueprint(create_blueprint(history, resolve_owner=lambda request: 1))
    @app.get('/ui/confer')
    def page(): return render_template('cos_ui.html', initial_tab='confer', managed_realtime_ready=False)
    client = app.test_client()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        tab = browser.new_context(viewport={'width': width, 'height': height}, service_workers='block').new_page()
        def route(r):
            u = urlsplit(r.request.url)
            if u.path == '/ui/history/partner-settings':
                return r.fulfill(status=200, body=json.dumps(SETTINGS), headers={'content-type': 'application/json'})
            response = client.open(u.path + ('?' + u.query if u.query else ''), method=r.request.method,
                                   data=r.request.post_data, content_type=r.request.headers.get('content-type'))
            r.fulfill(status=response.status_code, body=response.data, headers={'content-type': response.content_type})
        tab.route('**/*', route)
        tab.goto('https://founders.invalid/ui/confer')
        tab.wait_for_function('window.cosHistory?.ready === true')
        tab.locator('[data-cos-options] > summary').click()
        tab.locator('[data-cos-options] [data-partner-model-row]').wait_for(state='visible', timeout=5000)
        tab.wait_for_timeout(200)
        boxes = tab.evaluate(MEASURE, ROWS)
        browser.close()
    for name, b in boxes.items():
        assert b['left'] >= 0 and b['top'] >= 0 and b['right'] <= width and b['bottom'] <= height, (name, b)
        assert name == 'body' or b['on_top'], (name, b)
