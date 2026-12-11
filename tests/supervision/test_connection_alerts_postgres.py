"""#778 end to end on a disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database): a real connection manager
on a fake clock fails; the real Mac sync carries its alert up through the portal's real door into the real store; Master
Craftsman's note is kept in its "Agent connections" chat and its Telegram goes out through the real supervisor; only then
does the acknowledgement come down into alerts-ack.jsonl, and the Mac's own 5-minute Telegram stands down. Floors are
stood in for (the conversation store is the real file store); no Telegram, no network, no model."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core import agent_requests as ar  # noqa: E402
from core.agent_requests import connection as C  # noqa: E402
from core.supervision.store import Refused, Store  # noqa: E402
from minimoi_portal.guild_ui import connection_alerts as CA  # noqa: E402
from scripts.mc_host import supervision_sync as sync  # noqa: E402
from services.supervisor import main as M  # noqa: E402
from tests.agent_requests.test_connection_health import Alerts, Clock, Fake, SID  # noqa: E402
from tests.supervision.test_connection_alerts import Floor, alert, health  # noqa: E402
from tests.supervision.test_supervision import OWNER  # noqa: E402
from tests.supervision.test_supervision_postgres import FakeBot  # noqa: E402

import time  # noqa: E402
MIGRATIONS = ("core/supervision/sql/001_supervision.sql", "core/supervision/sql/002_grok_and_exchanges.sql",
              "core/supervision/sql/003_runtime_decisions_and_watch.sql", "core/supervision/sql/004_connection_alerts.sql")


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class ConnectionAlerts(PostgresFixture, unittest.TestCase):
    migrations = MIGRATIONS

    def setUp(self):
        self.truncate()
        self.addCleanup(self.truncate)          # the real sync mirrors the ledger's exchanges too: none is left for other tests
        self.store = Store(self.connect)
        tmp = Path(tempfile.mkdtemp())
        self.ledger, self.state = tmp / "ledger", tmp / "state"
        Floor.failing, Floor.dropping = 0, False
        self.services = SimpleNamespace(store=SimpleNamespace(folder=str(tmp / "guild"), path=str(tmp / "guild" / "q.json")),
                                        floor=Floor())
        for name, value in (("LEDGER", self.ledger), ("ROOT", self.state), ("WORKER_LEDGER", tmp / "no-worker"),
                            ("RELAY_ONLY", False)):
            p = mock.patch.object(sync, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"DATABASE_URL": "postgresql://unused"})
        p.start()
        self.addCleanup(p.stop)
        # The Mac sync's calls go through the portal's real door (Flask, jsonify), with the services that post notes.
        from flask import Flask
        from minimoi_portal.guild_ui import supervision
        app, secret = Flask("conn"), "s" * 48
        self.env = {"MINIMOI_SUPERVISION": "1", "MINIMOI_SUPERVISION_OWNER": "owner",
                    "MINIMOI_SUPERVISION_WORKER_TOKEN_SHA256": hashlib.sha256(secret.encode()).hexdigest()}
        supervision.attach(app, self.env, store_factory=lambda: self.store, per_minute=100000, services=self.services)
        client = app.test_client()

        def call(body, _secret):
            r = client.post(supervision.PATH, data=sync._body(body), content_type="application/json",
                            headers={"Authorization": "Bearer " + secret})
            if r.status_code != 200:
                raise OSError(f"http {r.status_code}")
            return json.loads(r.get_data()[:sync.READ_MAX])
        p = mock.patch.object(sync, "call", call)
        p.start()
        self.addCleanup(p.stop)
        self.clock, self.provider, self.alerts = Clock(time.time()), Fake(), Alerts()      # the record's age is read against now
        self.manager = C.ConnectionManager(str(self.ledger), "claude-code", self.provider, session_id=SID, clock=self.clock,
                                           alert=self.alerts)
        self.addCleanup(self.manager.close)
        self.bot = FakeBot()
        self.supervisor = M.Supervisor(self.store, self.bot, None, chat_id=OWNER, user_id=OWNER)

    def truncate(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.supervision_connection_alerts, guild.supervision_connections, guild.supervision_outbox, "
                        "guild.supervision_exchanges")
        self.guard.commit()

    def q(self, sql, *args):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()

    def fail(self):
        ar.create_request(str(self.ledger), request_id=ar.request_id_for("kept"), frm="mc", to="claude-code", action="Wait.")
        self.provider.signin = (False, "not_signed_in")
        self.manager.step()

    def sync_once(self):
        sync.up("t", self.clock.t)
        return sync.down("t")

    def acks_on_the_mac(self):
        path = self.ledger / "connection" / "claude-code" / "alerts-ack.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def notes(self):
        return {k: v["text"] for (_, k), v in self.services.floor.notes.items()}

    # ── the cases ──
    def test_a_runner_notice_goes_out_unheld_and_is_found_by_its_prefix(self):
        key = "runner-silent:mac-1:2026-12-11T15:00:00+00:00"
        item = {"key": key, "kind": "error", "text": "Your Mac's job runner has not been heard from."}
        self.assertEqual(self.store.queue_notices("connection", [item]), [key])
        self.assertEqual(self.store.queue_notices("connection", [item]), [])
        self.assertEqual(self.store.last_notice_key("runner-silent:mac-1:"), key)
        self.assertIsNone(self.store.last_notice_key("runner-silent:mac_1:"))           # a plain string, no pattern
        self.assertIn(key, [r["key"] for r in self.store.outbox_unsent()])              # no alert row holds it back

    def test_an_alert_travels_up_once_and_a_repeat_post_is_a_no_op(self):
        self.fail()
        sync.up("t", self.clock.t)
        rows = self.q("SELECT agent, status, reason, note_kept_at IS NOT NULL, telegram_key, detail->>'waiting' FROM guild.supervision_connection_alerts")
        (agent, status, reason, kept, tg, waiting), = rows
        assert (agent, status, reason, kept, waiting) == ("claude-code", "failing", "signed_out:not_signed_in", True, "1")
        (doc, ), = self.q("SELECT doc FROM guild.supervision_connections WHERE agent='claude-code'")
        assert doc["health"]["status"] == "failing" and doc["waiting"] == 1
        (channel, text), = self.q("SELECT channel, text FROM guild.supervision_outbox WHERE key=%s", tg)
        assert channel == "connection" and text.startswith("MC: Claude Code is failing since ") and ": it is signed out. Done: " in text
        assert "Needed from you: sign in to Claude Code on the Mac." in text and "1 request to it is kept" in text
        (note,) = self.notes().values()
        assert note.startswith(CA.HEADING) and CA.PROVENANCE in note
        # The answer was lost: the Mac posts the same alert again. Nothing new anywhere.
        os.unlink(self.state / "connection-sent.json")
        sync.up("t", self.clock.t)
        assert len(self.q("SELECT 1 FROM guild.supervision_connection_alerts")) == 1
        assert len(self.q("SELECT 1 FROM guild.supervision_outbox")) == 1 and len(self.notes()) == 1
        assert sync._keys("connection-sent.json") == {f"claude-code:{self.alert_id()}:failing"}

    def alert_id(self):
        return self.q("SELECT alert_id FROM guild.supervision_connection_alerts WHERE status='failing'")[0][0]

    def test_the_alert_and_its_telegram_are_written_together_or_not_at_all(self):
        body = {"phase": "report", "connection_alerts": [alert()], "connection_status": {"claude-code": health()}}
        real = Store._queue

        def broken(cur, channel, item):
            raise RuntimeError("outbox refused")
        with mock.patch.object(Store, "_queue", staticmethod(broken)):
            with self.assertRaises(RuntimeError):
                self.store.worker(body)
        assert self.q("SELECT 1 FROM guild.supervision_connection_alerts") == []
        assert self.q("SELECT 1 FROM guild.supervision_outbox") == [] and self.q("SELECT 1 FROM guild.supervision_connections") == []
        with mock.patch.object(Store, "_queue", staticmethod(real)):
            assert self.store.worker(body)["connection_alerts"] == ["claude-code:a1b2c3d4e5f6:failing"]
        assert len(self.q("SELECT 1 FROM guild.supervision_connection_alerts")) == 1 == len(self.q("SELECT 1 FROM guild.supervision_outbox"))
        with self.assertRaises(Refused):                                          # refused whole: nothing half written
            self.store.worker(dict(body, connection_alerts=[alert(alert_id="b" * 12), alert(text="bell\x07")]))
        assert len(self.q("SELECT 1 FROM guild.supervision_connection_alerts")) == 1

    def test_no_ack_until_the_note_is_kept_and_the_telegram_went_out(self):
        self.store.worker({"phase": "report", "connection_alerts": [alert()], "connection_status": {"claude-code": health()}})
        assert "connection_acks" not in self.store.worker({"phase": "pull"})
        refused = {"phase": "ack", "connection_acks": [{"agent": "claude-code", "alert_id": "a1b2c3d4e5f6"}]}
        assert self.store.worker(refused)["connection_acks"] == []                # not offered: not recorded
        self.supervisor.tell_outbox()
        assert self.bot.sent == []                                                # its words name the note: it waits for it
        assert self.store.connection_note_kept("claude-code", "a1b2c3d4e5f6", "failing", "c-0123456789ab")
        assert not self.store.connection_note_kept("claude-code", "a1b2c3d4e5f6", "failing", "c-0123456789ab")   # once
        assert "connection_acks" not in self.store.worker({"phase": "pull"})       # note kept, Telegram not sent yet
        self.supervisor.tell_outbox()
        assert self.bot.sent[0][1].startswith("MC: Claude Code is failing")
        got = self.store.worker({"phase": "pull"})
        assert got["connection_acks"] == [{"agent": "claude-code", "alert_id": "a1b2c3d4e5f6"}]
        assert self.store.worker(refused)["connection_acks"] == ["claude-code:a1b2c3d4e5f6"]
        assert "connection_acks" not in self.store.worker({"phase": "pull"})
        assert self.store.worker(refused)["connection_acks"] == []                # recorded once

    def test_the_ack_reaches_the_mac_and_its_backstop_stands_down(self):
        self.fail()
        self.sync_once()                                                          # up: stored, note kept; Telegram not out yet
        assert self.acks_on_the_mac() == []
        self.supervisor.tell_outbox()                                             # Master Craftsman's Telegram
        assert len(self.bot.sent) == 1 and self.bot.sent[0][1].startswith("MC: Claude Code is failing")
        got = self.sync_once()
        assert got["connection_acks"] == [f"claude-code:{self.alert_id()}"]
        (ack,) = self.acks_on_the_mac()
        assert ack["alert_id"] == self.alert_id() and ack["by"] == "mc"
        (acked,), = self.q("SELECT acked_to_mac_at IS NOT NULL FROM guild.supervision_connection_alerts")
        assert acked
        from minimoi_portal.guild_ui import supervision
        block = supervision.context_block("owner", environ=self.env, store_factory=lambda: self.store)
        line = next(x for x in block.splitlines() if x.startswith("- Claude Code:"))
        assert line.startswith("- Claude Code: failing (it is signed out; code signed_out) since ")
        assert "sign-in missing (not_signed_in); 1 request waiting; open alert" in line
        assert "note kept in Agent connections, Telegram sent" in line and "acknowledged by Master Craftsman at" in line
        assert "- Codex: unknown (no record from the Mac)." in block
        self.clock.advance(C.MC_GRACE_S + 1)
        self.manager.step()
        assert self.alerts.sent == []                                             # the Mac's own Telegram stood down

    def test_without_master_craftsman_s_telegram_the_mac_s_backstop_still_fires(self):
        self.fail()
        self.sync_once()
        self.sync_once()                                                          # the supervisor never ran
        assert self.acks_on_the_mac() == []
        self.clock.advance(C.MC_GRACE_S + 1)
        self.manager.step()
        assert len(self.alerts.sent) == 1 and "has not acknowledged it after 5 min" in self.alerts.sent[0]

    def test_a_recovery_gets_its_own_note_and_telegram(self):
        self.fail()
        self.sync_once()
        self.supervisor.tell_outbox()
        self.sync_once()
        self.provider.signin = (True, "")
        self.clock.advance(C.SIGNIN_RECHECK_S)
        self.manager.step()
        self.sync_once()
        statuses = self.q("SELECT status, note_kept_at IS NOT NULL, telegram_key IS NOT NULL FROM guild.supervision_connection_alerts ORDER BY at")
        assert statuses == [("failing", True, True), ("recovered", True, True)]
        notes = self.notes()
        assert len(notes) == 2 and any("is working again" in t for t in notes.values())
        self.supervisor.tell_outbox()
        assert len(self.bot.sent) == 2 and self.bot.sent[1][1].startswith("MC: Claude Code is working again")
        assert "1 kept request now goes out" in self.bot.sent[1][1]
        self.sync_once()
        assert len(self.acks_on_the_mac()) == 2 and self.alerts.sent == []
        from minimoi_portal.guild_ui import supervision
        block = supervision.context_block("owner", environ=self.env, store_factory=lambda: self.store)
        assert "open alert" not in block

    def test_a_repeat_failure_is_noted_without_a_telegram(self):
        self.store.worker({"phase": "report", "connection_alerts": [alert(sent="repeat_not_sent")]})
        assert self.q("SELECT telegram_key FROM guild.supervision_connection_alerts") == [(None,)]
        assert self.q("SELECT 1 FROM guild.supervision_outbox") == []
        CA.post_unkept(self.services, "owner", self.store)
        got = self.store.worker({"phase": "pull"})                               # note kept, nothing to send: acked
        assert got["connection_acks"] == [{"agent": "claude-code", "alert_id": "a1b2c3d4e5f6"}]
        # A recovery from a failure that was never told on Telegram is not told there either.
        later = alert(alert_id="b" * 12, status="recovered")
        later["at"] += 60
        self.store.worker({"phase": "report", "connection_alerts": [later]})
        assert self.q("SELECT telegram_key FROM guild.supervision_connection_alerts WHERE status='recovered'") == [(None,)]

    def test_migration_004_runs_again_and_the_outbox_takes_the_connection_channel_only(self):
        with self.guard.cursor() as cur:
            cur.execute((ROOT / MIGRATIONS[-1]).read_text())
            cur.execute((ROOT / MIGRATIONS[-2]).read_text())                      # 003 again does not narrow it back
            cur.execute((ROOT / MIGRATIONS[-1]).read_text())
        self.guard.commit()
        assert self.store.queue_notices("connection", [{"key": "k-1", "kind": "error", "text": "MC: x"}]) == ["k-1"]
        import psycopg2
        with self.assertRaises(psycopg2.errors.CheckViolation):
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("INSERT INTO guild.supervision_outbox (key, channel, kind, text) VALUES ('k-2', 'other', 'error', 'x')")
