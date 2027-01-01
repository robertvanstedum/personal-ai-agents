"""Worker bootstrap binds one run before the first partner call."""
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from services.assurance import dev_transport as transport


def _exercise(kind):
    with patch.object(transport, "host_kind", return_value=kind), \
            patch.object(transport.Path, "is_file", return_value=False), \
            patch.object(transport.Path, "read_text", return_value="synthetic"), \
            patch.object(transport.requests, "Session") as session:
        client = session.return_value
        client.post.return_value = Mock(
            status_code=200,
            headers={"content-type": "application/json"},
            json=lambda: {"uat": True, "tier": "assurance"},
        )
        client.request.return_value = Mock(
            status_code=200,
            json=lambda: {"csrf_token": "fixture"},
            text='<meta name="minimoi-csrf-token" content="fixture">',
        )
        worker = transport.Transport()
        for service in (transport.MC, transport.COS):
            worker.call(service, "/fixture")
        pairs = [urlsplit(call.args[1]) for call in client.request.call_args_list]
        assert worker.run
        for url in pairs:
            if url.path.endswith("/session"):
                continue
            assert parse_qs(url.query).get("assurance_run") == [worker.run]
        return worker.run


def test_staging_and_production_bootstrap_keep_one_run():
    runs = {_exercise("staging"), _exercise("production")}
    assert len(runs) == 2
