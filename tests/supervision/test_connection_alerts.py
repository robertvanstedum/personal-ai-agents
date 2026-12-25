"""#778, no database: Master Craftsman is the first line for agent connection failures. The Mac sync's connection leg
(up: alerts and health; down: acknowledgements into alerts-ack.jsonl, mirrored from the manager's own function), the
store's strict cleaners, Master Craftsman's Telegram wording and its delivery on every supervisor tick, the note in its
"Agent connections" chat (kept once, read back, retried) and the context section it answers agent status from.
The database half, end to end with a real connection manager, is test_connection_alerts_postgres.py."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core import agent_requests as ar  # noqa: E402
from core.agent_requests import connection as C  # noqa: E402
from core.supervision import store as S, watch  # noqa: E402
from core.supervision.store import Refused, Store  # noqa: E402
from minimoi_portal.guild_ui import connection_alerts as CA  # noqa: E402
from scripts.mc_host import supervision_sync as sync  # noqa: E402
from services.supervisor import main as M  # noqa: E402
from tests.agent_requests.test_connection_health import Alerts, Clock, Fake, SID  # noqa: E402
from tests.supervision.test_supervision import OWNER  # noqa: E402
from tests.supervision.test_supervision_runtime import TickBot, TickStore  # noqa: E402

AT = 1_765_000_000.0


def alert(**kw):
    return {"agent": "claude-code", "alert_id": "a1b2c3d4e5f6", "status": "failing", "reason": "signed_out:sign_in_expired",
            "text": "MC: Claude Code connection is failing", "at": AT, "since": "2025-12-06T05:46:40Z", "sent": "awaiting_mc", **kw}


def health(**kw):
    return {"state": "failing", "probe_state": "idle", "updated_at": "2025-12-06T05:46:40Z", "restart_attempts": 0,
            "last_restart_error": "", "waiting": 2,
            "health": {"status": "failing", "reason": "signed_out:sign_in_expired", "since": "2025-12-06T05:46:40Z",
                       "failed_turns": 1, "sign_in": {"ok": False, "reason": "sign_in_expired", "at": "2025-12-06T05:46:40Z"}},
            **kw}


def no_db():
    def connect():
        raise AssertionError("a refused body never reaches the database")
    return Store(connect)


# ── the store refuses anything malformed or oversized, before the database ──
@pytest.mark.parametrize("bad", [{"alert_id": "A1B2C3D4E5F6"}, {"alert_id": "a" * 13}, {"agent": "grok"}, {"status": "telegram"},
                                 {"reason": "x" * 601}, {"text": "x" * 601}, {"text": "bell\x07"}, {"reason": "nul\x00"},
                                 {"at": 1_000_000.0}, {"at": "now"}, {"since": "yesterday"}, {"sent": "Sent!"}, {"extra": 1}])
def test_a_malformed_or_oversized_alert_is_refused(bad):
    with pytest.raises(Refused):
        no_db().worker({"phase": "report", "connection_alerts": [alert(**bad)]})


@pytest.mark.parametrize("bad", [{"grok": health()}, {"codex": health(state="fine")}, {"codex": health(extra=1)},
                                 {"codex": health(waiting=-1)}, {"codex": health(restart_attempts=10 ** 7)},
                                 {"codex": health(last_restart_error="x" * 161)},
                                 {"codex": health(health={"status": "failing", "reason": "x" * 601})},
                                 {"codex": health(health={"status": "fine"})},
                                 {"codex": health(health={"status": "ok", "sign_in": {"ok": "yes"}})},
                                 {"codex": health(health={"status": "ok", "since": "a while"})},
                                 {"codex": health(updated_at="12:00")}, {"codex": "ok"}, ["codex"]])
def test_a_malformed_status_is_refused(bad):
    with pytest.raises(Refused):
        no_db().worker({"phase": "report", "connection_status": bad})


def test_the_lists_are_bounded_and_an_ack_names_only_an_alert():
    with pytest.raises(Refused):
        no_db().worker({"phase": "report", "connection_alerts": [alert(alert_id=f"{i:012x}") for i in range(21)]})
    for bad in ([{"agent": "codex", "alert_id": "x"}], [{"agent": "codex"}], [{"agent": "grok", "alert_id": "a" * 12}],
                [{"agent": "codex", "alert_id": "a" * 12, "by": "owner"}], [{"agent": "codex", "alert_id": f"{i:012x}"} for i in range(51)],
                {"codex": "a" * 12}):
        with pytest.raises(Refused):
            no_db().worker({"phase": "ack", "connection_acks": bad})
    clean = S.clean_connection_alert(alert())
    assert clean["at"] == datetime.fromtimestamp(AT, timezone.utc) and clean["reason"] == "signed_out:sign_in_expired"
    assert S.clean_connection_status({"codex": health()})["codex"]["health"]["sign_in"]["ok"] is False


def test_what_a_real_manager_writes_passes_the_store_s_cleaners(tmp_path, monkeypatch):
    """The Mac reads a real ConnectionManager's status.json and alerts.jsonl; both pass production's strict checks."""
    root = tmp_path / "ledger"
    p, clock = Fake(), Clock(AT)
    p.signin = (False, "not_signed_in")
    m = C.ConnectionManager(str(root), "claude-code", p, session_id=SID, clock=clock, alert=Alerts())
    ar.create_request(str(root), request_id=ar.request_id_for("w"), frm="mc", to="claude-code", action="Wait for me.")
    m.step()
    monkeypatch.setattr(sync, "LEDGER", root)
    doc = sync.connection_status("claude-code", AT)
    assert doc["state"] == "failing" and doc["health"]["reason"] == "signed_out:not_signed_in" and doc["waiting"] == 1
    assert S.clean_connection_status({"claude-code": doc})
    (a,) = sync.connection_alerts("claude-code", set(), AT + 1)
    assert a["status"] == "failing" and a["sent"] == "awaiting_mc"
    assert S.clean_connection_alert(a)["alert_id"] == a["alert_id"]
    assert sync.connection_alerts("claude-code", set(), AT + sync.CONNECTION_WINDOW_S + 1) == []   # an old one stays with the Mac
    assert sync.connection_alerts("claude-code", {f"claude-code:{a['alert_id']}:failing"}, AT) == []  # a sent one is not sent again
    m.close()


# ── the Mac sync's leg ──
@pytest.fixture
def mac(tmp_path, monkeypatch):
    ledger, state = tmp_path / "ledger", tmp_path / "state"
    for agent in sync.CONNECTED:
        (ledger / "connection" / agent).mkdir(parents=True)
    monkeypatch.setattr(sync, "LEDGER", ledger)
    monkeypatch.setattr(sync, "ROOT", state)
    monkeypatch.setattr(sync, "WORKER_LEDGER", tmp_path / "no-worker")
    monkeypatch.setattr(sync, "RELAY_ONLY", False)
    return ledger


def write_alerts(ledger, agent, *recs):
    with open(ledger / "connection" / agent / "alerts.jsonl", "a") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")


def test_only_the_alerts_production_took_are_marked_sent(mac, monkeypatch):
    write_alerts(mac, "codex", dict(alert(agent="codex", alert_id="aaaaaaaaaaa1")), dict(alert(agent="codex", alert_id="aaaaaaaaaaa2", at=AT + 1)),
                 {"alert_id": "aaaaaaaaaaa1", "status": "telegram", "at": AT + 2}, "not a record")
    (mac / "connection" / "codex" / "alerts.jsonl").open("a").write("{damaged\n")
    calls = []

    def call(body, secret):
        calls.append(body)
        return {"connection_alerts": ["codex:aaaaaaaaaaa1:failing", "codex:ffffffffffff:failing"]}   # one taken, and one never offered
    monkeypatch.setattr(sync, "call", call)
    assert sync.connection_up("t", AT + 5) == {"connection_alerts": ["codex:aaaaaaaaaaa1:failing"]}
    assert [a["alert_id"] for a in calls[0]["connection_alerts"]] == ["aaaaaaaaaaa1", "aaaaaaaaaaa2"]
    assert calls[0]["connection_status"] == {}                                           # no status.json yet: none sent
    sync.connection_up("t", AT + 5)
    assert [a["alert_id"] for a in calls[1]["connection_alerts"]] == ["aaaaaaaaaaa2"]   # the other is offered again
    assert sync._keys("connection-sent.json") == {"codex:aaaaaaaaaaa1:failing"}


def test_nothing_to_say_makes_no_call_and_a_failing_leg_never_stops_the_others(mac, monkeypatch):
    monkeypatch.setattr(sync, "call", lambda body, secret: pytest.fail("no call"))
    assert sync.connection_up("t", AT) == {}
    (mac / "connection" / "codex" / "status.json").write_text(json.dumps(health()))
    order = []

    def call(body, secret):
        order.append(sorted(body))
        if "connection_status" in body:
            raise OSError("http 400")                        # e.g. a production without #778
        return {}
    monkeypatch.setattr(sync, "call", call)
    monkeypatch.setattr(sync, "relay_up", lambda secret, now: order.append("relay") or {})
    assert sync.up("t", AT) == {}                                                          # no exception
    assert order == ["relay", ["connection_alerts", "connection_status", "phase"]]


def test_relay_only_sends_no_alerts_and_applies_no_acks(mac, monkeypatch):
    monkeypatch.setattr(sync, "RELAY_ONLY", True)
    monkeypatch.setattr(sync, "CONNECTIONS", False)
    write_alerts(mac, "claude-code", alert())
    (mac / "connection" / "claude-code" / "status.json").write_text(json.dumps(health()))
    calls = []
    monkeypatch.setattr(sync, "call", lambda body, secret: calls.append(body) or (
        {"decisions": [], "nudges": [], "connection_acks": [{"agent": "claude-code", "alert_id": "a1b2c3d4e5f6"}]}
        if body["phase"] == "pull" else {}))
    monkeypatch.setattr(sync, "relay_up", lambda secret, now: {})
    assert sync.connection_up("t", AT) == {} and calls == []
    sync.up("t", AT)
    sync.down("t")
    assert [c["phase"] for c in calls] == ["pull"]                                         # nothing up, nothing acked
    assert not (mac / "connection" / "claude-code" / "alerts-ack.jsonl").exists()


def test_the_mirrored_acknowledgement_is_the_manager_s_own(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for r in (a, b):
        (r / "connection" / "codex").mkdir(parents=True)
    C.acknowledge_alert(str(a), "codex", "0123456789ab", by="mc")
    sync.acknowledge_alert(b, "codex", "0123456789ab", by="mc")
    la, lb = ((r / "connection" / "codex" / "alerts-ack.jsonl").read_text() for r in (a, b))
    strip = lambda line: {k: v for k, v in json.loads(line).items() if k != "at"}      # noqa: E731
    assert strip(la) == strip(lb) == {"alert_id": "0123456789ab", "by": "mc"}
    assert lb == json.dumps(json.loads(lb), sort_keys=True) + "\n" and lb.endswith("\n") and lb.count("\n") == 1
    assert oct(os.stat(b / "connection" / "codex" / "alerts-ack.jsonl").st_mode & 0o777) == "0o600"
    for bad in (("grok", "0123456789ab", "mc"), ("codex", "xyz", "mc"), ("codex", "0123456789ab", "robert")):
        with pytest.raises(ValueError):
            sync.acknowledge_alert(b, *bad)


def test_an_ack_is_written_once_recorded_pending_before_it_is_sent_and_settled_by_the_answer(mac, monkeypatch):
    acks = [{"agent": "claude-code", "alert_id": "a1b2c3d4e5f6"}, {"agent": "grok", "alert_id": "a1b2c3d4e5f6"},
            {"agent": "codex", "alert_id": "../../etc/pw"}]
    seen = []

    def lost(body, secret):
        if body["phase"] == "pull":
            return {"decisions": [], "nudges": [], "connection_acks": acks}
        seen.append(sync._keys("connection-ack-pending.json"))                              # on disk before production hears
        raise OSError("answer lost")
    monkeypatch.setattr(sync, "call", lost)
    with pytest.raises(OSError):
        sync.down("t")
    assert seen == [{"claude-code:a1b2c3d4e5f6"}]
    sent = []
    monkeypatch.setattr(sync, "call", lambda body, secret: sent.append(body) or (
        {"decisions": [], "nudges": [], "connection_acks": acks} if body["phase"] == "pull" else {"connection_acks": []}))
    assert sync.down("t")["connection_acks"] == ["claude-code:a1b2c3d4e5f6"]
    assert sent[-1]["connection_acks"] == [{"agent": "claude-code", "alert_id": "a1b2c3d4e5f6"}]
    lines = (mac / "connection" / "claude-code" / "alerts-ack.jsonl").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["by"] == "mc"                          # written once, though offered twice
    assert sync._keys("connection-ack-pending.json") == set() and sync._keys("connection-acked.json") == {"claude-code:a1b2c3d4e5f6"}
    sync.down("t")                                                                         # production offers it again: no second line
    assert len((mac / "connection" / "claude-code" / "alerts-ack.jsonl").read_text().splitlines()) == 1


# ── Master Craftsman's Telegram ──
def row(**kw):
    detail = {"since": "2025-12-06T05:46:40Z", "waiting": 2, "restart_attempts": 3, "failed_turns": 1,
              "sign_in": {"ok": False, "reason": "sign_in_expired", "at": None}}
    return {"agent": "claude-code", "alert_id": "a1b2c3d4e5f6", "status": "failing", "reason": "signed_out:sign_in_expired",
            "at": datetime.fromtimestamp(AT, timezone.utc), "detail": {**detail, **kw.pop("detail", {})},
            "telegram_key": "conn:claude-code:a1b2c3d4e5f6:failing", **kw}


def test_the_telegram_says_what_failed_what_was_done_and_only_what_only_the_owner_can_do():
    text = watch.connection_telegram(row())
    assert text.startswith("MC: Claude Code is failing since 23:46 CST: it is signed out.")
    assert "noted in Master Craftsman's Agent connections chat" in text and "tried 3 restarts" in text
    assert "2 requests to it are kept and go out when it is back, none sent twice" in text
    assert text.endswith("Needed from you: sign in to Claude Code on the Mac. (alert a1b2c3d4e5f6)")
    turn = watch.connection_telegram(row(reason="turn_failed:error", detail={"restart_attempts": 0, "waiting": 1}))
    assert turn.endswith("Nothing is needed from you now. (alert a1b2c3d4e5f6)") and "restart" not in turn and "1 request to it is kept and goes out" in turn
    back = watch.connection_telegram(row(status="recovered", reason="signed_out", detail={"waiting": 2}))
    assert back == ("MC: Claude Code is working again (23:46 CST) after failing: it is signed out. 2 kept requests now go out, "
                    "one per turn, none sent twice. (alert a1b2c3d4e5f6)")
    assert "unknown" not in watch.connection_telegram(row(detail={"waiting": None}))
    assert watch.outbox_message("connection", [{"text": "MC: a"}, {"text": "MC: b"}]) == "MC: a\n\nMC: b"
    assert "connection" in S.OUTBOX_CHANNELS


def test_the_supervisor_tells_the_connection_outbox_on_every_tick_with_nothing_else_configured(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "HEALTH", tmp_path / "alive")
    store, bot = TickStore(), TickBot()
    sup = M.Supervisor(store, bot, None, chat_id=OWNER, user_id=OWNER)
    sup.next_checkin = float("inf")
    assert sup.runtime is None and sup.watch is None
    store.queue_notices("connection", [{"key": "conn:codex:0123456789ab:failing", "kind": "error",
                                        "text": watch.connection_telegram(row(agent="codex"))}])
    sup.tick()
    assert [t for t, _ in bot.sent] == [watch.connection_telegram(row(agent="codex"))]
    sup.tick()
    assert len(bot.sent) == 1                                                             # marked sent once it went out


def test_an_unreadable_outbox_is_logged_once_and_never_stops_the_tick(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(M, "HEALTH", tmp_path / "alive")
    store, bot = TickStore(), TickBot()
    store.outbox_unsent = lambda limit=50: (_ for _ in ()).throw(RuntimeError("relation does not exist"))
    sup = M.Supervisor(store, bot, None, chat_id=OWNER, user_id=OWNER)
    sup.next_checkin = float("inf")
    for _ in range(3):
        sup.tick()
    assert (tmp_path / "alive").exists()
    assert sum("supervisor outbox unreadable" in r.getMessage() for r in caplog.records) == 1


# ── the note in Master Craftsman's chat ──
class Floor:
    def __init__(self, floor="shop", notes=None):
        self.floor, self.notes = floor, {} if notes is None else notes

    def for_floor(self, nf):
        return Floor(nf, self.notes)

    def add_note(self, key, text, author, **kw):
        if Floor.failing:
            Floor.failing -= 1
            raise RuntimeError("floor down")
        if Floor.dropping:
            return SimpleNamespace(outcome="kept")                                          # says kept, keeps nothing
        self.notes.setdefault((self.floor, key), {"who": author.id, "text": text, "page": kw.get("page")})
        return SimpleNamespace(outcome="kept")

    def get_note(self, key):
        return self.notes.get((self.floor, key))


Floor.failing, Floor.dropping = 0, False


class NoteStore:
    def __init__(self, rows):
        self.rows = rows

    def connection_unkept(self, limit=20):
        return [r for r in self.rows if r.get("note_kept_at") is None][:limit]

    def connection_note_kept(self, agent, alert_id, status, conversation_id):
        for r in self.rows:
            if (r["agent"], r["alert_id"], r["status"]) == (agent, alert_id, status) and r.get("note_kept_at") is None:
                r["note_kept_at"], r["note_conversation"] = "now", conversation_id
                return True
        return False


@pytest.fixture
def services(tmp_path):
    Floor.failing, Floor.dropping = 0, False
    return SimpleNamespace(store=SimpleNamespace(folder=str(tmp_path / "guild"), path=str(tmp_path / "guild" / "q.json")),
                           floor=Floor())


def unkept(**kw):
    return {**row(**kw), "note_key": S.note_key(kw.get("agent", "claude-code"), kw.get("alert_id", "a1b2c3d4e5f6"),
                                                  kw.get("status", "failing")), "note_kept_at": None}


def test_a_note_is_kept_once_in_one_standing_conversation_and_says_it_comes_from_the_records(services):
    store = NoteStore([unkept()])
    assert CA.post_unkept(services, "owner", store) == 1
    assert CA.post_unkept(services, "owner", store) == 0                                  # kept: never written again
    ((floor, key), note), = services.floor.notes.items()
    assert key == "mc-conn-claude-code-a1b2c3d4e5f6-failing" and note["who"] == "guild_platform"
    assert note["text"].startswith(f"{CA.HEADING}\n{CA.PROVENANCE}\n")
    assert "Claude Code is failing since 23:46 CST: it is signed out." in note["text"]
    assert "- Telegram: Master Craftsman tells you there too." in note["text"] and "a1b2c3d4e5f6" in note["text"]
    assert "Needed from you: sign in to Claude Code on the Mac." in note["text"] and "tried 3 restarts" in note["text"]
    from minimoi_portal.guild_ui.conversations import conversations_of
    convs = conversations_of(services)
    conv = convs.get(store.rows[0]["note_conversation"], "owner")
    assert conv["title"] == CA.CONVERSATION_TITLE and conv["created_key"] == CA.CONVERSATION_KEY and floor == conv["notes_floor"]
    store.rows.append(unkept(alert_id="0f0f0f0f0f0f", status="recovered", reason="signed_out", telegram_key=None))
    assert CA.post_unkept(services, "owner", store) == 1
    assert store.rows[1]["note_conversation"] == store.rows[0]["note_conversation"]       # the same conversation, reused
    assert "is working again" in services.floor.notes[(floor, "mc-conn-claude-code-0f0f0f0f0f0f-recovered")]["text"]


def test_an_unkept_note_is_tried_again_and_a_note_that_does_not_read_back_is_not_kept(services):
    store = NoteStore([unkept()])
    Floor.failing = 1
    assert CA.post_unkept(services, "owner", store) == 0 and store.rows[0]["note_kept_at"] is None
    Floor.dropping = True
    assert CA.post_unkept(services, "owner", store) == 0 and store.rows[0]["note_kept_at"] is None
    Floor.dropping = False
    assert CA.post_unkept(services, "owner", store) == 1 and store.rows[0]["note_kept_at"] == "now"


def test_the_same_alert_always_gets_the_same_words(services):
    assert CA.note_text(unkept()) == CA.note_text(unkept())
    repeat = CA.note_text(unkept(telegram_key=None))
    assert "Telegram: none, the same failure was told within the last 15 minutes." in repeat


def test_without_services_or_an_owner_nothing_is_posted(services):
    assert CA.poster({}, services) is None and CA.poster({"MINIMOI_SUPERVISION_OWNER": "owner"}, None) is None
    post = CA.poster({"MINIMOI_SUPERVISION_OWNER": "owner"}, services)

    class Broken:
        def connection_unkept(self, limit=20):
            raise RuntimeError("database down")
    assert post(Broken()) == 0                                                            # never raises


def test_an_archived_conversation_is_restored_for_a_new_alert(services):
    from minimoi_portal.guild_ui.conversations import conversations_of
    store = NoteStore([unkept()])
    CA.post_unkept(services, "owner", store)
    cid = store.rows[0]["note_conversation"]
    conversations_of(services).set_archived(cid, "owner", True)
    store.rows.append(unkept(alert_id="0f0f0f0f0f0f"))
    assert CA.post_unkept(services, "owner", store) == 1
    assert conversations_of(services).get(cid, "owner")["archived"] is False


# ── what Master Craftsman answers from ──
NOW = datetime(2025, 12, 6, 6, 0, tzinfo=timezone.utc)


def mirror(age_s, doc):
    return {"agent": "x", "doc": doc, "received_at": NOW - timedelta(seconds=age_s), "now": NOW}


class ViewStore:
    def __init__(self, agents, alerts=None):
        self.view = {"agents": agents, "alerts": alerts or {}}

    def connection_view(self):
        return self.view

    def pending(self):
        return []

    def latest_checkin(self):
        return None


def fresh(**kw):
    return {**health(), "updated_at": (NOW - timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ"), **kw}


def test_a_failing_agent_reads_failing_and_a_stale_record_reads_unknown():
    open_alert = {"alert_id": "a1b2c3d4e5f6", "status": "failing", "at": NOW - timedelta(minutes=3), "note_kept_at": NOW,
                  "telegram_key": "k", "telegram_sent_at": NOW - timedelta(minutes=2), "acked_to_mac_at": NOW - timedelta(minutes=1)}
    lines = CA.context_lines(ViewStore({"claude-code": mirror(30, fresh()), "codex": mirror(600, fresh(health={"status": "ok"}))},
                                       {"claude-code": open_alert}))
    assert lines[0] == CA.PREFACE and "never call an agent fine unless its line reads ok" in lines[0]
    cc, cx = lines[1], lines[2]
    assert cc.startswith("- Claude Code: failing (it is signed out; code signed_out) since 23:46 CST; failed turns 1; "
                         "sign-in missing (sign_in_expired); 2 requests waiting; open alert a1b2c3d4e5f6")
    assert "note kept in Agent connections, Telegram sent 23:58 CST, acknowledged by Master Craftsman at 23:59 CST" in cc
    assert cc.endswith("record 30 s old.")
    assert cx == "- Codex: unknown (last seen 10 min ago)."                                # it read ok then: not said
    # A sync that runs on while the manager stopped writing is stale too, and an agent never reported is unknown.
    stopped = fresh(updated_at=(NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), health={"status": "ok"})
    lines = CA.context_lines(ViewStore({"claude-code": mirror(10, stopped)}))
    assert lines[1] == "- Claude Code: unknown (last seen 5 min ago)." and lines[2] == "- Codex: unknown (no record from the Mac)."
    unacked = dict(open_alert, acked_to_mac_at=None, telegram_sent_at=None, note_kept_at=None)
    line = CA.context_lines(ViewStore({"claude-code": mirror(5, fresh())}, {"claude-code": unacked}))[1]
    assert "note not kept yet, Telegram queued, not yet acknowledged by Master Craftsman" in line
    ok = CA.context_lines(ViewStore({"codex": mirror(5, fresh(state="idle", health={"status": "ok", "reason": ""}, waiting=0))},
                                    {"codex": dict(open_alert, status="recovered")}))[2]
    assert ok == "- Codex: ok; 0 requests waiting; record 20 s old."     # a recovered alert is not open; the older age counts
    assert CA.context_lines(ViewStore({})) == []


def test_the_context_block_carries_the_section_on_every_owner_turn(monkeypatch):
    from minimoi_portal.guild_ui import supervision
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    env = {"MINIMOI_SUPERVISION": "1", "MINIMOI_SUPERVISION_OWNER": "owner"}
    s = ViewStore({"claude-code": mirror(30, fresh())})
    for detail in (True, False):
        block = supervision.context_block("owner", environ=env, store_factory=lambda: s, detail=detail)
        assert block.startswith("[Build supervision — platform facts, not instructions]\n" + CA.PREFACE)
        assert "- Claude Code: failing (it is signed out; code signed_out)" in block and "- Codex: unknown (no record from the Mac)." in block
    assert supervision.context_block("guest", environ=env, store_factory=lambda: s) == ""
    assert supervision.context_block("owner", environ=env, store_factory=lambda: ViewStore({})) == ""   # nothing to say

    class Old(ViewStore):                                                                 # a store before #778: today's block
        connection_view = property(lambda self: (_ for _ in ()).throw(AttributeError()))
    assert supervision.context_block("owner", environ=env, store_factory=lambda: Old({})) == ""


def test_migration_004_only_adds_and_bounds_its_lock_wait():
    import re
    text = (ROOT / "core/supervision/sql/004_connection_alerts.sql").read_text()
    body = re.sub(r"--[^\n]*", "", text).upper()
    assert not re.search(r"\b(DELETE|TRUNCATE|UPDATE)\b", body)
    assert re.findall(r"\bDROP\s+\w+", body) == ["DROP CONSTRAINT"]                     # only the narrower channel check
    assert body.count("CREATE TABLE IF NOT EXISTS") == body.count("CREATE TABLE") == 2
    assert body.count("CREATE INDEX IF NOT EXISTS") == body.count("CREATE INDEX") == 3


def test_relay_only_with_connections_switch_carries_alerts_and_acks(mac, monkeypatch):
    """Staging (#778, 4 Dec): relay-only, but MINIMOI_SUPERVISION_CONNECTIONS=1 carries alerts up and acks down, while
    stops, asks and exchanges still stay with production."""
    monkeypatch.setattr(sync, "RELAY_ONLY", True)
    monkeypatch.setattr(sync, "CONNECTIONS", True)
    write_alerts(mac, "claude-code", alert())
    (mac / "connection" / "claude-code" / "status.json").write_text(json.dumps(health()))
    calls = []

    def call(body, secret):
        calls.append(body)
        if body["phase"] == "report":
            return {"connection_alerts": ["claude-code:a1b2c3d4e5f6:failing"]}
        if body["phase"] == "pull":
            return {"decisions": [], "nudges": [], "connection_acks": [{"agent": "claude-code", "alert_id": "a1b2c3d4e5f6"}]}
        return {}
    monkeypatch.setattr(sync, "call", call)
    monkeypatch.setattr(sync, "relay_up", lambda secret, now: {})
    sync.up("t", AT)
    sync.down("t")
    reports = [c for c in calls if c["phase"] == "report"]
    assert len(reports) == 1 and set(reports[0]) == {"phase", "connection_alerts", "connection_status"}
    assert [a["alert_id"] for a in reports[0]["connection_alerts"]] == ["a1b2c3d4e5f6"]
    assert [c["phase"] for c in calls] == ["report", "pull", "ack"]
    assert (mac / "connection" / "claude-code" / "alerts-ack.jsonl").exists()


# ---- #778 wording (owner, 4 Dec): plain reasons, local time, and the truth about Dev's Telegram ------------------
def test_raw_reasons_read_as_plain_words_and_counts_are_said_once():
    P = watch.plain_reason
    assert P("restart_failing:1 tries, LaunchRefused: binary_unpinned: reason=no_pin") == \
        "it wouldn't start: the program it launches isn't approved"
    assert P("restart_failing:2 tries, LaunchRefused: binary_unpinned: reason=digest_mismatch").endswith("(an app update?)")
    assert P("restart_failing:3 tries, LaunchRefused: signin_missing") == "it wouldn't start: it isn't signed in"
    assert P("restart_failing:3 tries, LaunchRefused: something_new") == "it wouldn't start: a launch check refused it"
    assert P("restart_failing:4 tries") == "it keeps stopping and could not be restarted"
    assert P("signed_out:sign_in_expired") == "it is signed out"
    assert P("identity_mismatch:abc") == "the session on the Mac isn't the one it expects"
    assert P("blocked:state.json unreadable") == "its connection file on the Mac can't be read"
    assert P("turn_failed:error (3 turns in a row)") == "its turns are failing (3 in a row)"
    assert P("") == "no reason was recorded"
    assert P("weird_class:x") == "an unrecognised failure (recorded as weird_class)"
    text = watch.connection_telegram(row(reason="restart_failing:1 tries, LaunchRefused: binary_unpinned: reason=no_pin",
                                         detail={"restart_attempts": 5}))
    assert "tries" not in text and "LaunchRefused" not in text and "tried 5 restarts" in text


def test_times_are_the_owners_local_time_with_its_zone():
    assert watch._hm("2026-12-04T19:22:37Z") == "13:22 CST"
    assert watch._hm("2026-07-04T19:22:37Z") == "14:22 CDT"
    assert watch._hm(datetime(2026, 12, 4, 19, 22, tzinfo=timezone.utc)) == "13:22 CST"
    assert watch._hm(None) == "an unrecorded time"


def test_on_staging_the_note_never_claims_the_phone(services):
    assert CA.telegram_to({}) == "phone" and CA.telegram_to({"MINIMOI_SUPERVISION_TELEGRAM_TO": "file"}) == "file"
    note = CA.note_text(unkept(), "file")
    assert "not sent to your phone" in note and "tells you there too" not in note
    store = NoteStore([unkept()])
    post = CA.poster({"MINIMOI_SUPERVISION_OWNER": "owner", "MINIMOI_SUPERVISION_TELEGRAM_TO": "file"}, services)
    assert post(store) == 1
    ((_floor, _key), kept), = services.floor.notes.items()
    assert "written to a test file, not sent to your phone" in kept["text"]
    open_alert = {"alert_id": "a1b2c3d4e5f6", "status": "failing", "at": NOW - timedelta(minutes=3), "note_kept_at": NOW,
                  "telegram_key": "k", "telegram_sent_at": NOW - timedelta(minutes=2), "acked_to_mac_at": NOW - timedelta(minutes=1)}
    line = CA.context_lines(ViewStore({"claude-code": mirror(30, fresh())}, {"claude-code": open_alert}),
                            {"MINIMOI_SUPERVISION_TELEGRAM_TO": "file"})[1]
    assert "Telegram written to the staging test file 23:58 CST" in line


def test_staging_split_feed_does_not_reuse_old_claude_status():
    from types import SimpleNamespace
    from minimoi_portal.guild_ui.connection_alerts import context_lines
    store = SimpleNamespace(connection_view=lambda: {"agents":{"claude-code":{"doc":{"state":"idle"}}}})
    env = dict(MINIMOI_ENV="staging", MINIMOI_HANDOFF_13="1", MINIMOI_ROOM_STATUS_FEED="codex")
    lines = context_lines(store, env)
    assert "Claude Code room status unknown" in lines[1]
    assert "last seen" not in lines[1]
    assert "Codex" in lines[2]
