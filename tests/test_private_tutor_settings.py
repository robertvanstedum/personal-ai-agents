"""Joint contract v0.1 §7. Exercise trial bootstrap with synthetic profiles, never a real model."""
from pathlib import Path
import tempfile
import time

from flask import Flask
import pytest

from core.domain_api import protocol
from core.domain_api.client import DomainClient, Endpoint, Verified
from core.domain_api.contract import RouteRule
from core.domain_api.provision import (provision_tutor_keys, provision_tutor_rights,
                                       load_caller_profile, write_private)
from core.domain_operations.tutor_api import TutorClient
from test_tutor_sessions import tutor


def test_private_start(tutor, monkeypatch, request):
    pytest.importorskip("core.domain_api.source_client")
    from core.domain_api.provision import provision_source_keys
    from dataclasses import replace
    from uuid import uuid4
    store, selection, provider, server, _ = tutor
    lang = store.language
    app = Flask("boot")
    monkeypatch.setattr(server, "app", app)
    monkeypatch.delenv("MINIMOI_TUTOR_DIR", raising=False)
    assert not server.install_partner_tutor()
    private = tempfile.TemporaryDirectory()
    request.addfinalizer(private.cleanup)
    folder = Path(private.name)
    monkeypatch.setenv("MINIMOI_TUTOR_DIR", str(folder))
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    scope = dict(installation=store.installation, environment="staging")
    settings = dict(scope, model="claude", language=lang, owner_id=71,
                    hosts=dict(cos=["127.0.0.1", 8769], mc=["127.0.0.1", 5001]))
    cfg = folder / "tutor.json"
    def save(**edits):
        write_private(cfg, dict(settings, **edits))
    for make in (provision_tutor_keys, provision_source_keys):
        make(folder, **scope, principal=store.principal, numeric_user_id=71)
    provision_tutor_rights(folder, **scope, expires_at=time.time() + 180)
    original = protocol.tutor_signed_routes
    def routes(domain):
        table = original(domain)
        for suffix in ("stops", "words/by-text/query"):
            table.exact.setdefault(f"/internal/domain-api/v1/{domain}/tutor/{suffix}",
                                   RouteRule("question", frozenset({"2"}), frozenset({"POST"}), conversation=True))
        return table
    monkeypatch.setattr(protocol, "tutor_signed_routes", routes)
    assert not server.install_partner_tutor()
    for invalid in (dict(environment="prod"), dict(owner_id=72), dict(language="other"),
                    dict(hosts={"cos": ["example.test", 80]}), dict(confirmed_restart=True)):
        save(**invalid)
        assert not server.install_partner_tutor()
    save()
    cfg.chmod(0o644)
    assert not server.install_partner_tutor()
    cfg.chmod(0o600)
    assert not app.config.get("PARTNER_TUTOR")
    assert server.install_partner_tutor()
    rx = app.extensions["partner_tutor"]
    try:
        rx.lock.monotonic = lambda: rx.lock.ready_at
        config = app.config["PARTNER_TUTOR"]
        assert set(config["ask_sources"]) == {"cos", "mc"}
        assert config.get("confirmed_restart") is None
        def exchange(endpoint, method, route, raw, headers):
            res = app.test_client().open(route, method=method, data=raw, headers=headers)
            return res.status_code, res.data, res.headers.get("X-MiniMoi-Receipt", "")
        profile = load_caller_profile(folder, actor="cos", domain=lang, environment="staging")
        client = TutorClient(DomainClient(profile, Endpoint(lang, "127.0.0.1", 1), version="2", exchange=exchange))
        # Only this synthetic transcript reaches the mocked provider in the native tutor fixture.
        result = client.submit(replace(selection, operation_id=str(uuid4())))
        assert isinstance(result, Verified)
        provider.assert_called_once()
    finally:
        rx.close()
