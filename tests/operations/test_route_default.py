"""scripts/operations/route_default.py (specs/mm13-path2.md section 22): a role's route changes and nothing else, checked first,
with a backup, atomically. Run against a copy of the production template."""
import copy
import importlib.util
import json
import os
import stat
from pathlib import Path

import pytest

import core.model_routes as M
from core.model_routes import load_catalogue, route_of, snapshot
from core.model_routes.depth import for_owner_turn
from core.model_routes.picker import VOICE_ROUTES, owner_conversation

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "scripts/operations/production_route_catalogue.json"
SOL = "plan-openai-mid"
spec = importlib.util.spec_from_file_location("route_default", ROOT / "scripts/operations/route_default.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


@pytest.fixture
def cat(tmp_path):
    path = tmp_path / "catalogue.json"
    path.write_bytes(TEMPLATE.read_bytes())
    path.chmod(0o640)
    return path


@pytest.fixture(params=["repository", "builtin"])
def checker(request, monkeypatch):
    if request.param == "builtin":
        monkeypatch.setattr(mod, "REPO", None)
    return request.param


def run(*args):
    return mod.main([str(a) for a in args])


def backups(cat):
    return sorted(cat.parent.glob("catalogue.json.before-*"))


def test_show_prints_each_role_and_writes_nothing(cat, capsys):
    assert run("show", cat) == 0
    out = capsys.readouterr().out
    assert "mc-conversation: api-xai-strong  minimoi-xai-strong  metered_api  depth routes: yes" in out
    assert "mc-private: api-xai-strong  minimoi-xai-strong  metered_api  depth routes: no" in out
    assert "cos chats, Voice openai: plan-openai-strong  gpt-6-astra  subscription" in out
    assert os.listdir(cat.parent) == ["catalogue.json"]


def test_every_role_moves_to_sol_and_only_what_must_change_changes(cat, checker, capsys):
    before = json.loads(cat.read_text())
    assert run("set", cat, "--route", SOL) == 0
    out = capsys.readouterr().out
    after = load_catalogue(cat)
    for name in after["roles"]:
        turn = snapshot(after, name)
        assert (turn["model"], turn["billing_mode"]) == ("gpt-6-sol", "subscription")
    for name in ("mc-conversation", "cos-conversation"):
        assert "depth_routes" not in after["roles"][name]
        assert f"{name}: depth_routes removed" in out
    expected = copy.deepcopy(before)
    for role in expected["roles"].values():
        role["route"] = SOL
        role.pop("depth_routes", None)
    assert after == expected                                     # the revision too
    assert stat.S_IMODE(cat.stat().st_mode) == 0o640
    kept, = backups(cat)
    assert kept.read_bytes() == TEMPLATE.read_bytes() and str(kept) in out
    assert len(os.listdir(cat.parent)) == 2                      # no temporary file stays


def test_one_role_alone(cat):
    assert run("set", cat, "--route", SOL, "--role", "cos-conversation") == 0
    roles = load_catalogue(cat)["roles"]
    assert roles["cos-conversation"]["route"] == SOL
    assert {roles[n]["route"] for n in roles if n != "cos-conversation"} == {"api-xai-strong"}


def test_the_depth_pair_stays_when_the_role_moves_between_its_own_routes(cat, capsys):
    pair = json.loads(cat.read_text())["roles"]["mc-conversation"]["depth_routes"]
    assert run("set", cat, "--route", "api-xai-strong-deep", "--role", "mc-conversation") == 0
    role = load_catalogue(cat)["roles"]["mc-conversation"]
    assert role["route"] == "api-xai-strong-deep" and role["depth_routes"] == pair
    assert "removed" not in capsys.readouterr().out


@pytest.mark.parametrize("args", [
    ("--route", "api-openai-mid"),                                # a failover target, offered to nobody
    ("--route", "gateway-cos-role"),                              # CoS's, not MC's: all or nothing
    ("--route", "no-such-route"),
    ("--route", SOL, "--role", "no-such-role"),
    ("--route", SOL, "--role", "mc-private", "--voice", "openai")])
def test_a_refusal_writes_nothing(cat, checker, capsys, args):
    assert run("set", cat, *args) == 2
    assert capsys.readouterr().err.startswith("REFUSED: ")
    assert cat.read_bytes() == TEMPLATE.read_bytes() and os.listdir(cat.parent) == ["catalogue.json"]


def test_a_route_offered_only_with_a_reason_why_not_is_refused(cat, checker, capsys):
    doc = json.loads(cat.read_text())
    next(r for r in doc["routes"] if r["route_id"] == "plan-anthropic-strong")["offered"]["cos"] = "No sign-in on this host"
    cat.write_text(json.dumps(doc))
    held = cat.read_bytes()
    assert run("set", cat, "--route", "plan-anthropic-strong") == 2
    assert capsys.readouterr().err.startswith("REFUSED: ") and cat.read_bytes() == held


def test_a_second_run_changes_nothing_and_says_so(cat, capsys):
    run("set", cat, "--route", SOL, "--voice", "openai")
    held, inode = cat.read_bytes(), cat.stat().st_ino
    capsys.readouterr()
    assert run("set", cat, "--route", SOL, "--voice", "openai") == 0
    assert "no change" in capsys.readouterr().out
    assert cat.read_bytes() == held and cat.stat().st_ino == inode and len(backups(cat)) == 1


def test_dry_run_writes_nothing(cat, capsys):
    assert run("set", cat, "--route", SOL, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "mc-rooms: api-xai-strong -> plan-openai-mid" in out and "nothing was written" in out
    assert cat.read_bytes() == TEMPLATE.read_bytes() and os.listdir(cat.parent) == ["catalogue.json"]


def test_restore_gives_back_the_original_bytes(cat, checker):
    cat.write_bytes(TEMPLATE.read_bytes() + b"\n")               # not the form json.dumps writes
    original = cat.read_bytes()
    run("set", cat, "--route", SOL)
    assert cat.read_bytes() != original
    assert run("restore", cat, backups(cat)[0]) == 0
    assert cat.read_bytes() == original and stat.S_IMODE(cat.stat().st_mode) == 0o640
    assert len(backups(cat)) == 2                                # the replaced file is kept as well


def test_restore_refuses_a_backup_the_services_would_refuse(cat, checker, tmp_path):
    bad = tmp_path / "bad.json"
    doc = json.loads(TEMPLATE.read_text())
    doc["roles"]["cos-conversation"]["route"] = "plan-anthropic-strong"      # CoS is not signed in to it
    for raw in (json.dumps(doc).encode(), b"{", b"\xff", b"[]"):
        bad.write_bytes(raw)
        assert run("restore", cat, bad) == 2
        assert cat.read_bytes() == TEMPLATE.read_bytes() and backups(cat) == []


def test_a_result_that_fails_the_check_is_never_written(cat, monkeypatch):
    real = mod.change

    def broken(*args):
        new, lines = real(*args)
        del new["roles"]["mc-rooms"]
        return new, lines
    monkeypatch.setattr(mod, "change", broken)
    assert run("set", cat, "--route", SOL) == 2
    assert cat.read_bytes() == TEMPLATE.read_bytes() and os.listdir(cat.parent) == ["catalogue.json"]


def test_a_file_that_changed_meanwhile_is_left_alone(cat):
    with pytest.raises(mod.Refused, match="changed while"):
        mod.write(cat, b"what was read before", b"{}")
    assert cat.read_bytes() == TEMPLATE.read_bytes() and os.listdir(cat.parent) == ["catalogue.json"]


@pytest.mark.parametrize("agent", ["mc", "cos"])
def test_the_owners_chats_follow_the_voice_so_the_role_alone_does_not_move_them(cat, capsys, agent):
    def chat(voice):
        doc = load_catalogue(cat)
        return for_owner_turn(doc, f"{agent}-conversation", owner_conversation(None, agent, voice, doc), "an ordinary question")["model"]
    run("set", cat, "--route", SOL)
    assert "follow these, not the role" in capsys.readouterr().out
    assert chat(None) == chat("openai") == "gpt-6-astra"
    run("set", cat, "--route", SOL, "--voice", "openai")
    assert chat(None) == chat("openai") == "gpt-6-sol"
    assert chat("xai") == "minimoi-xai-strong"                   # an owner who chose the Grok Voice keeps Grok


def _set(doc, path, value):
    for key in path[:-1]:
        doc = doc[key]
    doc[path[-1]] = value


@pytest.mark.parametrize("edit", [
    None,
    (("roles", "mc-rooms", "agent"), "cos"),
    (("roles", "mc-rooms", "route"), "gateway-cos-role"),
    (("roles", "mc-conversation", "route"), SOL),                # keeps a pair it is not in
    (("roles", "mc-conversation", "selectable"), False),
    (("roles", "mc-conversation", "depth_routes", "deep"), "api-xai-strong"),
    (("roles", "mc-conversation", "depth_routes", "deep"), "api-openai-strong"),
    (("roles", "mc-conversation", "depth_routes", "deep"), 3),
    (("roles", "mc-conversation", "depth_routes", "phrase_only"), "yes"),
    (("roles", "mc-conversation", "depth_routes", "other"), SOL),
    (("roles", "mc-private", "depth_routes"), {"quick": "api-xai-strong", "deep": "api-xai-strong-deep"}),
    (("routes", 0, "failover"), "api-anthropic-strong"),
    (("routes", 0, "failover"), "api-xai-strong"),
    (("routes", 0, "failover"), "missing"),
    (("routes", 1, "route_id"), "plan-openai-strong"),
    (("routes", 13, "offered"), None),                            # api-xai-strong, which every role reads
    (("roles",), [])])
def test_the_builtin_check_agrees_with_the_repositorys(tmp_path, edit):
    doc = json.loads(TEMPLATE.read_text())
    if edit:
        _set(doc, *edit)
    path = tmp_path / "c.json"
    path.write_text(json.dumps(doc))

    def refused(check, arg):
        try:
            check(arg)
        except ValueError:
            return True
        return False
    assert refused(mod.builtin_check, doc) == refused(load_catalogue, path) == (edit is not None)


def test_the_repeated_names_are_the_repositorys():
    assert mod.TASK_ROLES == M.TASK_ROLES and mod.DEFAULT_VOICE_ROUTES == VOICE_ROUTES
    assert mod.API_MODEL.pattern == M._API_MODEL.pattern and mod.XAI_MODEL.pattern == M._XAI_MODEL.pattern
    assert route_of(load_catalogue(TEMPLATE), SOL)["model"] == "gpt-6-sol"
