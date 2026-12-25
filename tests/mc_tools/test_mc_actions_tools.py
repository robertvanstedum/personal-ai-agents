"""specs/guild-actions.md, part C: MC's actions tools, offline. The turn binding and the receipt store are stubbed (as in
test_publish_update_offline.py); everything else is real: the portal's signature, CoS's check of it, MC's door and the
store's writer."""
import json
import types
from contextlib import contextmanager
from pathlib import Path

import pytest
from flask import Flask

from core.mc_tools import actions, catalogue, effects, policy as P
from core.mc_tools.service import ToolService
from domains.cos import mc_actions, owner_assertion
from domains.cos.store.writer import StoreWriter

ROOT = Path(__file__).resolve().parents[2]
KEY = "k1:" + "s" * 40
CALLER = types.SimpleNamespace(rule=types.SimpleNamespace(tier=2))


class Effect:
    def __init__(self, log):
        self.log = log

    def finish(self, conn, kind, outcome, *, verified):
        self.log.append((kind, outcome["state"], verified))
        return {"receipt_id": "r-1"}

    def unknown(self, conn):
        self.log.append(("unknown",))


@pytest.fixture
def cos(tmp_path):
    """cos-scheduler's side: the store, MC's door, and the real check of the portal's signature."""
    key = tmp_path / "portal-cos.key"
    key.write_text(KEY)
    environ = {"COS_OWNER_ASSERTION_KEY_FILE": str(key), "COS_OWNER_ASSERTION_ENV": "dev",
               "COS_OWNER_ASSERTION_NONCE_FILE": str(tmp_path / "nonces.sqlite3")}
    writer = StoreWriter(tmp_path / "store", "dev")
    app = Flask(__name__)
    app.register_blueprint(mc_actions.create_blueprint(
        lambda: writer, verified_subject=lambda: owner_assertion.verified_subject(environ)))
    web = app.test_client()

    def post(url, *, data, headers, timeout, allow_redirects):
        r = web.post("/" + url.split("://", 1)[1].split("/", 1)[1], data=data, headers=headers)
        return types.SimpleNamespace(status_code=r.status_code, json=r.get_json)
    return types.SimpleNamespace(writer=writer, post=post, key=str(key), web=web)


@pytest.fixture
def service(cos, monkeypatch):
    svc = ToolService(lambda: None, principal="robert", environment="dev")
    svc.actions = actions.ActionsClient("http://cos-scheduler:8769", cos.key, "dev", post=cos.post)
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


PLAN = {"op": "open", "title": "Morning work plan", "kind": "follow-up", "with": "robert",
        "detail": "Start with the job-health notes, then the unread addenda."}


def test_save_this_for_later_lands_on_the_guild_page_as_mc_s_row(service, cos):
    r = service._actions_write(PLAN, CALLER, None)
    assert (r["status"], r["code"]) == ("done", "actions_saved"), r
    assert "Guild's Actions page" in r["message"] and r["data"]["receipt_id"] == "r-1"
    (row,) = cos.writer.docs("cos.in_flight")
    assert (row["opened_by"], row["desk"], row["with"], row["kind"]) == ("mc", "mc", "robert", "follow-up")
    assert row["comments"][0]["text"] == PLAN["detail"] and row["comments"][0]["author"] == "mc"
    assert service.log == [("guild_actions_write", "saved", True)]


def test_a_retry_in_the_same_note_opens_no_second_row(service, cos):
    first = service._actions_write(PLAN, CALLER, None)
    again = service._actions_write(PLAN, CALLER, None)
    assert again["code"] == "actions_saved" and again["data"]["row"]["item_id"] == first["data"]["row"]["item_id"]
    assert len(cos.writer.docs("cos.in_flight")) == 1 and len(service.log) == 1


def test_read_then_update_comment_and_close(service, cos):
    item = service._actions_write(PLAN, CALLER, None)["data"]["row"]["item_id"]
    listed = service._actions_read({}, CALLER, None)
    assert listed["code"] == "actions_listed" and [r["item_id"] for r in listed["data"]["items"]] == [item]
    row = service._actions_read({"item_id": item}, CALLER, None)["data"]["row"]
    assert row["comments"][0]["text"] == PLAN["detail"]
    up = service._actions_write({"op": "update", "item_id": item, "revision": row["revision"], "status": "doing"}, CALLER, None)
    assert up["code"] == "actions_saved" and up["data"]["row"]["status"] == "doing"
    stale = service._actions_write({"op": "comment", "item_id": item, "revision": row["revision"], "text": "Late."}, CALLER, None)
    assert (stale["status"], stale["code"]) == ("refused", "actions_changed")
    done = service._actions_write({"op": "close", "item_id": item, "revision": up["data"]["row"]["revision"],
                                   "outcome": "done"}, CALLER, None)
    assert done["code"] == "actions_saved" and done["data"]["row"]["closed_at"]
    assert service._actions_read({}, CALLER, None)["data"]["items"] == []


def test_mc_reads_cos_desk_and_may_comment_but_not_change_it(service, cos):
    from datetime import datetime, timezone
    from domains.cos.store import actions_v2 as v2
    hers = v2.serve(cos.writer, v2.BoundCall("dev", "owner", "run:1", datetime.now(timezone.utc)), "open",
                    {"title": "Hers"})["body"]["row"]
    assert service._actions_read({}, CALLER, None)["data"]["items"] == []            # his own desk by default
    assert [r["title"] for r in service._actions_read({"desk": "all"}, CALLER, None)["data"]["items"]] == ["Hers"]
    refused = service._actions_write({"op": "update", "item_id": hers["item_id"], "revision": 1, "status": "doing"}, CALLER, None)
    assert (refused["status"], refused["code"]) == ("refused", "actions_other_desk")
    said = service._actions_write({"op": "comment", "item_id": hers["item_id"], "revision": 1, "text": "Seen."}, CALLER, None)
    assert said["code"] == "actions_saved"


def test_fields_that_do_not_belong_to_the_operation_are_refused_before_anything_is_sent(service, cos):
    r = service._actions_write({"op": "open", "title": "x", "item_id": "IF-abc"}, CALLER, None)
    assert r["code"] == "tool_arguments_invalid" and r["data"]["arguments"]["unknown"] == ["item_id"]
    r = service._actions_write({"op": "close", "outcome": "done"}, CALLER, None)
    assert r["data"]["arguments"]["missing"] == ["item_id", "revision"]
    assert cos.writer.docs("cos.in_flight") == [] and service.log == []


def test_an_unreachable_table_is_unknown_for_a_write_and_never_empty_for_a_read(service, cos):
    def down(*a, **k):
        raise OSError("no route")
    service.actions = actions.ActionsClient("http://cos-scheduler:8769", cos.key, "dev", post=down)
    w = service._actions_write(PLAN, CALLER, None)
    assert (w["status"], w["code"]) == ("unknown", "actions_unconfirmed") and service.log == [("unknown",)]
    r = service._actions_read({}, CALLER, None)
    assert (r["status"], r["code"]) == ("refused", "actions_unavailable") and "items" not in r["data"]


def test_off_or_not_tier_2_is_unavailable(service):
    assert service._actions_write(PLAN, types.SimpleNamespace(rule=None), None)["status"] == "refused"
    service.actions = None
    assert service._actions_read({}, CALLER, None)["status"] == "refused"
    assert service._actions_write(PLAN, CALLER, None)["status"] == "refused"


def test_an_unsigned_or_wrongly_signed_call_reaches_nothing(cos, tmp_path):
    body = {"op": "open", "args": {"title": "x"}, "call_id": "0b0e6a52-1111-4222-8333-444455556666"}
    assert cos.web.post(mc_actions.PATH, json=body).status_code == 403
    other = tmp_path / "other.key"
    other.write_text("k1:" + "x" * 40)
    status, _ = actions.ActionsClient("http://cos-scheduler:8769", str(other), "dev", post=cos.post).call("open", {"title": "x"}, "0b0e6a52-1111")
    assert status == 403 and cos.writer.docs("cos.in_flight") == []


def test_the_client_is_built_only_when_the_page_is_on_and_cos_can_be_reached_and_signed_for(tmp_path):
    env = {"MINIMOI_GUILD_ACTIONS": "1", "COS_BACKEND": "http://cos-scheduler:8769",
           "PORTAL_COS_OWNER_KEY_FILE": str(tmp_path / "k"), "PORTAL_COS_OWNER_ENV": "dev"}
    assert actions.client_from_environ(env).url == "http://cos-scheduler:8769" + mc_actions.PATH
    for missing in env:
        assert actions.client_from_environ({k: v for k, v in env.items() if k != missing}) is None
    assert actions.PATH == mc_actions.PATH == owner_assertion.MC_ACTIONS_PATH


def test_registered_everywhere_a_tool_must_be():
    tools = ("minimoi_actions_read", "minimoi_actions_write")
    assert (P.HANDLERS["actions_read_v1"].tiers, P.HANDLERS["actions_write_v1"].tiers) == (frozenset({1}), frozenset({2}))
    assert "guild.actions.write" in effects.STANDING_CAPABILITIES and "guild.actions.read" not in effects.STANDING_CAPABILITIES
    assert (ROOT / "core/mc_tools/tools.json").read_text() == \
        (ROOT / "services/mc_operations/plugins/minimoi-tools/tools.json").read_text()
    plugin = json.loads((ROOT / "services/mc_operations/plugins/minimoi-tools/openclaw.plugin.json").read_text())
    for tool in tools:
        assert tool in plugin["contracts"]["tools"] and catalogue.capability(tool).startswith("guild.actions.")
    example = json.loads((ROOT / "services/mc_operations/policy/mc-policy.example.json").read_text())
    authority = json.dumps({"schema": P.AUTHORITY_SCHEMA, "revision": example["revision"], "digest": P.digest_of(example),
                            "approved_by": "test", "approved_at": "2026-12-25T00:00:00Z", "ref": "test"}).encode()
    compiled = P.compile_policy(json.dumps(example).encode(), authority)
    assert (compiled.rule_for(tools[0]).tier, compiled.rule_for(tools[1]).tier) == (1, 2)
    # Production's policy is the owner's to approve as a new revision; until he does, it does not carry these rules.
    prod = json.loads((ROOT / "services/mc_operations/policy/mc-policy.prod.json").read_text())
    assert not [r for r in prod["rules"] if r["handler"].startswith("actions_")]


def test_the_catalogue_checks_the_arguments_shape():
    assert catalogue.validate("minimoi_actions_write", dict(PLAN)) == PLAN
    for bad in ({"title": "no op"}, dict(PLAN, op="delete"), dict(PLAN, by="robert"), dict(PLAN, status="done"),
                dict(PLAN, desk="cos")):
        with pytest.raises(Exception):
            catalogue.validate("minimoi_actions_write", bad)
    with pytest.raises(Exception):
        catalogue.validate("minimoi_actions_read", {"desk": "guild"})
