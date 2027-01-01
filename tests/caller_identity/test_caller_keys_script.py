"""scripts/operations/caller_keys.py: the private half goes to the Keychain only, the public half to the file."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.caller_identity import Registry, RegistryError, keys  # noqa: E402
from scripts.operations import caller_keys  # noqa: E402


def test_new_then_check_then_a_second_key_retires_the_first(tmp_path, monkeypatch, capsys):
    path, kept = tmp_path / "keys.json", {}
    monkeypatch.setattr(keys, "_keychain", kept.get)
    monkeypatch.delenv("MINIMOI_CALLER_KEY_CODEX", raising=False)

    def keep(caller, value):
        kept[caller] = value
        return True
    first = caller_keys.new(path, "codex", ["note"], "home", keep=keep)
    assert kept["codex"].split(":")[1] not in path.read_text()
    assert caller_keys.main(["check", "--file", str(path), "--caller", "codex"]) == 0
    assert kept["codex"].split(":")[1] not in capsys.readouterr().out
    entry = json.loads(path.read_text())["callers"]["codex"]
    entry_before = dict(entry["keys"][0])
    from datetime import datetime, timezone
    second = caller_keys.new(path, "codex", ["exchange"], "home", keep=keep, now=datetime(2027, 1, 1, tzinfo=timezone.utc))
    entry = json.loads(path.read_text())["callers"]["codex"]
    assert entry["sources"] == ["exchange", "note"]
    assert [k["kid"] for k in entry["keys"]] == [second, first] and entry["keys"][1] == {**entry_before, "retired": True}
    assert Registry.load(path).key("codex", first) == (True, None)


def test_a_refused_keychain_or_bad_name_changes_no_file(tmp_path):
    path = tmp_path / "keys.json"
    with pytest.raises(SystemExit):
        caller_keys.new(path, "codex", ["note"], "home", keep=lambda *a: False)
    for name, sources in (("Bad Name", ["note"]), ('x" -w y', ["note"]), ("codex", [])):
        with pytest.raises(RegistryError):
            caller_keys.new(path, name, sources, "home", keep=lambda *a: pytest.fail("stored"))
    assert not path.exists()
