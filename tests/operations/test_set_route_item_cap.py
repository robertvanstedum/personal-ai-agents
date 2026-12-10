"""scripts/operations/set_route_item_cap.py: one route's per_item changes, nothing else, with a backup."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("set_route_item_cap", ROOT / "scripts/operations/set_route_item_cap.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

DOC = '''{
  "schema": "minimoi.authority.v1",
  "routes": {
    "anthropic.api": {"unit": "usd", "actors": ["claude-code"], "per_day": 10.0, "per_item": 3.0},
    "claude-code.subscription": {"unit": "usd_notional", "actors": ["claude-code"], "per_item": 2.0, "supervised_only": true},
    "codex.subscription": {"unit": "minutes", "actors": ["codex"], "per_item": 30}
  }
}
'''


@pytest.fixture
def auth(tmp_path):
    p = tmp_path / "authority.dev.json"
    p.write_text(DOC)
    return p


def test_only_the_named_route_per_item_changes(auth):
    assert mod.set_cap(str(auth), "claude-code.subscription", 10) == (2.0, 10.0)
    assert auth.read_text() == DOC.replace('"per_item": 2.0', '"per_item": 10.0')
    backups = list(auth.parent.glob("authority.dev.json.before-*"))
    assert len(backups) == 1 and backups[0].read_text() == DOC


def test_the_production_profile_in_the_repo_is_already_at_ten(tmp_path):
    prod = json.loads((ROOT / "core/mc_delegation_dispatcher/authority.prod.json").read_text())
    assert prod["routes"]["claude-code.subscription"]["per_item"] == 10.0


@pytest.mark.parametrize("route,amount,why", [("nope", 5, "is not in"), ("anthropic.api", 11, "above the route's per_day"),
                                              ("claude-code.subscription", 0, "above zero"),
                                              ("claude-code.subscription", 2.12345, "four decimals"),
                                              ("claude-code.subscription", float("inf"), "above zero"),
                                              ("claude-code.subscription", 2e6, "above zero")])
def test_refusals_write_nothing(auth, route, amount, why):
    with pytest.raises(SystemExit, match=why):
        mod.set_cap(str(auth), route, amount)
    assert auth.read_text() == DOC and not list(auth.parent.glob("*.before-*"))


def test_a_per_item_earlier_in_the_file_is_never_the_one_changed(tmp_path):
    doc = ('{"judgment": {"per_item_max": 2, "per_item": 10},\n "routes": {\n'
           '  "claude-code.subscription": {"unit": "usd_notional", "note": "a } brace \\" quote", "per_item": 2.0}}}\n')
    p = tmp_path / "a.json"
    p.write_text(doc)
    assert mod.set_cap(str(p), "claude-code.subscription", 10) == (2.0, 10.0)
    assert p.read_text() == doc.replace('"per_item": 2.0', '"per_item": 10.0')
