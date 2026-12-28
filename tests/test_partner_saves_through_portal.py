"""The owner's Partner saves page through the portal's own proxy: links, the form, and who may see it."""
import threading
from pathlib import Path

from bs4 import BeautifulSoup
from flask import Flask, request
import pytest
from werkzeug.serving import make_server

from core.domain_operations.tutor_receipts import owner_receipts
from minimoi_portal.proxy import proxy_to
from test_tutor_sessions import tutor  # noqa: F401  the real store of each tutor, with made-up data

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def portal(tutor):  # noqa: F811
    store, req, *_ = tutor
    backend = Flask('tutor', template_folder=str(ROOT / 'domains' / store.language / 'templates'))
    backend.register_blueprint(owner_receipts(store, set()))
    server = make_server('127.0.0.1', 0, backend, threaded=True)
    worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    worker.start()
    front, prefix = Flask('portal'), '/app/' + store.language

    @front.route(prefix + '/<path:path>', methods=['GET', 'POST'])
    def app(path):
        who = request.cookies.get('who')
        user = dict(auth_id=int(who), username='user' + who, tier='owner' if int(who) == store.user_id else 'guest') if who else None
        return proxy_to(f'http://127.0.0.1:{server.server_port}', path, prefix, user=user)

    def client(who):
        made = front.test_client()
        if who:
            made.set_cookie('who', str(who))
        return made
    yield store, req, client, prefix + '/partner-saves'
    server.shutdown()
    worker.join()
    server.server_close()


def test_the_owner_sees_and_takes_back_a_save_through_the_portal(portal):
    store, req, client, url = portal
    store.submit(req.origin, req)
    owner = client(store.user_id)
    seen = owner.get(url)
    page = BeautifulSoup(seen.data, 'html.parser')
    assert seen.status_code == 200 and 'no-store' in seen.headers['Cache-Control']
    assert page.find('a', string='Partner saves')['href'] == url            # the link stays inside the portal
    form = page.find('article').find('form')
    assert not form.get('action')                                          # so it posts to the page's own address
    fields = dict(token=form.find('input', {'name': 'token'})['value'], confirm='yes')
    for stranger in (client(store.user_id + 1), client(None)):
        spoofed = {'X-Minimoi-Auth-Id': str(store.user_id)}
        assert stranger.get(url, headers=spoofed).status_code == 404
        assert stranger.post(url, data=fields, headers=spoofed).status_code == 404
    assert len(store.receipts()[0]) == 1
    done = owner.post(url, data=fields)
    assert done.status_code == 200 and b'Save withdrawn' in done.data
    active, past = store.receipts()
    assert not active and len(past) == 1
    assert owner.post(url, data=fields).status_code == 409
