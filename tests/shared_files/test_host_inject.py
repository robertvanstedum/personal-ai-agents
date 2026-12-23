"""Host-injected Planning snapshots. Synthetic Harbor only."""
import time

import pytest

from core.shared_files.host_inject import FLAG, ROOT_ENV, AGE_ENV, JOURNAL_ENV, adapter, enabled, kwargs, write_harbor
from core.shared_files.host_lookup import cos_lookup
from core.shared_files.turn_lookup import PlanningHit
from tests.shared_files.test_host_lookup import prepare
from tests.shared_files.test_resolver import case


def _env(root, **extra):
    values = {
        FLAG: "1",
        ROOT_ENV: str(root),
        AGE_ENV: "2592000",
        JOURNAL_ENV: str(root / "calls.sqlite"),
    }
    values.update(extra)
    return values


def test_flag_off_has_no_kwargs(tmp_path):
    assert enabled({}) is False
    with pytest.raises(PermissionError):
        kwargs({ROOT_ENV: str(tmp_path)})


def test_flag_on_without_root_fails_closed():
    with pytest.raises(PermissionError):
        kwargs({FLAG: "1"})


def test_harbor_reader_and_lookup(case, store, tmp_path, monkeypatch):
    from functools import partial
    import core.shared_files.host_lookup as host

    root = tmp_path / "sealed"
    write_harbor(root, checked=time.time())
    env = _env(root)
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(ROOT_ENV, str(root))
    monkeypatch.setenv(AGE_ENV, env[AGE_ENV])
    monkeypatch.setenv(JOURNAL_ENV, env[JOURNAL_ENV])
    inject = kwargs(env)
    hit, = inject["snapshots"]("working").rows
    assert hit.id == "harbor-01"
    assert hit.revision == "7"
    calls = host.Calls(__import__("sqlite3").connect(env[JOURNAL_ENV]))
    lookup = partial(cos_lookup, calls=calls, deliver=lambda _, result: result)
    headers = prepare(store)
    found, = lookup(
        adapter("fixture", env), store, headers, lambda _: True, 1,
        dict(planning="harbor-01", view="working"), **inject,
    )
    assert found.source == "working"
    assert found.revision == "7"
    assert type(found) is PlanningHit
    with pytest.raises(PermissionError):
        lookup(
            adapter("fixture", env), store, headers, lambda _: True, 1,
            dict(planning="harbor-01", view="working"), **inject,
        )
    published = lookup(
        adapter("fixture", env), store, dict(headers, tool_call_id="pub"), lambda _: True, 2,
        dict(planning="harbor-01", view="published"), **inject,
    )
    assert published == ()


def test_write_harbor_merges_into_existing_init_rows(tmp_path):
    root = tmp_path / "sealed"
    root.mkdir()
    working = {
        "source": "working",
        "version": "init-working-1",
        "checked": 1000.0,
        "rows": [{"id": "INIT-2026-0001", "topic": "Central Personal Repository", "revision": "8d3cca72bf9e"}],
    }
    (root / "working.json").write_text(__import__("json").dumps(working))
    write_harbor(root, checked=2500.0)
    data = __import__("json").loads((root / "working.json").read_text())
    ids = {row["id"]: row for row in data["rows"]}
    assert data["version"] == "init-working-1"
    assert data["checked"] == 1000.0
    assert ids["INIT-2026-0001"]["revision"] == "8d3cca72bf9e"
    assert ids["harbor-01"]["revision"] == "7"
    assert ids["harbor-01"]["topic"] == "Harbor initiative pier ledger"
