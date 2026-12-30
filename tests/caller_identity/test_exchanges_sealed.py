"""An ask and its replies are signed in the request ledger, carried by the Mac's sync, and checked as they enter the
record (cube slice 1). The second class needs a disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
import json
import os
from pathlib import Path
from datetime import datetime, timezone
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core import agent_requests as ar  # noqa: E402
from core.caller_identity import check, generate, items, keys  # noqa: E402
from core.occurrences import reading, told  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402
from core.supervision.store import Refused, Store, clean_exchange  # noqa: E402
from tests.occurrences.test_occurrences import sync  # noqa: E402

PRIVATE, PUBLIC = generate()
CC_PRIVATE, CC_PUBLIC = generate()
RID = "r-" + "ef56" * 6
ASK = "Read both files.\nSay \u201cdone\u201d when they agree."


class Ledger(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.file = Path(folder.name) / "ledger", Path(folder.name) / "keys.json"
        self.file.write_text(json.dumps({"schema": "minimoi.caller-keys.v1", "installation": "home", "callers": {
            "codex": {"sources": ["exchange"], "sealed_from": "2020-01-01T00:00:00Z", "keys": [{"kid": "codex-1", "public_key": PUBLIC}]},
            "claude-code": {"sources": ["exchange"], "keys": [{"kid": "cc-1", "public_key": CC_PUBLIC}]}}}))
        self.codex = {keys.FILE: str(self.file), "MINIMOI_CALLER_KEY_CODEX": "codex-1:" + PRIVATE}
        self.claude = {keys.FILE: str(self.file), "MINIMOI_CALLER_KEY_CLAUDE_CODE": "cc-1:" + CC_PRIVATE}

    def exchange(self, reply_env):
        with mock.patch.dict(os.environ, self.claude):
            ar.create_request(str(self.root), request_id=RID, frm="claude-code", to="codex", action=ASK)
        with mock.patch.dict(os.environ, reply_env):
            ar.result(str(self.root), RID, "codex", "They agree.")

    def carried(self, **env):
        module = sync(MINIMOI_AGENT_REQUESTS_DIR=str(self.root), MINIMOI_MC_WORKER_LEDGER_DIR=str(self.root / "none"), **env)
        return module.exchanges(set(), time.time())

    WHOLE = {"MINIMOI_SUPERVISION_EXCHANGE_TEXT": "whole", "MINIMOI_SUPERVISION_SEALS": "1"}

    def test_the_sync_carries_seals_only_when_told_and_the_door_takes_them(self):
        self.exchange(self.codex)
        with_seals = self.carried(**self.WHOLE)
        self.assertEqual([e["kind"] for e in with_seals], ["ask", "receipt", "result"])
        for e in with_seals:
            self.assertEqual(clean_exchange(e)["rel"]["seal"], e["rel"]["seal"])
        self.assertFalse([e for e in self.carried(MINIMOI_SUPERVISION_EXCHANGE_TEXT="whole") if "seal" in e.get("rel", {})])
        self.assertFalse([e for e in self.carried(MINIMOI_SUPERVISION_SEALS="1") if "rel" in e])
        for bad in ("s1.x.y", "s1." + "a" * 40 + "." + "b" * 85, 7):
            with self.assertRaises(Refused):
                clean_exchange({**with_seals[0], "rel": {"seal": bad}})

    def test_an_asks_review_time_travels_and_is_part_of_what_was_signed(self):
        with mock.patch.dict(os.environ, self.claude):
            ar.create_request(str(self.root), request_id=RID, frm="claude-code", to="codex", action=ASK, review_by="20261231T180000Z")
        ask, = self.carried(**self.WHOLE)
        self.assertEqual(clean_exchange(ask)["rel"]["review_by"], "20261231T180000Z")
        with self.assertRaises(Refused):
            clean_exchange({**ask, "rel": {"review_by": "20269999T999999Z"}})
        known = keys.registry(self.claude)
        item = dict(request_id=RID, event_id="ask", kind="ask", actor="claude-code", to="codex", sha256=ask["sha256"],
                    at=ar.load(str(self.root), RID)["request"]["created_at"], installation="home")
        for due, state in (("20261231T180000Z", "verified"), ("20270131T180000Z", "refused"), (None, "refused")):
            self.assertEqual(check(known, items.exchange(review_by=due, **item), ask["rel"]["seal"]).state, state)

    def test_the_ledger_works_where_only_its_own_folder_is_installed(self):
        """install_grok_responder_dev.sh copies core/__init__.py and core/agent_requests, nothing else of core."""
        import shutil
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as app:
            os.makedirs(app + "/core/agent_requests")
            shutil.copy(ROOT / "core/__init__.py", app + "/core/")
            for path in (ROOT / "core/agent_requests").glob("*.py"):
                shutil.copy(path, app + "/core/agent_requests/")
            probe = ("import sys; sys.path.insert(0, sys.argv[1])\n"
                     "from core.agent_requests import ledger\n"
                     "assert ledger._sealed({'a': 1}, actor='grok', words='x') == {'a': 1}\n")
            out = subprocess.run([sys.executable, "-I", "-c", probe, app], capture_output=True, text=True, cwd=app, env={})
        self.assertEqual(out.returncode, 0, out.stderr[-1500:])

    def test_with_no_key_file_the_ledger_is_as_before(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(keys.FILE, None)
            ar.create_request(str(self.root), request_id=RID, frm="claude-code", to="codex", action=ASK)
            ar.result(str(self.root), RID, "codex", "They agree.")
        doc = ar.load(str(self.root), RID)
        self.assertFalse([d for d in [doc["request"], *doc["events"]] if "seal" in d])


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Received(PostgresFixture, Ledger):
    migrations = ("core/supervision/sql/001_supervision.sql", "core/supervision/sql/002_grok_and_exchanges.sql",
                  "core/supervision/sql/005_exchanges_whole.sql", "core/occurrences/sql/001_occurrences.sql",
                  "core/occurrences/sql/002_callers.sql")

    def setUp(self):
        super().setUp()
        self.sql("TRUNCATE guild.occurrences, guild.occurrence_callers, guild.intake_refused, guild.supervision_exchanges "
                 "RESTART IDENTITY CASCADE")
        self.record = Occurrences(self.connect)

    def sql(self, text):
        with self.guard.cursor() as cur:
            cur.execute(text)
            rows = cur.fetchall() if cur.description else None
        self.guard.commit()
        return rows

    def take(self, env=None):
        Store(self.connect).worker({"phase": "report", "exchanges": self.carried(**self.WHOLE)})
        return self.record.ingest_exchanges(judge=told.exchange_judge(self.record, self.codex if env is None else env))

    def test_signed_at_the_ledger_verified_in_the_record(self):
        self.exchange(self.codex)
        self.assertEqual((self.take(), self.take()), (3, 0))
        self.assertEqual(self.sql("SELECT o.relations->>'entry', c.state, c.caller FROM guild.occurrences o "
                                  "JOIN guild.occurrence_callers c USING (no) ORDER BY o.no"),
                         [("ask", "verified", "claude-code"), ("receipt", "verified", "codex"), ("result", "verified", "codex")])
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrences WHERE relations ? 'seal'")[0][0], 0)

    def test_partners_are_told_whose_authorship_is_proved(self):
        self.exchange(self.codex)
        self.take()
        self.sql("INSERT INTO guild.occurrences (source, source_id, sort, author, body, body_sha256, body_chars, readers, happened_at) "
                 "SELECT 'note', 'n-' || w, 'note', 'grok', 'Words ' || w, repeat('a', 64), 7, ARRAY['mc','cos'], clock_timestamp() "
                 "FROM unnest(ARRAY['relayed','claimed','unchecked']) w")
        self.sql("INSERT INTO guild.occurrence_callers (no, state, caller) SELECT no, substr(source_id, 3), "
                 "CASE source_id WHEN 'n-relayed' THEN 'codex' ELSE '' END FROM guild.occurrences "
                 "WHERE source_id IN ('n-relayed', 'n-claimed')")
        for reader in ("mc", "cos"):
            text, _ = told.compose(reader, self.record.waiting(reader), self.record.sources(), datetime.now(timezone.utc))
            line = {w: next(x for x in text.splitlines() if "Words " + w in x) for w in ("relayed", "claimed", "unchecked")}
            self.assertIn("[passed on by Codex, writer not proved]", line["relayed"])
            self.assertIn("[unsigned, writer not proved]", line["claimed"])
            self.assertNotIn("proved", line["unchecked"])
            self.assertIn("[signed by its writer]", next(x for x in text.splitlines() if x.startswith("- request")))
            self.assertIn(told.WRITERS, text)
        no = self.sql("SELECT no FROM guild.occurrences WHERE source_id = 'n-claimed'")[0][0]
        lines, facts = reading.one(self.record, "mc", no)
        self.assertIn("Authorship: unsigned, writer not proved.", lines)
        self.assertEqual(facts["writer"], "claimed")

    def test_a_reply_that_only_says_it_is_codex_is_refused(self):
        self.exchange(self.claude)                       # Claude Code's session reports as codex
        self.assertEqual(self.take(), 1)
        self.assertEqual(self.sql("SELECT DISTINCT reason FROM guild.intake_refused"), [("seal_missing",)])
        self.assertEqual(self.sql("SELECT author FROM guild.occurrences"), [("claude-code",)])

    def test_words_or_recipient_changed_on_the_way_are_refused(self):
        self.exchange(self.codex)
        self.take(env={})                                # stored, and taken in unchecked: no key file here
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_callers")[0][0], 0)
        self.sql("TRUNCATE guild.occurrences RESTART IDENTITY CASCADE")
        self.sql("UPDATE guild.supervision_exchanges SET recipient = 'grok' WHERE kind = 'ask'")
        self.sql("UPDATE guild.supervision_exchanges SET text = 'They differ.' WHERE kind = 'result'")
        self.assertEqual(self.record.ingest_exchanges(judge=told.exchange_judge(self.record, self.codex)), 1)
        self.assertEqual(self.sql("SELECT reason, count(*) FROM guild.intake_refused GROUP BY 1 ORDER BY 1"),
                         [("bad_signature", 1), ("words_changed", 1)])


if __name__ == "__main__":
    unittest.main()
