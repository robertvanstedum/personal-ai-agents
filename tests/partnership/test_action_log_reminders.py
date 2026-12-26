"""Delivering the Action Log's reminders (specs/action-log.md): the worker's seat learns ids and dates only, the
owner gets one notice without a title, and a closed or moved action takes its notice back. No partner takes part."""
from __future__ import annotations

from dataclasses import replace

import pytest

from services.partnership_tasks import action_log as AL
from services.partnership_tasks import action_log_reminders as DELIVER
from services.partnership_tasks.auth import Bindings
from services.partnership_tasks.client import TaskServiceRefused, TaskServiceUnavailable
from tests.partnership.synth import bindings, service

OWNER, MC, COS, WORKER, OTHER_PLATFORM = "tok-principal", "tok-mc", "tok-cos", "tok-drainer", "tok-platform"
PLAN = {"title": "Renew the licence", "kind": "follow-up", "due": "2026-12-30", "next_move": "owner"}
BEFORE, HOUR, LATER = "2026-12-30T14:59:00+00:00", "2026-12-30T15:00:00+00:00", "2026-12-31T18:00:00+00:00"   # 09:00 in Chicago


class Door:
    """The portal's notice door as delivery sees it: the same key and words answer the notice already open."""

    def __init__(self):
        self.open, self.raised, self.down = {}, [], False

    def raise_notice(self, key, text):
        if self.down:
            return False
        if key not in self.open:
            self.raised.append((key, text))
        assert self.open.setdefault(key, text) == text
        return True

    def resolve(self, key):
        return not self.down and (self.open.pop(key, None) or True) is not None


class Seat:
    """A caller of the service, as TaskClient presents it."""

    def __init__(self, env, token):
        self.env, self.token, self.fail_on = env, token, None

    def action_log(self, operation, arguments, *, operation_id=None):
        if operation == self.fail_on:                # one call gets no answer
            self.fail_on = None
            raise TaskServiceUnavailable("no answer")
        payload = {"operation": operation, "arguments": arguments}
        if operation_id is not None:
            payload["operation_id"] = operation_id
        try:
            return AL.execute(self.env.svc, self.token, self.env.log, payload)
        except PermissionError:
            raise TaskServiceRefused("action_log_unavailable") from None
        except AL.Refused as refused:
            raise TaskServiceRefused(refused.code) from None


@pytest.fixture
def env(tmp_path):
    class Env:
        now = BEFORE
    e = Env()
    e.svc = service(tmp_path / "tasks", clock=lambda: e.now)
    grant = {"mc": frozenset({"read", "write"}), "cos": frozenset({"read", "write"}), "outbox-drainer": frozenset({"deliver"})}
    e.svc.bindings._by_hash = {k: replace(b, action_log=grant[b.seat]) if b.seat in grant and b.origin in ("agent", "platform")
                               else b for k, b in e.svc.bindings._by_hash.items()}
    (tmp_path / "action-log").mkdir()
    e.log = AL.ActionLog(tmp_path / "action-log", environment="synthetic", installation="home", clock=lambda: e.now,
                         due_timezone="America/Chicago")
    e.n = iter(range(1, 10_000))
    e.call = lambda token, op, args=None: AL.execute(e.svc, token, e.log, dict(
        {"operation": op, "arguments": args or {}}, **({"operation_id": f"op-{next(e.n):06d}"} if op in AL.WRITES else {})))
    e.worker, e.door = Seat(e, WORKER), Door()
    return e


def test_a_due_action_comes_back_once_at_its_hour_with_no_title_and_no_partner(env):
    a = env.call(MC, "open", PLAN)["action"]
    assert DELIVER.one_pass(env.worker, env.door) == {"sent": 0, "cleared": 0, "waiting": 0, "off": False}
    env.now = HOUR
    assert DELIVER.one_pass(env.worker, env.door)["sent"] == 1
    (key, text), reminder = env.door.raised[0], env.call(OWNER, "get", {"id": a["id"]})["reminder"]
    assert key == f"action-due:{reminder['id']}:2026-12-30" and "Renew" not in text and "licence" not in text and "2026-12-30" in text
    assert (reminder["state"], reminder["notice"]) == ("sent", "2026-12-30")
    assert env.call(OWNER, "get", {"id": a["id"]})["action"]["revision"] == 1          # delivery is not an edit
    env.now = LATER
    assert DELIVER.one_pass(env.worker, env.door) == {"sent": 0, "cleared": 0, "waiting": 0, "off": False}
    assert len(env.door.raised) == 1
    assert [h["actor"] for h in env.call(OWNER, "get", {"id": a["id"]})["history"]] == ["mc", "platform", "platform"]


def test_a_pass_that_stops_between_the_notice_and_the_mark_sends_nothing_twice(env):
    a = env.call(MC, "open", PLAN)["action"]
    env.now, env.worker.fail_on = HOUR, "reminder_sent"
    assert DELIVER.one_pass(env.worker, env.door)["waiting"] == 1
    assert env.call(OWNER, "get", {"id": a["id"]})["reminder"]["state"] == "pending" and len(env.door.raised) == 1
    assert DELIVER.one_pass(env.worker, env.door)["sent"] == 1
    assert len(env.door.raised) == 1 and len(env.door.open) == 1
    env.door.down = True                                                              # the door is away: it waits
    b = env.call(MC, "open", dict(PLAN, title="Second"))["action"]
    assert DELIVER.one_pass(env.worker, env.door)["waiting"] == 1
    assert env.call(OWNER, "get", {"id": b["id"]})["reminder"]["state"] == "pending"


def test_closing_or_moving_the_action_takes_its_notice_back(env):
    a = env.call(MC, "open", PLAN)["action"]
    b = env.call(COS, "open", dict(PLAN, title="Call the bank"))["action"]
    env.now = HOUR
    assert DELIVER.one_pass(env.worker, env.door)["sent"] == 2 and len(env.door.open) == 2
    env.call(MC, "close", {"id": a["id"], "revision": 1})
    env.call(COS, "update", {"id": b["id"], "revision": 1, "due": "2027-01-04"})
    assert DELIVER.one_pass(env.worker, env.door) == {"sent": 0, "cleared": 2, "waiting": 0, "off": False}
    assert env.door.open == {} and DELIVER.one_pass(env.worker, env.door)["cleared"] == 0
    moved = env.call(OWNER, "get", {"id": b["id"]})["reminder"]
    assert (moved["state"], moved["due"], moved["notice"]) == ("pending", "2027-01-04", None)
    env.now = "2027-01-04T15:00:00+00:00"
    assert DELIVER.one_pass(env.worker, env.door)["sent"] == 1 and len(env.door.raised) == 3


def test_an_action_closed_while_its_notice_goes_out_gets_no_notice(env):
    a = env.call(MC, "open", PLAN)["action"]
    env.now = HOUR
    real = env.door.raise_notice

    def closes_meanwhile(key, text):
        env.call(MC, "close", {"id": a["id"], "revision": 1})                        # between the question and the mark
        return real(key, text)
    env.door.raise_notice = closes_meanwhile
    assert DELIVER.one_pass(env.worker, env.door) == {"sent": 0, "cleared": 0, "waiting": 0, "off": False}
    assert env.log._reminder_by_action[a["id"]]["state"] == "cancelled"               # never marked sent
    assert DELIVER.one_pass(env.worker, env.door)["cleared"] == 1 and env.door.open == {}   # and the notice is taken back


def test_the_deliverer_learns_ids_and_dates_and_nothing_else(env):
    a = env.call(MC, "open", PLAN)["action"]
    env.now = HOUR
    waiting = env.call(WORKER, "reminders_waiting")
    assert waiting == {"send": [{"id": waiting["send"][0]["id"], "due": "2026-12-30", "updated_at": BEFORE}], "clear": []}
    for operation, args in (("list", {}), ("get", {"id": a["id"]}), ("reminders_due", {"on": "2026-12-31"}),
                            ("open", {"title": "x"}), ("close", {"id": a["id"], "revision": 1}),
                            ("comment", {"id": a["id"], "revision": 1, "text": "x"})):
        with pytest.raises(PermissionError):
            env.call(WORKER, operation, args)
    mine = {"reminder_id": waiting["send"][0]["id"], "due": "2026-12-30"}
    for agent in (MC, COS, OWNER):                                                    # only the deliverer marks
        for operation in ("reminder_sending", "reminder_sent"):
            with pytest.raises(AL.Refused) as no:
                env.call(agent, operation, mine)
            assert no.value.code == "not_found"
    with pytest.raises(AL.Refused) as early:
        env.call(WORKER, "reminder_sent", mine)                                       # no notice was recorded first
    assert early.value.code == "reminder_changed"
    env.call(WORKER, "reminder_sending", mine)
    marked = env.call(WORKER, "reminder_sent", mine)
    assert set(marked) == {"receipt_id", "replayed"}                                  # no action, no title
    with pytest.raises(PermissionError):
        env.call(OTHER_PLATFORM, "reminders_waiting")                                 # a platform seat without the permission
    for agent in (MC, COS):
        with pytest.raises(AL.Refused) as hidden:
            env.call(agent, "reminders_waiting")
        assert hidden.value.status == 404
        with pytest.raises(AL.Refused):
            env.call(agent, "reminder_cleared", {"reminder_id": waiting["send"][0]["id"], "notice": "2026-12-30"})
    assert DELIVER.one_pass(Seat(env, OTHER_PLATFORM), env.door)["off"] is True and env.door.raised == []


def test_which_seats_may_hold_which_action_log_permission():
    records = {r["seat"] + ":" + r["origin"]: r for r in map(dict, _records())}
    ok = lambda seat, perms: Bindings([dict(records[seat], action_log=perms)])
    ok("mc:agent", ["read", "write"])
    ok("outbox-drainer:platform", ["deliver"])
    for seat, perms in (("mc:agent", ["deliver"]), ("mc:agent", ["read", "deliver"]), ("outbox-drainer:platform", ["read"]),
                        ("outbox-drainer:platform", ["deliver", "write"]), ("principal:owner_session", ["read"])):
        with pytest.raises(ValueError):
            ok(seat, perms)


def _records():
    from services.partnership_tasks.auth import token_sha256
    from tests.partnership.synth import SEATS
    for token, (seat, origin, ops, scopes, read) in SEATS.items():
        yield {"binding_id": f"bind-{token[4:]}", "token_sha256": token_sha256(token), "seat": seat,
               "principal": "principal", "environment": "synthetic", "origin": origin, "scopes": scopes,
               "read_scopes": read, "operations": sorted(set(ops))}


def test_a_date_moved_while_the_notice_goes_out_is_not_marked_sent_and_comes_back_on_its_new_day(env):
    """Codex's review of dc87796f1: the mark named the reminder alone, so the new date was recorded as sent."""
    a = env.call(MC, "open", PLAN)["action"]
    env.now = HOUR
    real = env.door.raise_notice

    def moves_meanwhile(key, text):
        answer = real(key, text)
        env.call(MC, "update", {"id": a["id"], "revision": 1, "due": "2027-01-04"})
        return answer
    env.door.raise_notice = moves_meanwhile
    assert DELIVER.one_pass(env.worker, env.door)["sent"] == 0
    env.door.raise_notice = real
    moved = env.call(OWNER, "get", {"id": a["id"]})["reminder"]
    assert (moved["state"], moved["due"], moved["notice"]) == ("pending", "2027-01-04", "2026-12-30")
    assert DELIVER.one_pass(env.worker, env.door) == {"sent": 0, "cleared": 1, "waiting": 0, "off": False}
    assert env.door.open == {}                                                        # the 30 December notice is gone
    env.now = "2027-01-04T15:00:00+00:00"
    assert DELIVER.one_pass(env.worker, env.door)["sent"] == 1
    assert list(env.door.open) == [f"action-due:{moved['id']}:2027-01-04"]


def test_a_notice_out_when_the_worker_stopped_is_withdrawn_if_the_action_closes(env):
    """Codex's review: the mark never arrived, the action closed, and one notice stayed open with nothing to clear it."""
    a = env.call(MC, "open", PLAN)["action"]
    env.now = HOUR

    env.worker.fail_on = "reminder_sent"
    assert DELIVER.one_pass(env.worker, env.door)["waiting"] == 1 and len(env.door.open) == 1
    env.call(MC, "close", {"id": a["id"], "revision": 1})
    assert DELIVER.one_pass(env.worker, env.door) == {"sent": 0, "cleared": 1, "waiting": 0, "off": False}
    assert env.door.open == {} and DELIVER.one_pass(env.worker, env.door)["cleared"] == 0


def test_a_mark_for_another_day_or_before_the_hour_is_refused(env):
    a = env.call(MC, "open", PLAN)["action"]
    rid = env.call(OWNER, "get", {"id": a["id"]})["reminder"]["id"]
    for now, due in ((BEFORE, "2026-12-30"), (HOUR, "2026-12-29"), (HOUR, "2027-01-04")):
        env.now = now
        with pytest.raises(AL.Refused) as no:
            env.call(WORKER, "reminder_sending", {"reminder_id": rid, "due": due})
        assert no.value.code == "reminder_changed"
    assert env.call(OWNER, "get", {"id": a["id"]})["reminder"]["notice"] is None
