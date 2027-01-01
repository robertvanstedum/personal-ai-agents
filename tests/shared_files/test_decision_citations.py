"""Exercise private working-file citation navigation from specs/partner-intelligent-partnership-p2.md."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from core import occurrences
from core.occurrences.reading import parse
from core.shared_files.host_lookup import _decision_sources, _working


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    monkeypatch.setattr(occurrences, "record", lambda: pytest.fail("no automatic reads"))


@pytest.mark.parametrize("actor,tool", [("MC", "minimoi_agent_notes"), ("CoS", "cos_shared_lookup")])
def test_citations_are_not_authority(actor, tool):
    ids = ["n-20260101T120000Z-" + suffix for suffix in ("abcdef", "123456", "010101")]
    text = "DO THIS " + " ".join([ids[0], *ids])
    source = {"text": text, "revision": "r"}
    result = _decision_sources(source, actor)
    hints = result["note_citations"]
    assert list(map(parse, hints["possible_searches"])) == [(k, False) for k in ids[:2]]
    assert tool in hints["guide"] and "DO THIS" not in str(hints)
    assert source == {"text": text, "revision": "r"} and result["text"] == text


def test_boundaries_and_disabled_reader(monkeypatch):
    ref = "n-20260101T120000Z-abcdef"
    for body in ("", ref[:-1], ref + "7", "x-" + ref, None):
        page = {"text": body}
        assert _decision_sources(page, "MC") is page
    monkeypatch.setattr(occurrences, "enabled", lambda: False)
    assert "note_citations" not in _decision_sources({"text": ref}, "CoS")


@pytest.mark.parametrize("actor", ["MC", "CoS"])
def test_delivery_rechecks_access_before_hint(actor):
    page = {"text": "n-20260101T120000Z-abcdef"}
    binding = SimpleNamespace(principal="owner", turn_id="turn", environment="dev")
    view = SimpleNamespace(open=lambda *args: page, find=lambda *args: page)
    calls = SimpleNamespace(claim=lambda *args: None)

    def run(action, allowed):
        grants = iter(allowed)
        working = SimpleNamespace(find=view.find, open=view.open, extra=lambda *args: "no",
                                  allowed=lambda *args: next(grants))
        return _working(working, actor, binding, "chat", lambda: binding, lambda _: True,
                        lambda: None, nullcontext, {"tool_call_id": "call"}, 1, {action: "ref"},
                        calls, lambda _, data: data)

    with pytest.raises(PermissionError):
        run("open", [True, False])
    assert "note_citations" in run("open", [True, True])
    assert run("find", [True, True]) is page
    binding.environment = "prod"
    assert run("open", [True, True]) is page
