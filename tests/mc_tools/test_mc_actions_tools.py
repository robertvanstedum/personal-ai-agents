"""specs/action-log.md: MC's Action Log tools, offline. The turn binding and the receipt store are stubbed (as in
test_publish_update_offline.py); everything else is real: MC's seat token, the task service's HTTP door and the store."""
import json
import types
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from core.mc_tools import actions, catalogue, effects, policy as P
from core.mc_tools.service import ToolService
from services.partnership_tasks import action_log as AL
from services.partnership_tasks.client import TaskClient
from services.partnership_tasks.http_api import create_app
from tests.partnership.synth import service as task_service

ROOT = Path(__file__).resolve().parents[2]
CALLER = types.SimpleNamespace(rule=types.SimpleNamespace(tier=2))


class Effect:
    def __init__(self, log):
        self.log = log

    def finish(self, conn, kind, outcome, *, verified):
        self.log.append((kind, outcome["state"], verified))
        return {"receipt_id": "r-1"}

    def unknown(self, conn):
        self.log.append(("unknown",))


class Session:
    """requests.Session's one method, answered by the task service's own Flask app."""

    def __init__(self, app):
        self.web, self.down = app.test_client(), False

    def request(self, method, url, *, headers, data, timeout, allow_redirects):
        if self.down:
            import requests
            raise requests.ConnectionError("no route")
        r = self.web.open("/" + url.split("://", 1)[1].split("/", 1)[1], method=method, headers=headers, data=data)
        return types.SimpleNamespace(status_code=r.status_code, json=r.get_json)


@pytest.fixture
def tasks(tmp_path):
    svc = task_service(tmp_path / "tasks")
    svc.bindings._by_hash = {k: replace(b, action_log=frozenset({"read", "write"})) if b.seat in ("mc", "cos") else b
                             for k, b in svc.bindings._by_hash.items()}
    (tmp_path / "action-log").mkdir()
    log = AL.ActionLog(tmp_path / "action-log", environment="synthetic", installation="home", clock=svc._clock)
    session = Session(create_app(svc, action_log=log))
    return types.SimpleNamespace(log=log, session=session, log_service=svc,
                                 client=lambda token: TaskClient("http://partnership-tasks:8772", token, session=session))


@pytest.fixture
def service(tasks, monkeypatch):
    svc = ToolService(lambda: None, principal="robert", environment="dev")
    svc.actions = tasks.client("tok-mc")
    binding = types.SimpleNamespace(conversation_id="c1", note_request_id="n1", context=lambda: None)

    @contextmanager
    def tx():
        yield None
    monkeypatch.setattr(svc, "_tx", tx)
    monkeypatch.setattr(svc, "_bind", lambda conn, caller: binding)
    monkeypatch.setattr(svc, "_bind_again", lambda conn, caller, b: b)
    svc.log, svc.receipted = [], set()

    def begin(conn, b, req, *, operation_id, worker):
        svc.receipted.add(operation_id)
        return Effect(svc.log)
    monkeypatch.setattr(effects, "receipt_exists", lambda conn, principal, environment, op: op in svc.receipted)
    monkeypatch.setattr(effects, "begin_standing_effect", begin)
    monkeypatch.setattr(effects, "reconcile_effect", lambda conn, **kw: None)
    monkeypatch.setattr(effects.RECEIPTS, "read", lambda *a: {"receipt_id": "r-1"})
    return svc


PLAN = {"op": "open", "title": "Morning work plan", "kind": "follow-up", "next_move": "owner", "due": "2026-12-27",
        "detail": "Start with the job-health notes, then the unread addenda."}


def test_save_this_for_later_is_one_call_and_lands_on_the_owners_list(service, tasks):
    r = service._actions_write(PLAN, CALLER, None)
    assert (r["status"], r["code"]) == ("done", "actions_saved"), r
    assert "Action Log" in r["message"] and r["data"]["receipt_id"] == "r-1"
    a = tasks.log.read("owner", "list", {})["items"][0]
    assert (a["made_by"], a["party"], a["visible_to"], a["next_move"], a["kind"]) == \
        ("mc", "mc", ["owner", "mc"], "owner", "follow-up")
    assert a["source_ref"] == "mc:c1:n1"                                   # set by the platform, not the model
    assert tasks.log.read("owner", "get", {"id": a["id"]})["comments"][0]["text"] == PLAN["detail"]
    assert service.log == [("action_log_write", "saved", True)]


def test_a_retry_in_the_same_note_makes_no_second_action(service, tasks):
    first = service._actions_write(PLAN, CALLER, None)
    again = service._actions_write(PLAN, CALLER, None)
    assert again["code"] == "actions_saved" and again["data"]["action"]["id"] == first["data"]["action"]["id"]
    assert tasks.log.read("owner", "list", {})["total"] == 1 and len(service.log) == 1


def test_read_then_update_comment_and_close(service, tasks):
    made = service._actions_write(PLAN, CALLER, None)["data"]["action"]
    listed = service._actions_read({}, CALLER, None)
    assert listed["code"] == "actions_listed" and [a["id"] for a in listed["data"]["items"]] == [made["id"]]
    assert service._actions_read({"view": "needs_me"}, CALLER, None)["data"]["total"] == 1     # he is accountable
    row = service._actions_read({"id": made["id"]}, CALLER, None)
    assert row["data"]["comments"][0]["text"] == PLAN["detail"] and PLAN["title"] in row["message"]
    up = service._actions_write({"op": "update", "id": made["id"], "revision": 1, "status": "doing"}, CALLER, None)
    assert up["data"]["action"]["status"] == "doing"
    stale = service._actions_write({"op": "comment", "id": made["id"], "revision": 1, "text": "Late."}, CALLER, None)
    assert (stale["status"], stale["code"]) == ("refused", "actions_changed")
    done = service._actions_write({"op": "close", "id": made["id"], "revision": 2, "outcome": "done"}, CALLER, None)
    assert done["code"] == "actions_saved" and done["data"]["action"]["closed_at"]
    assert service._actions_read({}, CALLER, None)["data"]["items"] == []


def test_mc_cannot_see_an_action_the_owner_keeps_with_cos_until_it_is_shared(service, tasks):
    hers = tasks.log.write("cos", "open", {"title": "Hers"}, "cos-open-0001")["action"]
    assert service._actions_read({"open_only": False}, CALLER, None)["data"]["total"] == 0
    hidden = service._actions_read({"id": hers["id"]}, CALLER, None)
    assert (hidden["status"], hidden["code"]) == ("refused", "actions_not_found") and "Hers" not in json.dumps(hidden)
    tasks.log.write("owner", "share", {"id": hers["id"], "revision": 1, "visible_to": ["owner", "cos", "mc"]}, "own-share-01")
    assert service._actions_read({"id": hers["id"]}, CALLER, None)["code"] == "actions_row"
    kept = service._actions_write({"op": "update", "id": hers["id"], "revision": 2, "status": "doing"}, CALLER, None)
    assert (kept["status"], kept["code"]) == ("refused", "actions_not_yours")
    assert service._actions_write({"op": "comment", "id": hers["id"], "revision": 2, "text": "Seen."}, CALLER, None)["code"] == "actions_saved"


def test_fields_that_do_not_belong_to_the_operation_are_refused_before_anything_is_sent(service, tasks):
    r = service._actions_write({"op": "open", "title": "x", "id": "act-" + "0" * 32}, CALLER, None)
    assert r["code"] == "tool_arguments_invalid" and r["data"]["arguments"]["unknown"] == ["id"]
    r = service._actions_write({"op": "close", "outcome": "done"}, CALLER, None)
    assert r["data"]["arguments"]["missing"] == ["id", "revision"]
    assert tasks.log.read("owner", "list", {})["total"] == 0 and service.log == []


def test_an_unreachable_service_is_unknown_for_a_write_and_never_empty_for_a_read(service, tasks):
    tasks.session.down = True
    w = service._actions_write(PLAN, CALLER, None)
    assert (w["status"], w["code"]) == ("unknown", "actions_unconfirmed") and service.log == [("unknown",)]
    r = service._actions_read({}, CALLER, None)
    assert (r["status"], r["code"]) == ("refused", "actions_unavailable") and "items" not in r["data"]


def test_off_or_not_tier_2_is_unavailable(service):
    assert service._actions_write(PLAN, types.SimpleNamespace(rule=None), None)["status"] == "refused"
    service.actions = None
    assert service._actions_read({}, CALLER, None)["status"] == "refused"
    assert service._actions_write(PLAN, CALLER, None)["status"] == "refused"


def test_the_client_is_built_only_when_it_is_switched_on_and_the_portal_holds_mc_s_seat(tmp_path):
    env = {"MINIMOI_ACTION_LOG": "1", "PARTNERSHIP_TASKS_URL": "http://partnership-tasks:8772",
           "PARTNERSHIP_MC_TOKEN_FILE": str(tmp_path / "mc.token")}
    assert actions.client_from_environ(env).base == "http://partnership-tasks:8772"
    for missing in env:
        assert actions.client_from_environ({k: v for k, v in env.items() if k != missing}) is None


def test_registered_everywhere_a_tool_must_be():
    tools = ("minimoi_actions_read", "minimoi_actions_write")
    assert (P.HANDLERS["actions_read_v1"].tiers, P.HANDLERS["actions_write_v1"].tiers) == (frozenset({1}), frozenset({2}))
    assert "action_log.write" in effects.STANDING_CAPABILITIES and "action_log.read" not in effects.STANDING_CAPABILITIES
    assert (ROOT / "core/mc_tools/tools.json").read_text() == \
        (ROOT / "services/mc_operations/plugins/minimoi-tools/tools.json").read_text()
    plugin = json.loads((ROOT / "services/mc_operations/plugins/minimoi-tools/openclaw.plugin.json").read_text())
    for tool in tools:
        assert tool in plugin["contracts"]["tools"] and catalogue.capability(tool).startswith("action_log.")
    example = json.loads((ROOT / "services/mc_operations/policy/mc-policy.example.json").read_text())
    authority = json.dumps({"schema": P.AUTHORITY_SCHEMA, "revision": example["revision"], "digest": P.digest_of(example),
                            "approved_by": "test", "approved_at": "2026-12-25T00:00:00Z", "ref": "test"}).encode()
    compiled = P.compile_policy(json.dumps(example).encode(), authority)
    assert (compiled.rule_for(tools[0]).tier, compiled.rule_for(tools[1]).tier) == (1, 2)
    # Production's revision carries the same two rules. They count only once the owner has approved that exact file on the
    # host, and the tools stay unavailable there until the Action Log itself is on (specs/action-log.md).
    prod = json.loads((ROOT / "services/mc_operations/policy/mc-policy.prod.json").read_text())
    pick = lambda doc: [r for r in doc["rules"] if r["handler"].startswith("actions_")]
    assert len(pick(prod)) == 2 and pick(prod) == pick(example)


def test_the_catalogue_checks_the_arguments_shape():
    assert catalogue.validate("minimoi_actions_write", dict(PLAN)) == PLAN
    for bad in ({"title": "no op"}, dict(PLAN, op="share"), dict(PLAN, made_by="owner"), dict(PLAN, status="done"),
                dict(PLAN, visible_to=["owner", "mc", "cos"]), dict(PLAN, party="cos")):
        with pytest.raises(Exception):
            catalogue.validate("minimoi_actions_write", bad)
    with pytest.raises(Exception):
        catalogue.validate("minimoi_actions_read", {"view": "everything"})


def test_a_saved_action_carries_the_thread_of_its_own_conversation_and_no_other(service, tasks, tmp_path):
    """The portal looks the thread up from the turn's conversation and signs the save. The model cannot name one."""
    from core import portal_assertion as PA
    from services.partnership_tasks.http_api import create_app as app_with_key
    keyfile = tmp_path / "owner.key"
    keyfile.write_text("k1:" + "s" * 40)
    used = set()
    tasks.session.web = app_with_key(
        tasks.log_service, action_log=tasks.log, owner_key=PA.load_key(str(keyfile)), owner_env="test",
        owner_subject="owner:1", spend=lambda nonce, expires: not (nonce in used or used.add(nonce))).test_client()
    asked = []
    service.action_thread = lambda conversation: asked.append(conversation) or {"c1": "T-0a1b2c3d"}.get(conversation)
    service.action_context = actions.context_from_environ(
        {"PORTAL_PARTNERSHIP_OWNER_KEY_FILE": str(keyfile), "PORTAL_PARTNERSHIP_OWNER_ENV": "test"})
    named = service._actions_write(dict(PLAN, thread_ref="T-ffffffff"), CALLER, None)       # the model tries to name one
    assert named["code"] == "tool_arguments_invalid" and tasks.log.read("owner", "list", {})["total"] == 0
    saved = service._actions_write(PLAN, CALLER, None)
    assert saved["code"] == "actions_saved" and asked == ["c1"]                              # this turn's conversation
    assert tasks.log.read("owner", "list", {})["items"][0]["thread_ref"] == "T-0a1b2c3d"

    def away(conversation):
        raise RuntimeError("thread store away")
    service.action_thread = away
    plain = service._actions_write(dict(PLAN, title="Saved while the thread store was away"), CALLER, None)
    assert plain["code"] == "actions_saved"
    assert [a["thread_ref"] for a in tasks.log.read("owner", "list", {})["items"]].count(None) == 1
    service.action_thread, service.action_context = (lambda c: "T-0a1b2c3d"), None           # no signing key: no link sent
    bare = service._actions_write(dict(PLAN, title="Saved without a signing key"), CALLER, None)
    assert bare["code"] == "actions_saved" and tasks.log.read("owner", "list", {})["total"] == 3
    assert actions.context_from_environ({}) is None


def test_mc_s_container_allows_both_tools_wherever_it_allows_his_other_tools():
    """Found on staging, 25 December 2026: the plugin carried both tools and MC's configuration allowed neither, so he
    was never offered them and said he could not save."""
    config = (ROOT / "docker/mc-agent-container/openclaw.json").read_text()
    blocks = config.count('"minimoi_working_write"')
    assert blocks == 2
    for tool in ("minimoi_actions_read", "minimoi_actions_write"):
        assert config.count(f'"{tool}"') == blocks, tool
    plugin = json.loads((ROOT / "services/mc_operations/plugins/minimoi-tools/openclaw.plugin.json").read_text())
    assert {"minimoi_actions_read", "minimoi_actions_write"} <= set(plugin["contracts"]["tools"])


def test_the_staging_policy_tool_can_add_both_rules_and_treats_the_write_as_the_owners_standing_decision():
    """Found on staging, 25 December 2026: the installed policy had neither rule, so his save was refused
    (tool_not_in_policy)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("mc_policy_add_actions", ROOT / "scripts/staging/mc_policy_add.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    assert "actions_read_v1" in tool.ALLOWED and "actions_write_v1" in tool.STANDING
    rows = {r["handler"]: r for r in json.loads((ROOT / "services/mc_operations/policy/mc-policy.example.json").read_text())["rules"]
            if r.get("handler", "").startswith("actions_")}
    assert (rows["actions_read_v1"]["tier"], rows["actions_read_v1"]["approval"]) == (1, "none")
    assert (rows["actions_write_v1"]["tier"], rows["actions_write_v1"]["approval"]) == (2, "standing")

