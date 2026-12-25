"""Slice 12 (replay on staging, 8 December): every posted reply of a meeting reaches the owner's chats, the short ones too.

MC's last reply in the meeting came from the tool-free discussion path, which passes no host, so his next chat did not know it.
The real worker, the real Records and both real host endpoints; only the models are stand-ins."""
import hashlib
import json
from types import SimpleNamespace as NS

import pytest
import requests
from flask import Flask

from test_rooms_worker import env  # noqa: F401
from test_cos_meeting_verifier import rig  # noqa: F401
from worker_helpers import FakeRelay, Session
from core.recent_talk import MeetingTalk
from services.rooms_worker.clients import Records, Unavailable
from services.rooms_worker.cos import CoS
from services.rooms_worker.journal import TurnJournal
from services.rooms_worker.portal_mc import PortalMC
from services.rooms_worker.worker import TELL_LOOK_FOR_S, TELL_TRIES, Worker

SECRET = "x" * 48


class Host(FakeRelay):
    """The partner's full answers are a stand-in; ``said`` goes through the real client to the real endpoint."""

    def __init__(self, client, app):
        super().__init__()
        self.client, self.down, self.told = client, 0, []

        def post(url, headers=None, json=None, **_):
            if self.down:
                self.down -= 1
                raise requests.ConnectionError("busy")
            self.told.append(json)
            r = app.test_client().post("/" + url.split("/", 3)[3], headers=headers, json=json)
            return NS(status_code=r.status_code)
        client.session = NS(post=post)

    def said(self, body):
        return self.client.said(body)


@pytest.fixture(params=["mc", "cos"])
def met(request, rig, tmp_path, monkeypatch):  # noqa: F811
    e, who, token, app = rig, request.param, tmp_path / "service-token", Flask("host")
    token.write_text(SECRET)
    if who == "mc":
        from minimoi_portal.guild_ui.mc_rooms_bridge import Bridge, install
        bridge = Bridge(services=NS(mc=NS()), environ={}, principal="robert", records=e.worker.work, state_dir=tmp_path / "host", craft_prefix="/g")
        install(app, bridge, hashlib.sha256(SECRET.encode()).hexdigest())
        client, work, member = PortalMC(token), e.worker.work, e.worker.mc
    else:
        from domains.cos.guildhall import install
        install(app, token_file=token, data_dir=tmp_path / "host", verifier=e.verifier, run_turn=None)
        base = "http://minimoi-records:18880"
        client, work = CoS(token), e.work
        member = Records(base, (tmp_path / "cos-secrets" / "cos.token").read_text().strip(), session=Session(e.app))
    host, short = Host(client, app), FakeRelay([{"outcome": "done", "text": "A short reply."}] * 9)
    w = Worker(work, member, host, TurnJournal(tmp_path / "said-journal"), teammate=who, clock=e.clock, discussion=short,
               agent_id="cos-agent-a" if who == "cos" else "mc-agent")
    w._last_hosted = e.clock.time() + 10_000                 # no housekeeping in these tests

    def rows():
        return [(r[1], r[2], r[3]) for r in MeetingTalk(tmp_path / "host").rows()]
    return NS(e=e, who=who, name={"mc": "MC", "cos": "CoS"}[who], w=w, host=host, short=short, rows=rows, app=app)


def idle(m):
    while m.w.run_once():
        pass


def test_a_short_reply_is_known_in_his_chats(met):
    m = met
    m.e.say("Everyone, good morning. We call the weathervane case Juniper.")             # no task for one of them: no tools
    assert m.w.run_once() is True and m.short.calls and not m.host.calls
    assert m.host.told == []                                              # first the reply, and whoever waits for one
    idle(m)
    assert m.rows() == [("Worker test", "Robert", "Everyone, good morning. We call the weathervane case Juniper."), ("Worker test", m.name, "A short reply.")]
    m.e.say(f"{m.name}, please look into it.")                                 # a full answer goes the same way
    idle(m)
    assert len(m.host.calls) == 1 and [r[2] for r in m.rows()][-2:] == [f"{m.name}, please look into it.", "A short useful point."]
    told = len(m.host.told)
    idle(m)
    assert len(m.host.told) == told == 2                                      # told once for each reply


def test_who_answers_first_learns_what_was_said_after_it_until_the_meeting_is_quiet(met):
    """Staging, 8 December: CoS answered first in the round and did not know MC's answer, posted one second later."""
    m, other = met, {"mc": "cos", "cos": "mc"}[met.who]
    reads, real = [], m.w.mc.call
    m.w.mc.call = lambda method, path, *a, **k: (reads.append((method, path)), real(method, path, *a, **k))[1]

    def post(text):
        with m.e.store.connect() as db:
            m.e.store._event(db, m.e.room, other, "message", text)
    m.e.say("Everyone, good morning")
    idle(m)
    reads.clear()                                                            # the reply itself was a write
    post("The other's answer.")
    idle(m)
    assert len(m.host.told) == 1                                             # not asked every second
    m.e.clock.now += 5
    idle(m)
    assert [r[1:] for r in m.rows()][-2:] == [(m.name, "A short reply."), ({"mc": "MC", "cos": "CoS"}[other], "The other's answer.")]
    for n in range(12):                                                      # a long talk between him and the other one
        post(f"More {n}")
        m.e.clock.now += TELL_LOOK_FOR_S - 10
        idle(m)
    assert [r[2] for r in m.rows()] == [f"More {n}" for n in range(2, 12)] and len(m.host.told) == 14
    m.e.clock.now += 5
    idle(m)
    assert len(m.host.told) == 14 and not reads[-1][1].endswith("after=0")     # nothing new: the host is left in peace
    m.e.clock.now += TELL_LOOK_FOR_S
    idle(m)
    assert not m.w._untold and {method for method, _ in reads} == {"GET"}       # quiet for an hour: no more reads, and never a write


def test_a_slow_read_does_not_use_up_the_wait_before_the_next_try(met):
    m, real, slow = met, met.w.mc.call, []

    def call(method, path, *a, **k):
        if method == "GET":
            slow.append(1)
            m.e.clock.now += 15
            raise Unavailable("timed out")
        return real(method, path, *a, **k)
    m.w.mc.call = call
    m.e.say("Everyone, good morning")
    assert m.w.run_once()
    for _ in range(5):
        m.w.run_once()
    assert len(slow) == 1 and m.w._untold


def test_only_the_newest_ten_and_only_from_a_room_still_his_own(met):
    m = met
    for n in range(8):
        m.e.say(f"Everyone, point {n}")
        idle(m)
    assert len(m.rows()) == 10 and [r[2] for r in m.rows()][-2:] == ["Everyone, point 7", "A short reply."]
    m.e.say("Everyone, one more")
    assert m.w.run_once()
    with m.e.store.connect() as db:
        db.execute("INSERT INTO members(room,actor,role) VALUES(?,?,?)", (m.e.room, "rooms-worker-cos", "observer"))
    idle(m)
    assert len(m.host.told) == 9 and "one more" not in str(m.rows())


def test_what_was_said_while_a_guest_was_there_never_reaches_his_chats(met):
    """Review before the 10 December release: the guest had left by the next telling, and the earlier lines went with it."""
    m, guest = met, "rooms-worker-cos"

    def membership(change):
        with m.e.store.connect() as db:
            if change == "joins":
                db.execute("INSERT INTO members(room,actor,role) VALUES(?,?,?)", (m.e.room, guest, "observer"))
            else:
                db.execute("DELETE FROM members WHERE room=? AND actor=?", (m.e.room, guest))
            m.e.store._event(db, m.e.room, "robert", "membership", f"{guest}: {change}", guest)
    membership("joins")
    m.e.say("Everyone, this is said with a guest here")
    idle(m)
    assert m.rows() == []
    membership("leaves")
    m.e.say("Everyone, this is said after the guest left")
    idle(m)
    assert "after the guest left" in str(m.rows()) and "with a guest here" not in str(m.rows())


def test_a_pending_invitation_does_not_keep_the_meeting_from_his_chats_and_joining_does(met):
    """Only a member who has joined counts (specs/mm13-path2.md section 3)."""
    m, guest = met, "rooms-worker-cos"
    m.e.say("Everyone, this was said before the invitation")
    idle(m)
    with m.e.store.connect() as db:
        db.execute("INSERT INTO members(room,actor,role) VALUES(?,?,'contributor')", (m.e.room, guest))
        db.execute("INSERT INTO member_rsvp VALUES(?,?,'invited',NULL,NULL)", (m.e.room, guest))
        m.e.store._event(db, m.e.room, "robert", "membership", f"{guest}: invited", guest)
    m.e.say("Everyone, this is said while it waits")
    idle(m)
    assert "while it waits" in str(m.rows())
    with m.e.store.connect() as db:
        db.execute("UPDATE member_rsvp SET rsvp='accepted' WHERE actor=?", (guest,))
    m.e.say("Everyone, this is said with the guest here")
    idle(m)
    assert "with the guest here" not in str(m.rows())


@pytest.mark.parametrize("mode,speaker,text", [
    ("platform_acknowledgement", "Platform", "Everyone, good morning"),
    ("relay", "Robert", "(shared from elsewhere, not necessarily the speaker's own words) Everyone, good morning")])
def test_a_post_in_his_name_that_is_not_his_words_says_so(met, mode, speaker, text):
    m = met
    m.e.say("Everyone, good morning")
    assert m.w.run_once()
    with m.e.store.connect() as db:
        db.execute("UPDATE events SET origin=? WHERE body='Everyone, good morning'", (json.dumps({"mode": mode}),))
    idle(m)
    assert m.rows()[0] == ("Worker test", speaker, text)


def test_a_busy_host_is_told_later_and_never_holds_up_a_reply(met):
    m = met
    m.host.down = 2
    m.e.say("Everyone, first")
    assert m.w.run_once() and not m.w.run_once() and m.host.told == []            # not reached
    assert not m.w.run_once() and m.host.down == 1                               # and not asked again at once
    m.e.say("Everyone, second")
    assert m.w.run_once() and [e["body"] for e in m.e.events()][-1] == "A short reply."
    for _ in range(3):
        m.e.clock.now += 30
        m.w.run_once()
    assert [r[2] for r in m.rows()] == ["Everyone, first", "A short reply.", "Everyone, second", "A short reply."] and len(m.host.told) == 1
    m.host.down = 99
    m.e.say("Everyone, third")
    for _ in range(TELL_TRIES + 5):
        m.e.clock.now += 60
        m.w.run_once()
    assert m.host.down == 99 - TELL_TRIES and not m.w._untold                      # let go; the next reply brings it


@pytest.mark.parametrize("fault", [400, 404, 409, 503, "raises"])
def test_whatever_went_wrong_is_tried_again(met, fault):
    m, real = met, met.host.said

    def once(body):
        m.host.said = real
        if fault == "raises":
            raise KeyError("x")
        return fault
    m.host.said = once
    m.e.say("Everyone, good morning")
    idle(m)
    assert m.rows() == [] and m.w._untold
    m.e.clock.now += 10
    idle(m)
    assert [r[2] for r in m.rows()] == ["Everyone, good morning", "A short reply."] and len(m.host.told) == 1


def test_the_host_keeps_nothing_without_a_posted_reply(met):
    """The turn and the claim are checked with Records. The messages themselves are the worker's word: it read them there."""
    m, h = met, {"Authorization": "Bearer " + SECRET}
    m.e.say("Everyone, good morning")
    assert m.w.run_once()
    idle(m)
    good = m.host.told[0]
    path = "/internal/mc/v1/rooms/said" if m.who == "mc" else "/internal/guildhall/said"
    post = lambda body, headers=h: m.app.test_client().post(path, json=body, headers=headers).status_code      # noqa: E731
    lie = {**good, "rows": [{**good["rows"][0], "text": "invented", "created": "2099-01-01T00:00:00+00:00"}]}
    assert post(lie, {"Authorization": "Bearer wrong"}) == 401
    assert post({**lie, "claim_id": "other"}) == 409 and post({**lie, "turn_id": "other"}) == 409
    assert post({**lie, "more": 1}) == 400 and post([]) == 400
    m.e.say("Everyone, not answered yet")
    with m.e.store.connect() as db:
        t = db.execute("SELECT id FROM turns WHERE addressee=? AND state='queued'", (m.who,)).fetchone()
    assert post({**lie, "turn_id": t["id"]}) == 409
    with m.e.store.connect() as db:
        assert db.execute("SELECT state FROM turns WHERE id=?", (t["id"],)).fetchone()["state"] == "queued"
    assert "invented" not in str(m.rows())


def test_a_reply_posted_while_he_writes_again_still_stands(met):
    """Grok's design review: asking Records for an admission here would have cancelled it."""
    m = met
    m.e.say("Everyone, first")
    m.short.during = lambda relay: (setattr(relay, "during", None), m.e.say("Everyone, and another thing"))
    assert m.w.run_once()
    assert [e["body"] for e in m.e.events()][-2:] == ["Everyone, and another thing", "A short reply."]
    idle(m)
    assert [r[2] for r in m.rows()] == ["Everyone, first", "Everyone, and another thing", "A short reply.", "A short reply."]


def test_a_full_disk_at_the_host_never_touches_the_meeting(met, tmp_path):
    m = met
    (tmp_path / "host" / "recent_meetings.json").mkdir()
    m.e.say("Everyone, good morning")
    idle(m)
    assert [e["body"] for e in m.e.events()][-1] == "A short reply." and m.w._untold


def test_a_transport_without_a_host_is_left_alone(env):  # noqa: F811
    env.prove(); env.join(); env.say("MC, hello")
    assert env.worker.run_once() and not env.worker.run_once() and env.worker._untold == {}
