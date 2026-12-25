"""specs/action-log.md: the Action Log in the task service. The store, its permissions and its HTTP door, offline.

The cases follow Codex's acceptance list (review of 25 December 2026): one id across a retry, nothing learned about a
private action by an agent not named on it, sharing in steps, a race, a removal, a third agent, and recovery."""
import json
import shutil
from dataclasses import replace

import pytest

from services.partnership_tasks import action_log as AL
from services.partnership_tasks.http_api import create_app
from tests.partnership.synth import NOW, service

PLAN = {"title": "Morning work plan", "kind": "follow-up", "due": "2026-12-27", "next_move": "owner",
        "detail": "Start with the job-health notes, then the unread addenda."}


@pytest.fixture
def env(tmp_path):
    svc = service(tmp_path / "tasks")
    grant = frozenset({"read", "write"})
    svc.bindings._by_hash = {k: replace(b, action_log=grant) if b.origin == "agent" and b.seat in
                             ("mc", "cos", "codex", "worker-a") else b for k, b in svc.bindings._by_hash.items()}
    root = tmp_path / "action-log"
    root.mkdir()
    log = AL.ActionLog(root, environment="synthetic", installation="home", clock=svc._clock)
    n = iter(range(1, 10_000))

    def call(token, operation, args=None, op=None, vouched=False):
        payload = {"operation": operation, "arguments": args or {}}
        if operation in AL.WRITES:
            payload["operation_id"] = op or f"op-{next(n):06d}"
        return AL.execute(svc, token, log, payload, vouched=vouched)

    def refused(token, operation, args=None, op=None):
        with pytest.raises(AL.Refused) as e:
            call(token, operation, args, op)
        return e.value.code, e.value.status
    call.svc, call.log, call.root, call.refused = svc, log, root, refused
    return call


OWNER, MC, COS, CODEX, HELPER = "tok-principal", "tok-mc", "tok-cos", "tok-codex", "tok-worker"


def test_save_this_for_later_is_one_call_with_defaults(env):
    made = env(MC, "open", PLAN)
    a = made["action"]
    assert (a["made_by"], a["party"], a["visible_to"], a["accountable"], a["workers"], a["closers"]) == \
        ("mc", "mc", ["owner", "mc"], ["mc"], ["mc"], ["owner", "mc"])
    assert (a["type"], a["kind"], a["status"], a["priority"], a["next_move"], a["revision"]) == \
        ("action", "follow-up", "open", 2, "owner", 1)
    full = env(OWNER, "get", {"id": a["id"]})
    assert [c["text"] for c in full["comments"]] == [PLAN["detail"]] and full["comments"][0]["author"] == "mc"
    assert full["reminder"]["due"] == "2026-12-27" and full["reminder"]["state"] == "pending"
    assert [h["operation"] for h in full["history"]] == ["open"] and made["receipt_id"].startswith("rcp-")
    assert env(OWNER, "list")["items"][0]["id"] == a["id"]


def test_a_retry_gives_one_id_one_history_entry_and_one_reminder(env):
    first = env(MC, "open", PLAN, op="note-1:save-1")
    again = env(MC, "open", PLAN, op="note-1:save-1")
    assert again["replayed"] and again["action"]["id"] == first["action"]["id"] and again["receipt_id"] == first["receipt_id"]
    full = env(OWNER, "get", {"id": first["action"]["id"]})
    assert len(full["history"]) == 1 and len(full["comments"]) == 1
    assert len(env(OWNER, "list")["items"]) == 1 and len(list((env.root / "reminders").iterdir())) == 1
    assert env.refused(MC, "open", dict(PLAN, title="Another"), op="note-1:save-1") == ("operation_id_reused", 409)
    # the same operation id from another caller is another operation
    assert env(COS, "open", PLAN, op="note-1:save-1")["action"]["id"] != first["action"]["id"]


def test_every_record_has_its_own_id_and_no_id_holds_the_title(env):
    a = env(MC, "open", PLAN)["action"]
    env(MC, "comment", {"id": a["id"], "revision": 1, "text": "Second thought."})
    full = env(OWNER, "get", {"id": a["id"]})
    ids = [a["id"], full["reminder"]["id"], *[c["id"] for c in full["comments"]], *[h["id"] for h in full["history"]],
           *[h["receipt_id"] for h in full["history"]]]
    assert len(set(ids)) == len(ids) == 8
    for prefix, group in (("act-", ids[:1]), ("rem-", ids[1:2]), ("cmt-", ids[2:4]), ("his-", ids[4:6]), ("rcp-", ids[6:])):
        assert all(i.startswith(prefix) and len(i) == len(prefix) + 32 for i in group)
    assert not any(w in " ".join(ids).lower() for w in ("morning", "plan"))


def test_an_agent_not_named_on_an_action_learns_nothing(env):
    a = env(MC, "open", PLAN)["action"]
    assert env.refused(COS, "get", {"id": a["id"]}) == ("not_found", 404)
    assert env.refused(COS, "get", {"id": "act-" + "0" * 32}) == ("not_found", 404)      # the same answer
    assert env.refused(COS, "comment", {"id": a["id"], "revision": 1, "text": "x"}) == ("not_found", 404)
    assert env.refused(COS, "close", {"id": a["id"], "revision": 1}) == ("not_found", 404)
    for args in ({}, {"query": "morning"}, {"open_only": False}, {"view": "daily"}, {"agent": "mc"}):
        seen = env(COS, "list", args)
        assert (seen["items"], seen["total"], seen["counts"]) == ([], 0, {})
    assert env(COS, "reminders_due", {"on": "2027-01-01"})["reminders"] == []
    assert [r["action_id"] for r in env(MC, "reminders_due", {"on": "2027-01-01"})["reminders"]] == [a["id"]]
    # a reminder record holds ids and a date, never the title
    stored = json.loads(next((env.root / "reminders").iterdir()).read_text())
    assert set(stored) == {"record", "schema_version", "id", "action_id", "due", "due_timezone", "state", "notice", "created_at",
                           "updated_at"}


def test_the_owner_shares_in_steps_and_a_race_has_one_winner(env):
    a = env(MC, "open", PLAN)["action"]
    assert env.refused(MC, "share", {"id": a["id"], "revision": 1, "visible_to": ["owner", "mc", "cos"]}) == \
        ("only_the_owner_shares", 403)
    r2 = env(OWNER, "share", {"id": a["id"], "revision": 1, "visible_to": ["owner", "mc", "cos"]})["action"]
    assert env(COS, "get", {"id": a["id"]})["action"]["title"] == PLAN["title"]        # read only
    assert env.refused(COS, "update", {"id": a["id"], "revision": 2, "status": "doing"}) == ("not_a_worker", 403)
    assert env.refused(COS, "close", {"id": a["id"], "revision": 2}) == ("not_a_closer", 403)
    env(COS, "comment", {"id": a["id"], "revision": 2, "text": "I can take the addenda."})
    r4 = env(OWNER, "share", {"id": a["id"], "revision": 3, "workers": ["mc", "cos"]})["action"]
    assert (r2["revision"], r4["revision"]) == (2, 4)
    # two partners claim it from the same revision: one wins
    won = env(COS, "update", {"id": a["id"], "revision": 4, "status": "doing", "next_move": "cos"})["action"]
    assert env.refused(MC, "update", {"id": a["id"], "revision": 4, "status": "doing", "next_move": "mc"}) == \
        ("revision_conflict", 409)
    assert (won["next_move"], won["revision"]) == ("cos", 5)


def test_removing_an_agent_closes_everything_to_it_even_an_old_request(env):
    a = env(MC, "open", PLAN)["action"]
    env(OWNER, "share", {"id": a["id"], "revision": 1, "visible_to": ["owner", "mc", "cos"], "workers": ["mc", "cos"]})
    env(COS, "update", {"id": a["id"], "revision": 2, "priority": 1}, op="cos-change-1")
    env(OWNER, "share", {"id": a["id"], "revision": 3, "visible_to": ["owner", "mc"], "workers": ["mc"]})
    assert env.refused(COS, "get", {"id": a["id"]}) == ("not_found", 404)
    assert env.refused(COS, "update", {"id": a["id"], "revision": 2, "priority": 1}, op="cos-change-1") == ("not_found", 404)
    assert env(COS, "list", {"open_only": False})["total"] == 0


def test_any_agent_can_be_the_other_party_and_a_new_one_sees_nothing_old(env):
    mine = env(MC, "open", PLAN)["action"]
    review = env(OWNER, "open", {"title": "Review the record shape", "party": "codex", "kind": "research"})["action"]
    assert (review["party"], review["visible_to"], review["accountable"], review["made_by"]) == \
        ("codex", ["owner", "codex"], ["codex"], "owner")
    assert [i["id"] for i in env(CODEX, "list")["items"]] == [review["id"]]
    assert env.refused(CODEX, "get", {"id": mine["id"]}) == ("not_found", 404)
    env(CODEX, "close", {"id": review["id"], "revision": 1, "note": "Checked."})
    assert env.refused(OWNER, "open", {"title": "x"}) == ("party_required", 400)
    assert env.refused(MC, "open", {"title": "x", "party": "cos"}) == ("only_the_owner_shares", 403)
    assert env(OWNER, "open", {"title": "Mine to do", "party": "mc", "accountable": "owner"})["action"]["closers"] == ["owner"]


def test_the_owner_sees_everything_and_his_daily_view_is_what_needs_him(env):
    waits = env(MC, "open", PLAN)["action"]                                             # next move: the owner
    env(COS, "open", {"title": "CoS is on this"})
    helper = env(HELPER, "open", {"title": "Helper chore"})["action"]
    everything = env(OWNER, "list")
    assert everything["total"] == 3 and everything["counts"] == {"open": 3}
    assert [i["id"] for i in env(OWNER, "list", {"view": "daily"})["items"]] == [waits["id"]]
    env(OWNER, "pick", {"id": helper["id"], "revision": 1, "picked": True})
    assert {i["id"] for i in env(OWNER, "list", {"view": "daily"})["items"]} == {waits["id"], helper["id"]}
    assert [i["title"] for i in env(OWNER, "list", {"agent": "cos"})["items"]] == ["CoS is on this"]
    assert env.refused(MC, "pick", {"id": waits["id"], "revision": 1, "picked": True}) == ("only_the_owner_picks", 403)


def test_closing_cancels_the_reminder_and_only_the_owner_reopens(env):
    a = env(MC, "open", PLAN)["action"]
    assert env.refused(MC, "update", {"id": a["id"], "revision": 1, "status": "done"}) == ("use_close_to_finish", 400)
    closed = env(OWNER, "close", {"id": a["id"], "revision": 1, "outcome": "cancelled"})["action"]
    assert (closed["status"], closed["outcome"]) == ("cancelled", "cancelled") and closed["closed_at"] == NOW
    assert env(OWNER, "get", {"id": a["id"]})["reminder"] is None
    assert env(MC, "reminders_due", {"on": "2027-01-01"})["reminders"] == []
    assert env(OWNER, "list")["total"] == 0 and env(OWNER, "list", {"open_only": False})["total"] == 1
    assert env.refused(MC, "reopen", {"id": a["id"], "revision": 2}) == ("only_the_owner_reopens", 403)
    again = env(OWNER, "reopen", {"id": a["id"], "revision": 2})["action"]
    assert again["status"] == "open" and env(OWNER, "get", {"id": a["id"]})["reminder"]["state"] == "pending"


def test_a_sent_reminder_is_not_sent_again_until_the_date_changes(env):
    a = env(MC, "open", PLAN)["action"]
    (due,) = env(MC, "reminders_due", {"on": "2026-12-27"})["reminders"]
    env(MC, "reminder_sent", {"reminder_id": due["id"]})
    assert env(MC, "reminders_due", {"on": "2026-12-27"})["reminders"] == []
    env(MC, "update", {"id": a["id"], "revision": 1, "priority": 1})       # sending is not an edit: no new revision
    assert env(MC, "reminders_due", {"on": "2026-12-31"})["reminders"] == []
    env(MC, "update", {"id": a["id"], "revision": 2, "due": "2026-12-30"})
    (moved,) = env(MC, "reminders_due", {"on": "2026-12-31"})["reminders"]
    assert moved["id"] == due["id"] and moved["due"] == "2026-12-30"


def test_notes_and_the_thread_reference(env):
    note = env(MC, "open", {"type": "note", "title": "The staging host restarts at 04:40",
                            "thread_ref": "T-0a1b2c3d", "source_ref": "mc-floor:c-123:note-9"}, vouched=True)["action"]
    assert (note["type"], note["kind"], note["thread_ref"], note["source_ref"]) == \
        ("note", None, "T-0a1b2c3d", "mc-floor:c-123:note-9")
    assert env(OWNER, "list", {"type": "note"})["total"] == 1 and env(OWNER, "list", {"type": "action"})["total"] == 0
    with pytest.raises(AL.Refused) as bad:
        env(MC, "open", {"title": "x", "thread_ref": "see thread 12"}, vouched=True)
    assert (bad.value.code, bad.value.status) == ("thread_ref_invalid", 400)


def test_nobody_names_a_work_thread_but_the_portal(env):
    """Codex's pre-save review: a caller cannot attach a thread of its choosing. Only a request the portal signed as
    carrying its own conversation context may hold ``thread_ref``."""
    for token in (MC, COS, OWNER):
        args = {"title": "x", "thread_ref": "T-0a1b2c3d", **({"party": "mc"} if token == OWNER else {})}
        assert env.refused(token, "open", args) == ("thread_ref_is_set_by_the_platform", 403)
    assert env(OWNER, "list", {"open_only": False})["total"] == 0
    first = env(MC, "open", {"title": "Saved before the thread existed"}, op="thread-retry-0001")
    again = env(MC, "open", {"title": "Saved before the thread existed", "thread_ref": "T-0a1b2c3d"},
                op="thread-retry-0001", vouched=True)                       # the same request, retried later
    assert again["replayed"] and again["action"]["id"] == first["action"]["id"] and again["action"]["thread_ref"] is None


def test_the_door_takes_a_thread_reference_only_with_the_portals_signature_over_that_request(env):
    import json as _json
    from core import portal_assertion as PA
    from services.partnership_tasks.http_api import CONTEXT_AUDIENCE, CONTEXT_HEADER, CONTEXT_SUBJECT, OWNER_AUDIENCE, OWNER_HEADER
    key, used = ("k1", b"s" * 40), set()
    spend = lambda nonce, expires: not (nonce in used or used.add(nonce))
    app = create_app(env.svc, action_log=env.log, owner_key=key, owner_env="test", owner_subject="owner:1", spend=spend).test_client()

    def signed(body, *, audience=CONTEXT_AUDIENCE, subject=CONTEXT_SUBJECT, with_key=key):
        raw = _json.dumps(body).encode()
        return raw, PA.sign(with_key, audience=audience, subject=subject, method="POST", target="/v1/action-log", body=raw, env="test")

    def post(body, header=None, name=CONTEXT_HEADER, token=MC, sent=None):
        raw = sent if sent is not None else _json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json", **({name: header} if header else {})}
        return app.post("/v1/action-log", data=raw, headers=headers)
    body = lambda n, ref="T-0a1b2c3d": {"operation": "open", "arguments": {"title": "From a conversation", "thread_ref": ref},
                                        "operation_id": f"thread-http-{n:04d}"}
    assert post(body(1)).json == {"error": "thread_ref_is_set_by_the_platform"}             # no signature
    raw, header = signed(body(2))
    made = post(body(2), header, sent=raw)
    assert made.status_code == 200 and made.json["action"]["thread_ref"] == "T-0a1b2c3d"
    _, other = signed(body(3, "T-ffffffff"))                                                 # signed for another thread
    assert post(body(3), other).json == {"error": "thread_ref_is_set_by_the_platform"}
    assert post(body(4), signed(body(4), with_key=("k1", b"x" * 40))[1]).status_code == 403  # not the portal's key
    assert post(body(5), signed(body(5), audience=OWNER_AUDIENCE, subject="owner:1")[1]).status_code == 403   # an owner signature is not this
    raw, header = signed({"operation": "list", "arguments": {}})                             # and this is not an owner signature
    assert app.post("/v1/action-log", data=raw, headers={"Authorization": "Bearer " + OWNER, "Content-Type": "application/json",
                                                           OWNER_HEADER: header}).status_code == 401
    assert env(OWNER, "list", {"open_only": False})["total"] == 1


def test_who_may_call_at_all(env):
    with pytest.raises(PermissionError):                       # a seat without the permission
        env("tok-claude-code", "list")
    with pytest.raises(PermissionError):                       # not an agent or the owner
        env("tok-platform", "list")
    with pytest.raises(PermissionError):
        env("tok-revoked", "list")
    with pytest.raises(ValueError):                            # the request cannot say who is calling
        AL.execute(env.svc, MC, env.log, {"operation": "open", "arguments": {"title": "x", "made_by": "owner"},
                                         "operation_id": "op-forged-1"})
    with pytest.raises(ValueError):
        AL.execute(env.svc, MC, env.log, {"operation": "list", "arguments": {}, "actor": "owner"})
    assert env.refused(MC, "open", {"title": "x"}, op="short") == ("operation_id_invalid", 400)


def test_the_record_is_flat_and_the_files_are_the_journal_folded(env):
    a = env(MC, "open", PLAN)["action"]
    env(MC, "update", {"id": a["id"], "revision": 1, "status": "doing"})
    on_disk = json.loads((env.root / "actions" / (a["id"] + ".json")).read_text())
    assert on_disk == env(OWNER, "get", {"id": a["id"]})["action"] and on_disk["schema_version"] == 1
    for key, value in on_disk.items():                          # scalars, or lists of agent ids: loadable as rows
        assert value is None or isinstance(value, (str, int, bool)) or \
            (key in AL.LISTS and all(isinstance(v, str) for v in value)), key
    assert all(on_disk[k].endswith("+00:00") for k in ("created_at", "updated_at"))    # UTC, the service's ISO form


def test_a_crash_between_the_line_and_the_file_is_repaired_and_a_torn_line_is_ignored(env):
    a = env(MC, "open", PLAN)["action"]
    (env.root / "actions" / (a["id"] + ".json")).unlink()       # the file never reached the disk
    with open(env.root / "journal.jsonl", "ab") as f:
        f.write(b'{"schema_version": 1, "action": {"id": "act-torn')    # a write cut short
    fresh = AL.ActionLog(env.root, environment="synthetic", installation="home", clock=env.svc._clock)
    assert fresh.read("owner", "get", {"id": a["id"]})["action"]["title"] == PLAN["title"]
    fresh.write("owner", "pick", {"id": a["id"], "revision": 1, "picked": True}, "op-after-crash")
    assert json.loads((env.root / "actions" / (a["id"] + ".json")).read_text())["owner_picked"] is True


def test_a_second_process_and_a_restored_backup_see_the_same_list(env, tmp_path):
    a = env(MC, "open", PLAN, op="note-7:save-1")["action"]
    other = AL.ActionLog(env.root, environment="synthetic", installation="home", clock=env.svc._clock)
    assert other.write("mc", "open", {k: PLAN[k] for k in PLAN}, "note-7:save-1")["replayed"]
    other.write("mc", "comment", {"id": a["id"], "revision": 1, "text": "From the other process."}, "op-other-1")
    assert len(env(OWNER, "get", {"id": a["id"]})["comments"]) == 2
    backup = tmp_path / "restored"
    shutil.copytree(env.root, backup)
    restored = AL.ActionLog(backup, environment="synthetic", installation="home", clock=env.svc._clock)
    assert restored.read("owner", "get", {"id": a["id"]}) == env(OWNER, "get", {"id": a["id"]})


def test_the_http_door(env, tmp_path):
    app = create_app(env.svc, action_log=env.log).test_client()

    def post(token, body):
        return app.post("/v1/action-log", json=body, headers={"Authorization": "Bearer " + token} if token else {})
    assert post(None, {}).status_code == 401
    made = post(MC, {"operation": "open", "arguments": PLAN, "operation_id": "http-open-1"})
    assert made.status_code == 200 and made.json["action"]["party"] == "mc"
    assert made.headers["Cache-Control"] == "no-store, private"
    hidden = post(COS, {"operation": "get", "arguments": {"id": made.json["action"]["id"]}})
    assert (hidden.status_code, hidden.json) == (404, {"error": "not_found"})
    stale = post(MC, {"operation": "update", "arguments": {"id": made.json["action"]["id"], "revision": 9, "priority": 1},
                      "operation_id": "http-update-1"})
    assert (stale.status_code, stale.json["error"]) == (409, "revision_conflict")
    assert post(MC, {"operation": "erase", "arguments": {}}).status_code == 400
    assert post("tok-claude-code", {"operation": "list", "arguments": {}}).status_code == 403
    assert post(OWNER, {"operation": "list", "arguments": {}}).status_code == 401      # no owner signature, no owner
    off = create_app(env.svc).test_client()
    assert off.post("/v1/action-log", json={}, headers={"Authorization": "Bearer " + MC}).json == {"error": "action_log_disabled"}


def test_a_binding_gives_the_permission_only_to_an_agent_seat():
    from services.partnership_tasks.auth import Bindings, token_sha256
    base = {"binding_id": "bind-x1", "token_sha256": token_sha256("t"), "seat": "mc", "principal": "robert",
            "environment": "synthetic", "origin": "agent", "scopes": ["personal"], "read_scopes": ["personal"],
            "operations": [], "action_log": ["read", "write"]}
    assert Bindings([base]).resolve("t", NOW).action_log == frozenset({"read", "write"})
    assert Bindings([{k: v for k, v in base.items() if k != "action_log"}]).resolve("t", NOW).action_log == frozenset()
    with pytest.raises(ValueError):
        Bindings([dict(base, origin="platform", seat="platform")])
    with pytest.raises(ValueError):
        Bindings([dict(base, action_log=["erase"])])


def test_the_service_starts_it_only_in_a_folder_of_its_own(tmp_path, monkeypatch):
    from services.partnership_tasks import http_api
    store = tmp_path / "data" / "store"
    store.mkdir(parents=True)
    svc = service(tmp_path / "tasks")
    monkeypatch.delenv("PARTNERSHIP_ACTION_LOG_ROOT", raising=False)
    assert http_api._action_log(store, "synthetic", svc) is None                      # off unless named
    monkeypatch.setenv("PARTNERSHIP_INSTALLATION", "home")
    for bad in (store, store / "action-log", tmp_path / "data" / "action-log", tmp_path / "data", "relative/path"):
        if not isinstance(bad, str):
            bad.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("PARTNERSHIP_ACTION_LOG_ROOT", str(bad))
        with pytest.raises(SystemExit):
            http_api._action_log(store, "synthetic", svc)
    own = tmp_path / "action-log"
    own.mkdir()
    monkeypatch.setenv("PARTNERSHIP_ACTION_LOG_ROOT", str(own))
    assert http_api._action_log(store, "synthetic", svc).root == own.resolve()


def test_the_compose_add_on_gives_the_folder_to_the_task_service_only():
    import yaml
    from pathlib import Path
    overlay = yaml.safe_load((Path(__file__).resolve().parents[2] / "docker-compose.action-log.yml").read_text())
    assert list(overlay["services"]) == ["partnership-tasks"]
    (mount,) = overlay["services"]["partnership-tasks"]["volumes"]
    assert mount["target"] == "/action-log" and "MINIMOI_ACTION_LOG_STATE:?" in mount["source"]
    assert overlay["services"]["partnership-tasks"]["environment"]["PARTNERSHIP_ACTION_LOG_ROOT"] == "/action-log"


def test_ids_are_random_and_a_retry_still_returns_the_same_ones(env):
    one = env(MC, "open", PLAN, op="same-words-1")["action"]["id"]
    two = env(MC, "open", PLAN, op="same-words-2")["action"]["id"]       # the same words again: another id
    assert one != two
    env.log._actions.clear(); env.log._operations.clear(); env.log._offset = 0      # as after a restart
    assert env(MC, "open", PLAN, op="same-words-1")["action"]["id"] == one
    assert env(OWNER, "list")["total"] == 2


def test_a_due_date_is_a_day_in_a_named_calendar(tmp_path):
    svc = service(tmp_path / "tasks")
    (tmp_path / "al").mkdir()
    log = AL.ActionLog(tmp_path / "al", environment="synthetic", installation="home", clock=svc._clock,
                       due_timezone="America/Chicago")
    a = log.write("owner", "open", {"title": "Dated", "party": "mc", "due": "2026-12-27"}, "op-dated-01")["action"]
    assert (a["due"], a["due_timezone"]) == ("2026-12-27", "America/Chicago")
    assert log.read("owner", "get", {"id": a["id"]})["reminder"]["due_timezone"] == "America/Chicago"
    cleared = log.write("owner", "update", {"id": a["id"], "revision": 1, "due": None}, "op-dated-02")["action"]
    assert (cleared["due"], cleared["due_timezone"]) == (None, None)
    with pytest.raises(ValueError):
        AL.ActionLog(tmp_path / "al", environment="synthetic", installation="home", clock=svc._clock, due_timezone="Mars/Base")


def test_a_note_can_point_to_an_action_the_caller_sees_and_the_link_gives_nothing(env):
    plan = env(MC, "open", PLAN)["action"]
    note = env(MC, "open", {"type": "note", "title": "Addenda are in the Vault", "about_id": plan["id"]})["action"]
    assert note["about_id"] == plan["id"]
    hers = env(COS, "open", {"title": "Hers"})["action"]
    assert env.refused(MC, "open", {"type": "note", "title": "x", "about_id": hers["id"]}) == ("not_found", 404)
    assert env.refused(MC, "open", {"title": "x", "about_id": plan["id"]}) == ("about_is_for_notes", 400)
    env(OWNER, "share", {"id": note["id"], "revision": 1, "visible_to": ["owner", "mc", "cos"]})
    assert env(COS, "get", {"id": note["id"]})["action"]["about_id"] == plan["id"]       # she sees the note
    assert env.refused(COS, "get", {"id": plan["id"]}) == ("not_found", 404)             # and still not the action


def test_helper_items_all_of_them_in_all_and_in_daily_only_what_needs_him_or_he_picked(env):
    made = {name: env(HELPER, "open", {"title": name, **extra})["action"] for name, extra in (
        ("neither", {}), ("needs owner", {"next_move": "owner"}), ("picked", {}), ("both", {"next_move": "owner"}))}
    for name in ("picked", "both"):
        made[name] = env(OWNER, "pick", {"id": made[name]["id"], "revision": 1, "picked": True})["action"]
    daily = lambda: sorted(i["title"] for i in env(OWNER, "list", {"view": "daily"})["items"])
    assert env(OWNER, "list")["total"] == 4 and daily() == ["both", "needs owner", "picked"]
    env(OWNER, "pick", {"id": made["both"]["id"], "revision": 2, "picked": False})        # one condition cleared
    assert daily() == ["both", "needs owner", "picked"]
    env(HELPER, "update", {"id": made["both"]["id"], "revision": 3, "next_move": "worker-a"})   # the last one cleared
    assert daily() == ["needs owner", "picked"]
    assert env(OWNER, "list")["total"] == 4 and env(HELPER, "get", {"id": made["both"]["id"]})["action"]["status"] == "open"


def test_every_stored_record_matches_the_versioned_shape(env):
    import jsonschema
    from pathlib import Path
    schema = json.loads((Path(__file__).resolve().parents[2] / "contracts/action-log/v1/records.schema.json").read_text())
    check = lambda kind, value: jsonschema.Draft202012Validator(
        {"$ref": "#/$defs/" + kind, "$defs": schema["$defs"]}).validate(value)
    a = env(MC, "open", PLAN)["action"]
    env(MC, "comment", {"id": a["id"], "revision": 1, "text": "More."})
    env(OWNER, "share", {"id": a["id"], "revision": 2, "visible_to": ["owner", "mc", "cos"]})
    env(OWNER, "open", {"type": "note", "title": "A note", "party": "codex", "about_id": a["id"]})
    env(OWNER, "close", {"id": a["id"], "revision": 3, "note": "Done."})
    lines = [json.loads(l) for l in (env.root / "journal.jsonl").read_text().splitlines()]
    assert len(lines) == 5
    for line in lines:
        check("journal_line", line)
    for path in (env.root / "actions").iterdir():
        check("action", json.loads(path.read_text()))
    for path in (env.root / "reminders").iterdir():
        check("reminder", json.loads(path.read_text()))


def test_ids_that_already_exist_on_chief_of_staffs_rows_fit_the_shape_unchanged(env):
    """Codex's pre-save review: a moved reminder and a moved receipt keep the ids they have today
    (domains/cos/reminders.py and domains/cos/store/writer.py). The service still makes only the new form."""
    import jsonschema
    from pathlib import Path
    schema = json.loads((Path(__file__).resolve().parents[2] / "contracts/action-log/v1/records.schema.json").read_text())
    valid = lambda kind, value: jsonschema.Draft202012Validator(
        {"$ref": "#/$defs/" + kind, "$defs": schema["$defs"]}).is_valid(value)
    env(MC, "open", PLAN)
    line = json.loads((env.root / "journal.jsonl").read_text().splitlines()[0])
    entries = {e["record"]: e for e in line["entries"]}
    receipt, history, reminder = entries["receipt"], entries["history"], entries["reminder"]
    assert receipt["id"].startswith("rcp-") and len(receipt["id"]) == 36 and len(reminder["id"]) == 36
    old_receipt, old_reminder, old_action = "rcpt-0123456789abcdef", "rem-0123456789ab", "IF-op-20261201-abc"
    assert valid("receipt", dict(receipt, id=old_receipt, action_id=old_action))
    assert valid("history", dict(history, receipt_id=old_receipt, action_id=old_action))
    assert valid("reminder", dict(reminder, id=old_reminder, action_id=old_action))
    for bad in ("rcpt-0123", "rcp-0123456789abcdef", "rcpt-" + "0" * 32, "receipt for the plan"):
        assert not valid("receipt", dict(receipt, id=bad))
    for bad in ("rem-0123", "rem-" + "0" * 16, "rem-call-the-bank"):
        assert not valid("reminder", dict(reminder, id=bad))


def test_the_records_load_into_tables_and_come_back_the_same(env):
    """Codex's check 3: the shape goes into relational tables and is rebuilt with no invented default and no parsing
    of display text."""
    import sqlite3
    a = env(MC, "open", PLAN)["action"]
    env(MC, "comment", {"id": a["id"], "revision": 1, "text": "More."})
    env(OWNER, "share", {"id": a["id"], "revision": 2, "visible_to": ["owner", "mc", "cos"], "workers": ["mc", "cos"]})
    env(OWNER, "open", {"type": "note", "title": "A note", "party": "codex", "about_id": a["id"]})
    actions = [json.loads(p.read_text()) for p in sorted((env.root / "actions").iterdir())]
    entries = [e for l in (env.root / "journal.jsonl").read_text().splitlines() for e in json.loads(l)["entries"]]
    scalar = [k for k in actions[0] if k not in AL.LISTS]
    db = sqlite3.connect(":memory:")
    db.execute(f"create table actions ({', '.join(scalar)}, primary key (id))")
    db.execute("create table action_agents (action_id, role, position, agent_id, primary key (action_id, role, position))")
    db.execute("create table comments (id primary key, action_id, author, at, text, schema_version)")
    db.execute("create table history (id primary key, action_id, revision, operation, actor, at, receipt_id, schema_version)")
    db.execute("create table history_changes (history_id, field, value_from, value_to, primary key (history_id, field))")
    for act in actions:
        db.execute(f"insert into actions values ({', '.join('?' * len(scalar))})", [act[k] for k in scalar])
        for role in AL.LISTS:
            db.executemany("insert into action_agents values (?, ?, ?, ?)",
                           [(act["id"], role, n, agent) for n, agent in enumerate(act[role])])
    for e in entries:
        if e["record"] == "comment":
            db.execute("insert into comments values (?, ?, ?, ?, ?, ?)",
                       [e[k] for k in ("id", "action_id", "author", "at", "text", "schema_version")])
        elif e["record"] == "history":
            db.execute("insert into history values (?, ?, ?, ?, ?, ?, ?, ?)", [e[k] for k in (
                "id", "action_id", "revision", "operation", "actor", "at", "receipt_id", "schema_version")])
            db.executemany("insert into history_changes values (?, ?, ?, ?)", [
                (e["id"], f, json.dumps(c["from"]), json.dumps(c["to"])) for f, c in e["changes"].items()])
    rebuilt = []
    for row in db.execute(f"select {', '.join(scalar)} from actions order by id"):
        act = dict(zip(scalar, row))
        act["owner_picked"] = bool(act["owner_picked"])                      # the one type sqlite has no column for
        for role in AL.LISTS:
            act[role] = [r[0] for r in db.execute(
                "select agent_id from action_agents where action_id = ? and role = ? order by position", (act["id"], role))]
        rebuilt.append(act)
    assert rebuilt == sorted(actions, key=lambda x: x["id"])
    assert db.execute("select count(*) from comments").fetchone()[0] == 2
    assert [r[0] for r in db.execute("select revision from history where action_id = ? order by revision", (a["id"],))] == [1, 2, 3]
    joined = db.execute("select c.text from comments c join actions a on a.id = c.action_id where a.title = ?",
                        (PLAN["title"],)).fetchall()
    assert sorted(t for (t,) in joined) == ["More.", PLAN["detail"]]


def test_every_receipt_reminder_and_history_entry_loads_into_tables_and_comes_back_the_same(env):
    """Codex's pre-save review: the round trip covers receipts, reminders and the complete history, not only actions.
    Each kind gets one table of plain columns; a history entry's changes get a child table. A reminder keeps one id
    through a new date and a close, so its states are rows in journal order."""
    import sqlite3
    a = env(MC, "open", PLAN)["action"]
    env(MC, "comment", {"id": a["id"], "revision": 1, "text": "More."})
    env(OWNER, "update", {"id": a["id"], "revision": 2, "due": "2026-12-30"})            # the reminder is moved
    env(OWNER, "share", {"id": a["id"], "revision": 3, "visible_to": ["owner", "mc", "cos"]})
    env(OWNER, "close", {"id": a["id"], "revision": 4, "note": "Done."})                 # the reminder is cancelled
    env(OWNER, "open", {"type": "note", "title": "A note", "party": "codex", "about_id": a["id"]})
    entries = [e for l in (env.root / "journal.jsonl").read_text().splitlines() for e in json.loads(l)["entries"]]
    kinds = sorted({e["record"] for e in entries})
    assert kinds == ["comment", "history", "receipt", "reminder"]
    columns = {}
    for kind in kinds:
        shapes = {tuple(sorted(k for k in e if k != "changes")) for e in entries if e["record"] == kind}
        assert len(shapes) == 1, kind                                        # one set of fields per kind, nothing optional
        columns[kind] = list(shapes.pop())
    db = sqlite3.connect(":memory:")
    for kind, cols in columns.items():
        db.execute(f"create table {kind} (entry_no primary key, {', '.join(cols)})")
    db.execute("create table history_changes (history_id, field, value_from, value_to, primary key (history_id, field))")
    for n, e in enumerate(entries):
        cols = columns[e["record"]]
        assert all(e[c] is None or isinstance(e[c], (str, int)) for c in cols)           # flat: no list or object in a column
        db.execute(f"insert into {e['record']} values (?, {', '.join('?' * len(cols))})", [n, *(e[c] for c in cols)])
        if e["record"] == "history":
            db.executemany("insert into history_changes values (?, ?, ?, ?)", [
                (e["id"], f, json.dumps(c["from"]), json.dumps(c["to"])) for f, c in e["changes"].items()])
    rebuilt = {}
    for kind, cols in columns.items():
        for row in db.execute(f"select entry_no, {', '.join(cols)} from {kind}"):
            entry = dict(zip(cols, row[1:]))
            if kind == "history":
                entry["changes"] = {f: {"from": json.loads(x), "to": json.loads(y)} for f, x, y in db.execute(
                    "select field, value_from, value_to from history_changes where history_id = ?", (entry["id"],))}
            rebuilt[row[0]] = entry
    assert [rebuilt[n] for n in range(len(entries))] == entries
    for kind in ("comment", "history", "receipt"):                                       # written once, never again
        assert db.execute(f"select count(*), count(distinct id) from {kind}").fetchone() in ((3, 3), (6, 6))
    assert db.execute("select count(distinct id) from reminder").fetchone()[0] == 1
    assert [r[0] for r in db.execute("select state from reminder order by entry_no")] == ["pending", "pending", "cancelled"]
    assert db.execute("select count(*) from history h join receipt r on r.id = h.receipt_id "
                      "where r.action_id = h.action_id and r.revision = h.revision").fetchone()[0] == 6

