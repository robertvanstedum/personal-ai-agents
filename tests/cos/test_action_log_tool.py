"""specs/action-log.md: Chief of Staff's cos_actions on the Action Log. Everything here is real: the bound listener, her
seat token, the task service's HTTP door and store, and Master Craftsman's seat beside her."""
import hashlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from flask import Flask

from domains.cos import action_log_tool as T
from domains.cos import catch_up
from domains.cos.background_copy import BackgroundCopy
from domains.cos.binding import BindingStore
from domains.cos.in_flight import create_blueprint
from domains.cos.store import api as store_api
from domains.cos.store.writer import StoreWriter
from domains.cos.tool_listener import create_app
from services.partnership_tasks import action_log as AL
from services.partnership_tasks.client import TaskClient, TaskServiceRefused, action_log_client
from services.partnership_tasks.http_api import create_app as tasks_app
from tests.cos.test_catch_up import cos  # noqa: F401  (fixture)
from tests.cos.test_cos_tool_listener import INST, SESSION, TOKEN, USER, auth, live, sealed, tool
from tests.mc_tools.test_mc_actions_tools import Session
from tests.partnership.synth import service as task_service

DAY = (datetime.now(timezone.utc) + timedelta(days=9)).date().isoformat()
OWNER = {"X-Owner": "yes"}


@pytest.fixture
def rig(tmp_path):
    svc = task_service(tmp_path / "tasks", clock=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    svc.bindings._by_hash = {k: replace(b, action_log=frozenset({"read", "write"})) if b.seat in ("mc", "cos") else b
                             for k, b in svc.bindings._by_hash.items()}
    (tmp_path / "action-log").mkdir()
    log = AL.ActionLog(tmp_path / "action-log", environment="synthetic", installation="home", clock=svc._clock)
    session = Session(tasks_app(svc, action_log=log))
    seat = lambda token: TaskClient("http://partnership-tasks:8772", token, session=session)
    bindings = BindingStore(tmp_path / "b" / "bindings.sqlite3", "dev")
    bindings.start_epoch("e1")
    writer = StoreWriter(tmp_path / "store", "dev", action_log_on=True)
    r = SimpleNamespace(log=log, session=session, cos=seat("tok-cos"), mc=seat("tok-mc"), bindings=bindings, writer=writer,
                        changed=[], client=lambda: r.cos)
    app = create_app(bindings=bindings, writer=writer, token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(), wait_s=0,
                     due_reminders=lambda row: pytest.fail("the older reminder store is not used"),
                     own_action=lambda *a: r.changed.append(a), action_log=lambda: r.client())
    r.web = app.test_client()
    assert r.web.post("/internal/cos/v1/instance", json={"instance": INST}, headers=auth()).status_code == 200
    live(bindings)
    r.calls = 0

    def say(operation, call=None, **args):
        r.calls += 1
        return tool(r.web, {"operation": operation, **args}, call=call or f"call-{r.calls}")
    r.say = say
    r.owner = lambda op, args, key=None: (log.read("owner", op, args) if op in AL.READS
                                          else log.write("owner", op, args, key or f"own-{op}-{args.get('revision', 0)}-1"))
    return r


def test_save_this_for_later_lands_on_the_owners_list_and_only_cos_reads_it_back(rig):
    out = rig.say("open", title="Ask about  the lease", detail="He wants the end date first.", due=DAY)
    assert out["status"] == "done", out
    assert "Robert's Action Log" in out["message"] and "first comment" in out["message"] and DAY in out["message"]
    row = out["data"]["row"]
    (kept,) = rig.owner("list", {})["items"]
    assert kept["id"] == row["item_id"] and kept["title"] == "Ask about the lease" and kept["source_ref"].startswith("cos:tc-")
    assert (kept["party"], kept["made_by"], kept["visible_to"], kept["accountable"]) == ("cos", "cos", ["owner", "cos"], ["cos"])
    assert rig.owner("get", {"id": kept["id"]})["reminder"]["due"] == DAY
    listed = rig.say("list", open_only=True)["data"]
    assert listed["open"] == 1 and listed["open_with"]["cos"] == 1 and listed["items"][0]["item_id"] == kept["id"]
    whole = rig.say("get", item_id=kept["id"])["data"]["row"]
    assert whole["comments"][0]["text"] == "He wants the end date first." and whole["comments"][0]["author"] == "cos"
    # Master Craftsman can neither count it, find it nor read it.
    assert rig.mc.action_log("list", {"open_only": False, "query": "lease"})["total"] == 0
    with pytest.raises(TaskServiceRefused, match="not_found"):
        rig.mc.action_log("get", {"id": kept["id"]})
    assert rig.writer.docs("cos.in_flight") == []
    assert rig.bindings.trace("t1")["calls"][0]["receipt_id"] == out["data"]["result"]["receipt_id"]


def test_cos_learns_nothing_of_an_action_kept_with_mc(rig):
    made = rig.mc.action_log("open", {"title": "Private to MC"}, operation_id="mc-open-0001")["action"]
    assert rig.say("list")["data"]["items"] == [] and rig.say("list", open_only=True)["data"]["open"] == 0
    real, made_up = rig.say("get", item_id=made["id"]), rig.say("get", item_id="act-" + "0" * 32)
    assert real == made_up and real["code"] == "not_found"
    for op, more in (("comment", {"text": "hello"}), ("close", {"outcome": "done"}), ("update", {"title": "x"})):
        assert rig.say(op, item_id=made["id"], revision=1, **more)["code"] == "not_found"
    assert rig.owner("get", {"id": made["id"]})["action"]["revision"] == 1


def test_a_host_retry_saves_nothing_twice(rig):
    first = rig.say("open", call="same", title="Once", guildhall=True)
    again = rig.say("open", call="same", title="Once", guildhall=True)
    assert again["data"]["result"]["replayed"] is True and again["data"]["row"] == first["data"]["row"]
    assert rig.owner("list", {})["total"] == 1
    assert rig.say("get", item_id=first["data"]["row"]["item_id"])["data"]["row"]["comments"][0]["text"] == T.GUILDHALL


def test_change_comment_and_close_in_the_words_she_knows(rig):
    row = rig.say("open", title="Prepare the brief", due=DAY)["data"]["row"]
    row = rig.say("update", item_id=row["item_id"], revision=1, status="waiting", **{"with": "robert"})["data"]["row"]
    assert (row["with"], row["status"], row["revision"]) == ("robert", "waiting", 2)
    assert rig.owner("list", {"view": "daily"})["total"] == 1                 # the owner has the next move now
    row = rig.say("comment", item_id=row["item_id"], revision=2, text="Sent.")["data"]["row"]
    stale = rig.say("close", item_id=row["item_id"], revision=2)
    assert stale["status"] == "refused" and stale["code"] == "revision_conflict" and "Nothing was saved" in stale["message"]
    closed = rig.say("close", item_id=row["item_id"], revision=3, outcome="dropped", note="No longer needed.")
    assert closed["data"]["row"]["outcome"] == "dropped" and "reminder is withdrawn" in closed["message"]
    kept = rig.owner("get", {"id": row["item_id"]})
    assert kept["action"]["status"] == "cancelled" and kept["comments"][-1]["text"] == "No longer needed."
    assert rig.say("comment", item_id=row["item_id"], revision=4, text="Noted.")["status"] == "done"
    assert [c[0] for c in rig.changed] == ["open", "update", "comment", "close", "comment"]


@pytest.mark.parametrize("args, code", [
    ({"title": "x", "actor": "robert"}, "unexpected_fields"), ({"title": "x", "party": "mc"}, "unexpected_fields"),
    ({"title": "x", "due": "2020-01-01"}, "invalid"), ({"title": "x", "with": "mc"}, "not_shared"),
    ({"title": "x", "detail": "y" * 4001}, "invalid"), ({"title": "x", "status": "done"}, "use_close_for_completion"),
    ({"title": " "}, "refused"), ({"title": "x", "detail": "y" * 4000, "guildhall": True}, "invalid")])
def test_what_cannot_be_kept_is_refused_and_nothing_is_saved(rig, args, code):
    out = rig.say("open", **args)
    assert (out["status"], out["code"]) == ("refused", code), out
    assert rig.owner("list", {"open_only": False})["total"] == 0


def test_when_the_service_does_not_answer_cos_says_so_and_writes_nowhere(rig):
    rig.session.down = True
    out = rig.say("open", title="Do not lose this")
    assert (out["status"], out["code"]) == ("unknown", "unconfirmed") and "not confirmed as saved" in out["message"]
    read = rig.say("list", open_only=True)
    assert (read["status"], read["code"]) == ("refused", "unavailable") and "items" not in read["data"]
    rig.session.down = False
    assert rig.owner("list", {"open_only": False})["total"] == 0 and rig.writer.docs("cos.in_flight") == []
    assert rig.changed == []


def test_on_without_her_seat_nothing_is_served_and_nothing_falls_back(rig):
    assert action_log_client({"MINIMOI_ACTION_LOG": "1"}, "COS_TASKS_COS_TOKEN_FILE") is None
    rig.client = lambda: None
    for op, args in (("open", {"title": "x"}), ("list", {})):
        assert rig.say(op, **args)["code"] == "tool_unavailable"
    assert rig.writer.docs("cos.in_flight") == []


def test_a_meeting_reads_and_never_writes(rig):
    live(rig.bindings, "m1", 5, scope="meeting")
    kw = dict(run=5, agent="cos-meeting", session="agent:cos-meeting:openai-user:" + USER)
    assert tool(rig.web, {"operation": "list"}, call="m-1", **kw)["status"] == "done"
    assert tool(rig.web, {"operation": "open", "title": "x"}, call="m-2", **kw)["code"] == "read_only"
    assert rig.owner("list", {})["total"] == 0


def test_the_older_list_takes_nothing_new_while_on_and_everything_again_when_off(tmp_path):
    settings = {"COS_STORE_DIR": str(tmp_path / "store"), "COS_STORE_ENVIRONMENT": "dev", "COS_TOOL_BINDINGS_FILE": "x"}

    def page(**more):
        app = Flask("t")
        writer = store_api.install(app, environ={**settings, **more})
        app.register_blueprint(create_blueprint(lambda: writer, is_owner=lambda: True, write_verified=lambda: True))
        return app.test_client()

    def add(client, n, title):
        return client.post("/ui/api/in-flight/open", json={"op_id": f"op-{n:08d}", "title": title,
                                                           "at": datetime.now(timezone.utc).isoformat()})
    off = page()
    assert add(off, 1, "Before").status_code == 200
    on = page(MINIMOI_ACTION_LOG="on")
    refused = add(on, 2, "While on")
    assert refused.status_code == 409 and refused.json["code"] == "action_log_is_on" and "Nothing was saved" in refused.json["message"]
    assert [r["title"] for r in on.get("/ui/api/in-flight").json["open"]] == ["Before"]          # kept, and still readable
    assert add(page(MINIMOI_ACTION_LOG="off"), 3, "After").status_code == 200


# ── the catch-up ──

def _day(rig, path=None):
    copy = BackgroundCopy("Action Log", T.table_reader(rig.cos))
    return copy, catch_up.CatchUp(writer=lambda: pytest.fail("the older list is not read"), board=lambda: None,
                                  actions=lambda: copy, path=path)


def test_the_catch_up_reads_the_action_log_and_tells_only_what_others_changed(rig):
    row = rig.say("open", title="Her own")["data"]["row"]
    rig.mc.action_log("open", {"title": "Private to MC"}, operation_id="mc-open-0001")
    copy, it = _day(rig)
    unread = it.turn()
    assert "could not be read" in unread.text                                  # no copy yet: never "nothing is open"
    assert copy.refresh()
    first = it.turn()
    assert "1 open" in first.text and "read at" in first.text and "Her own" in first.text and "Private to MC" not in first.text
    first.settle(True)
    rig.owner("comment", {"id": row["item_id"], "revision": 1, "text": "Before noon, please."})
    rig.owner("open", {"title": "From his page", "party": "cos"})
    assert copy.refresh()
    news = it.turn()
    assert "comment from robert: “Before noon, please.”" in news.text and "From his page" in news.text
    news.settle(True)
    done = rig.say("close", item_id=row["item_id"], revision=2)["data"]["row"]
    copy.discard()
    it.own_action("close", {}, done)
    assert copy.refresh() and it.turn().text == ""                             # her own change is not news


def test_the_day_it_is_switched_on_is_a_first_look_not_news(rig, tmp_path):
    old = StoreWriter(tmp_path / "older", "dev")
    path = tmp_path / "catch-up.json"
    it = catch_up.CatchUp(writer=lambda: old, board=lambda: None, path=path)
    it.turn().settle(True)
    rig.say("open", title="On the new list")
    copy, it = _day(rig, path)
    assert copy.refresh()
    text = it.turn().text
    assert text.startswith(catch_up.FIRST) and "On the new list" in text


def test_the_copy_reads_an_action_whole_only_when_it_changed(rig):
    for n in range(3):
        rig.say("open", title=f"Item {n}")
    asked = []
    client = SimpleNamespace(action_log=lambda op, args, **kw: asked.append(op) or rig.cos.action_log(op, args, **kw))
    read = T.table_reader(client)
    read()
    assert asked.count("get") == 3
    read()
    assert asked.count("get") == 3
    rig.session.down = True
    with pytest.raises(Exception):
        read()


def test_the_app_itself_chooses_by_the_one_setting(cos, monkeypatch, tmp_path):
    monkeypatch.delenv("MINIMOI_ACTION_LOG", raising=False)
    assert cos._action_log() == (None, None) and cos._actions_copy is None and cos._catch_up()._actions is None
    monkeypatch.setattr(cos, "_catch_up_one", None)
    monkeypatch.setenv("MINIMOI_ACTION_LOG", "on")
    client, changed = cos._action_log()
    assert client() is None and changed == cos._catch_up().own_action          # on without her seat: unavailable, no fallback
    token = tmp_path / "cos.token"
    token.write_text("t" * 40)
    token.chmod(0o600)
    monkeypatch.setenv("PARTNERSHIP_TASKS_URL", "http://partnership-tasks:8772")
    monkeypatch.setenv("COS_TASKS_COS_TOKEN_FILE", str(token))
    client, _ = cos._action_log()
    assert isinstance(client(), TaskClient) and cos._catch_up()._actions() is cos._actions_copy is not None
    pages = {}
    for value in ("on", "off"):
        monkeypatch.setenv("MINIMOI_ACTION_LOG", value)
        pages[value] = cos.app.test_client().get("/ui/flight").get_data(as_text=True)
    assert "cos-action-log.js" in pages["on"] and "cos-in-flight.js" in pages["off"]


def test_the_page_shows_one_list_or_the_other():
    import jinja2
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    env = jinja2.Environment(autoescape=True, loader=jinja2.ChoiceLoader([
        jinja2.FileSystemLoader(root / "domains/cos/templates"),
        jinja2.PrefixLoader({"founders_ui": jinja2.FileSystemLoader(root / "core/founders_ui/templates")})]))
    page = lambda on: env.get_template("cos_ui.html").render(initial_tab="flight", action_log=on, founders_ui_version="t")
    on, off = page(True), page(False)
    assert 'data-actions-src="/guild-next/cos-actions"' in on and "cos-action-log.js" in on and "data-wc-list" in on
    assert "data-fl-body" not in on and "cos-in-flight.js" not in on
    assert "data-fl-body" in off and "cos-in-flight.js" in off and "cos-actions" not in off and "cos-action-log" not in off
