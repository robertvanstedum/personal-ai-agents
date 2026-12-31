"""A database restored to an earlier moment stays closed until every withdrawal made since is in it again (cube slice 9).
A real dump and restore, on a disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from uuid import uuid4

from tests.cube.test_obligations_and_status import DSN, Followed, ago

from core import stop
from core.cube import restore, where
from core.occurrences import reading
from core.occurrences.store import Occurrences

GRANTS = ("core/minimoi_actions/sql/004_action_receipts.sql", "core/minimoi_actions/sql/005_action_grants.sql")


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Restored(Followed):
    migrations = Followed.migrations + GRANTS + ("core/occurrences/sql/012_access_changes.sql",) * 2

    @classmethod
    def tearDownClass(cls):
        with cls.guard.cursor() as cur:                                      # later classes share this database
            cur.execute("DROP FUNCTION guild.readers_changed, guild.readers_remembered, guild.grant_revoked CASCADE")
            cur.execute("TRUNCATE guild.access_changes")
        cls.guard.commit()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.sql("TRUNCATE guild.access_changes")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.witness = self.folder / "witness.json"
        self.env = {restore.FILE: str(self.witness)}

    def entry(self, source_id, words="words"):
        return self.record.ingest("exchange", source_id, "", "message", author="codex", recipient="claude-code", happened_at=ago(5), body=words,
                                  relations={"request": source_id, "entry": "ask"})["no"]

    def hide(self, no):
        self.sql("UPDATE guild.occurrences SET readers = '{cos}' WHERE no = %s", no)

    def grant(self):
        from core.minimoi_actions.grants import CapabilityRule, GrantDefinition, GrantStore
        from core.minimoi_actions.requests import ToolRequest
        request = ToolRequest("guest.reject", 1, b"{}")
        store = GrantStore({"guest.reject": CapabilityRule(1, False, True)})
        grant = GrantDefinition(str(uuid4()), "owner", "dev", "conversation", ("owner-turn",), ("mc",), "policy", "guest.reject", 1,
                                (request.arguments_sha256,), 1, datetime.now(timezone.utc) + timedelta(minutes=10))
        with self.connect() as conn:
            store.issue(conn, grant)
        conn.close()
        return store, grant, request

    def covers(self, connect, store, grant, request):
        conn = connect()
        try:
            return store.covers_item(conn, "owner", "dev", grant.grant_id, subject_digest=request.arguments_sha256, capability_prefix="guest.")
        finally:
            conn.close()

    def restored(self, dump):
        """Another database on the same server, from ``dump``."""
        import psycopg2
        from psycopg2.extensions import make_dsn
        name = "mc12_test_back"
        for word in ("DROP DATABASE IF EXISTS ", "CREATE DATABASE "):
            conn = psycopg2.connect(DSN)
            conn.autocommit = True
            conn.cursor().execute(word + name)
            conn.close()
        dsn = make_dsn(DSN, dbname=name)
        subprocess.run([self.tool("pg_restore"), "--exit-on-error", "-d", dsn, str(dump)], check=True)
        connect = lambda: psycopg2.connect(dsn)                              # noqa: E731
        return Occurrences(connect), connect

    @staticmethod
    def tool(name):
        for path in (shutil.which(name), f"/opt/homebrew/opt/postgresql@16/bin/{name}", f"/usr/lib/postgresql/16/bin/{name}"):
            if path and os.path.exists(path):
                return path
        raise unittest.SkipTest(f"{name} is not installed here")

    def test_a_real_restore_stays_closed_until_the_lost_withdrawals_are_made_again(self):
        kept, secret = self.entry("r-kept"), self.entry("r-secret", "only for Chief of Staff")
        store, grant, request = self.grant()
        restore.create(self.record, self.witness)
        dump = self.folder / "db.dump"
        subprocess.run([self.tool("pg_dump"), "-Fc", "-f", str(dump), DSN], check=True)
        later = self.entry("r-later", "came after the backup")
        self.hide(secret)
        self.hide(later)
        with self.connect() as conn:
            store.revoke(conn, "owner", "dev", grant.grant_id)
        conn.close()
        self.assertEqual(restore.refresh(self.record, self.env), 3)

        back, connect = self.restored(dump)
        with mock.patch.dict(os.environ, {restore.FILE: ""}):                # why the gate is there
            self.assertIsNotNone(back.one("mc", secret))
            self.assertIsNone(self.covers(connect, store, grant, request))
        with mock.patch.dict(os.environ, self.env), self.assertLogs("cube.restore", "WARNING"):
            for read in (lambda: back.one("mc", kept), lambda: back.waiting("cos"), lambda: back.recall("mc", "words"), lambda: back.pending("mc"),
                         lambda: back.follow("mc", kept), lambda: reading.one(back, "mc", kept)):
                self.assertRaises(restore.Closed, read)
            self.assertEqual(self.covers(connect, store, grant, request), restore.CLOSED)
            self.assertIn("could not be read", where.where("mc", back).text)
            self.assertIsNone(restore.refresh(back))                        # the older state never overwrites the witness
            self.assertEqual(restore.read(self.witness)["no"], 3)

            self.assertEqual((restore.replay(back, self.witness), restore.replay(back, self.witness)), (3, 0))
            self.assertIsNotNone(back.one("mc", kept))
            self.assertIsNone(back.one("mc", secret))
            self.assertIsNotNone(back.one("cos", secret))
            self.assertEqual(self.covers(connect, store, grant, request), "grant_revoked")
            again = back.ingest("exchange", "r-later", "", "message", author="codex", body="came after the backup", happened_at=ago(5))["no"]
            self.assertIsNone(back.one("mc", again))                        # the sync brings it back; the withdrawal holds
            self.assertIsNotNone(back.one("cos", again))
            self.assertEqual(restore.refresh(back), 0)

    def test_a_history_that_differs_is_not_opened_and_not_repaired(self):
        a, b = self.entry("r-a"), self.entry("r-b")
        self.hide(a)
        restore.create(self.record, self.witness)
        self.sql("TRUNCATE guild.access_changes")
        self.hide(b)                                                         # as many changes, other ones
        self.assertEqual(self.record._run(lambda c: restore.why(c, self.env)), "history_differs")
        with self.assertRaises(restore.WitnessError):
            restore.replay(self.record, self.witness)
        self.assertEqual(self.sql("SELECT count(*) FROM guild.access_changes")[0][0], 1)

    def test_a_witness_that_is_missing_or_changed_keeps_everything_closed(self):
        no = self.entry("r-a")
        why = lambda: self.record._run(lambda c: restore.why(c, self.env))    # noqa: E731
        self.assertEqual(why(), "witness_unreadable")
        restore.create(self.record, self.witness)
        self.assertIsNone(why())
        with self.assertRaises(restore.WitnessError):
            restore.create(self.record, self.witness)
        self.hide(no)
        self.assertIsNone(why())                                             # ahead of the witness is the ordinary state
        self.assertEqual(restore.refresh(self.record, self.env), 1)
        good = json.loads(self.witness.read_text())
        for bad in ({**good, "no": 0}, {**good, "schema": "x"}, {**good, "changes": [{**good["changes"][0], "key": "{}"}]}, [], {"no": 1}):
            self.witness.write_text(json.dumps(bad))
            self.assertEqual(why(), "witness_unreadable", bad)

    def test_every_change_is_numbered_once_and_a_deleted_entry_does_not_come_back_readable(self):
        no = self.entry("r-a")
        self.hide(no)
        self.hide(no)                                                        # the same again is no change
        self.sql("UPDATE guild.occurrences SET body = body WHERE no = %s", no)
        self.sql("UPDATE guild.occurrences SET readers = '{mc,cos}' WHERE no = %s", no)     # given back: that is known too
        self.sql("DELETE FROM guild.occurrences WHERE no = %s", no)
        rows = self.sql("SELECT no, kind, key::jsonb->'readers' FROM guild.access_changes ORDER BY no")
        self.assertEqual(rows, [(1, "readers", ["cos"]), (2, "readers", ["mc", "cos"]), (3, "readers", [])])
        self.assertIsNone(self.record.one("mc", self.entry("r-a")))

    def test_the_file_outside_is_written_as_the_stop_file_is(self):
        with mock.patch.object(stop, "_write", side_effect=OSError), self.assertRaises(OSError):
            restore.create(self.record, self.witness)
        self.assertFalse(self.witness.exists())


class NotSet(unittest.TestCase):
    def test_without_the_setting_nothing_is_asked(self):
        self.assertIsNone(restore.why(None, {}))
        self.assertEqual(restore.refresh(None, {}), 0)


if __name__ == "__main__":
    unittest.main()
