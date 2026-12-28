"""The four services of test_partner_tutor_end_to_end.py, each run in a process of its own.

It imports no test tool, so the staging trial can also run it inside the real images. All data is made up.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import time
from types import SimpleNamespace

OWNER = '71'
TALK = dict(german=("Ich nehme die Kosten im Kauf", "Ich nehme die Kosten in Kauf"),
            portuguese=("Precisamos levar em conta os custo", "Precisamos levar em conta os custos"))


def isolate():
    """No other machine and no stored key, whatever a module tries while it loads."""
    resolve = socket.getaddrinfo

    def local(host, *args, **options):
        if host not in ('127.0.0.1', 'localhost'):
            raise OSError('not reachable in this test')
        return resolve(host, *args, **options)
    socket.getaddrinfo = local


def _serve(app, port, threaded=True):
    from werkzeug.serving import make_server
    server = make_server('127.0.0.1', port, app, threaded=threaded)
    print('READY', flush=True)
    server.serve_forever()


def tutor_process(cfg):
    import core.get_secret as secrets_module

    def no_secret(*args, **options):
        raise RuntimeError('offline')
    secrets_module.get_secret = no_secret
    if cfg['language'] == 'german':
        from domains.german import html_server as server
        from domains.german.providers import review_router as router
        import german_domain
        german_domain._publish_activity = lambda: None
    else:
        import psycopg2
        from domains.portuguese import html_server as server, review_router as router
        server._publish_activity = lambda: None
        server._db_conn = lambda: psycopg2.connect(cfg['dsn'])
    said, better = TALK[cfg['language']]
    raw = json.dumps(dict(overall_summary='Clear.', strengths=['Good verb.'],
                          errors=[dict(original=said, correction=better, explanation='Made up.')]))
    hold, calls = Path(cfg['hold']), Path(cfg['calls'])

    def review(*args, **options):
        with calls.open('a') as stream:
            stream.write('x')
        while hold.exists():
            time.sleep(0.02)
        return {'feedback': router._parse_feedback(raw)}
    router._review_claude = review
    assert server.install_partner_tutor(server.app.config.get('PARTNER_TUTOR'))
    # A tutor answers nothing for its first half minute. Only that wait is skipped here.
    lock, began = server.app.extensions['partner_tutor'].lock, time.monotonic()
    lock.monotonic = lambda ready=lock.ready_at: ready + time.monotonic() - began
    _serve(server.app, cfg['port'])


def cos_process(cfg):
    if shutil.which('gunicorn'):        # in her image: the command docker/Dockerfile.cos-scheduler starts her with
        os.execvp('gunicorn', ['gunicorn', '--workers', '1', '--bind', f"127.0.0.1:{cfg['port']}", '--timeout', '0',
                               'partner_tutor_cos:app'])
    from partner_tutor_cos import app
    _serve(app, cfg['port'], threaded=False)     # one request at a time, as there


def mc_process(cfg):
    from flask import Flask, request
    from minimoi_portal.guild_ui import mc_tools_wiring as wiring
    from minimoi_portal.guild_ui.stores import FloorStores
    app = Flask('portal')
    app.extensions['guild'] = {'feature_environ': os.environ}
    services = SimpleNamespace(
        mc=SimpleNamespace(kind='openclaw', chat_model='openclaw/mc-chat', session_user=str),
        store=SimpleNamespace(folder=cfg['chats'], path=cfg['chats'] + '/queue'),
        floor=FloorStores(lambda: cfg['dsn'], floor='shop'))
    assert wiring.attach(app, 'guild', services) is not None and wiring._TUTOR_STOPS

    @app.post('/internal/test/stop')
    def stop():
        claim = SimpleNamespace(**request.get_json())
        turn = wiring.binder(services, SimpleNamespace(claim=claim), environ=os.environ, principal=OWNER,
                             conversation_id='c', note_id='n', session_conversation_id='c')
        return {'result': turn.revoke()}
    _serve(app, cfg['port'])
