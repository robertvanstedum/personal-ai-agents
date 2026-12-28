"""INIT-2026-0036 v0.3 Curator. Real signed loopback, temporary Library and synthetic partner turns."""
import secrets
import threading
import time
from uuid import uuid4

import pytest
from flask import Flask
from werkzeug.serving import make_server

from core import names
from core.domain_api.admission import Admission, Caller, RightsStore
from core.domain_api.auth import KeyRegistry
from core.domain_api.client import DomainClient, Endpoint, Unknown, Verified
from core.domain_api.contract import DomainError, KeyProfile
from core.domain_operations.curator_returns import Finding, Comment
from core.domain_operations.partner_curator import PartnerCurator
from domains.curator import preferences_store as prefs
from domains.curator.library_intake import LibraryIntake
from domains.curator.partner_api import curator_blueprint
from domains.curator.partner_library import PartnerLibrary


@pytest.mark.parametrize("writer,reader", [("cos", "mc"), ("mc", "cos")])
def test_http_library(tmp_path, monkeypatch, writer, reader, caplog):
    monkeypatch.setattr(prefs, "writer_domain", lambda: "Linux:synthetic")
    install = names.check_installation_settings(work_threads="staging")
    owner = names.principal()
    url = "https://example.test/comparison"
    path = tmp_path / "curator_preferences.json"
    intake = LibraryIntake(path, history_path=tmp_path / "curator_history.json")
    for target, note in [(url, "Separate setup costs"), (url + "-other", "Unrelated")]:
        intake.capture(principal=owner, on_record=True, operation_id=str(uuid4()),
                       url=target, comment=note, title="Article" if target == url else "Other")
    running = {"show": True, "live": True}
    findings = []
    library = PartnerLibrary(intake, installation=install, environment="staging",
        allowed=lambda _, item: not isinstance(item, Comment) or running["show"],
        findings=lambda source: [Finding(source, *row) for row in findings])
    registry_profiles = {}
    rights = RightsStore(tmp_path / "rights")
    for seat in ("cos", "mc"):
        profile = KeyProfile("trial-" + seat, owner, seat, "staging", "curator",
            frozenset({"curator.library.save", "curator.library.read"}), secrets.token_bytes(32),
            numeric_user_id=71, installation=install)
        registry_profiles[seat] = profile
        rights.write(Caller("agent", seat, owner, install, "staging", "curator", "signed_request",
                            profile.key_id, profile.capabilities, time.time()+120, False, 71))
    admission = Admission(rights)
    app = Flask("curator_trial")
    tick = [0.]
    app.register_blueprint(curator_blueprint(library=library, owner_id=71,
        registry=KeyRegistry(list(registry_profiles.values())), admission=admission,
        live_turn=lambda ctx: running["live"], monotonic=lambda: tick[0]))
    tick[0] = 33.
    caplog.set_level("INFO", logger="werkzeug")
    with make_server("127.0.0.1", 0, app) as http:
        thread = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            def call(seat, choice, *, asking=None, conversation=None, turn=None, drop=False):
                client = DomainClient(registry_profiles[seat], Endpoint("curator", "127.0.0.1", http.server_port),
                                      version="2")
                transport = client.exchange
                if drop:
                    def lose(*args):
                        transport(*args)
                        raise TimeoutError
                    client.exchange = lose
                def read(scope, local):
                    return (turn or " ".join(choice.values()), choice) if running["live"] else None
                return PartnerCurator(client, tmp_path / seat, authorized_turn=read).serve(
                    conversation or uuid4().hex, asking or uuid4().hex)

            before = path.read_bytes()
            query = {"query": "Article"}
            legacy = call(reader, query).body
            assert legacy["comments"][0]["text"] == "Separate setup costs"
            assert legacy["occasions"] == [] and path.read_bytes() == before
            assert "Unrelated" not in str(legacy)
            assert call(reader, {"query": url}).body == legacy
            assert "message" in call(reader, {"query": url + "-ot"}).body
            assert "message" in call(reader, {"query": url.upper()}).body
            assert path.read_bytes() == before
            assert call(writer, {"query": "comparison"}).body == {"message": "Which source did you mean?"}
            first = {"url": url, "reason": "Training omitted?"}
            with pytest.raises(DomainError):
                call(writer, first, turn="Save this " + url)
            assert path.read_bytes() == before
            def save(drop=False):
                return call(writer, first, asking="one", conversation="original", drop=drop)
            assert isinstance(save(True), Unknown)
            saved = path.read_bytes()
            a = save()
            assert isinstance(a, Verified) and a.receipt["replayed"] and saved == path.read_bytes()
            assert save().body["reference"] == a.body["reference"]
            assert call(reader, query).body["findings"] == []
            b = call(reader, dict(url=url, reason="German writing style"))
            assert isinstance(b, Verified) and a.body["reference"] != b.body["reference"]
            findings.extend([("2026-01-01", "old", False), ("2026-01-02", "training priced", True)])
            after = path.read_bytes()
            for seat in (writer, reader):
                result = call(seat, {"query": "writing style"}).body
                assert [s["partner"] for s in result["occasions"]] == [writer, reader]
                assert [s["reason"] for s in result["occasions"]] == ["Training omitted?", "German writing style"]
                assert len({s["turn_id"] for s in result["occasions"]}) == 2
                assert result["findings"] == [{"at": "2026-01-02", "evidence": "training priced"}]
                assert "Unrelated" not in str(result) and str(tmp_path) not in str(result)
            running["show"] = False
            assert call(reader, query).body["comments"] == []
            admission.withdraw(registry_profiles[reader].key_id)
            assert call(reader, query).status == 403
            running["live"] = False
            with pytest.raises(DomainError):
                call(writer, query)
            assert path.read_bytes() == after
            assert url not in caplog.text and "Training omitted" not in caplog.text
        finally:
            http.shutdown()
            thread.join()
