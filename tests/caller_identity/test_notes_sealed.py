"""A note is signed as it is written and checked as it reaches a host's record (cube slice 1). The second class needs a
disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core.caller_identity import check, generate, items, keys  # noqa: E402
from core.mc_notes import register  # noqa: E402
from core.occurrences import told  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402
from scripts import mc_notes  # noqa: E402

PRIVATE, PUBLIC = generate()
OTHER_PRIVATE, OTHER_PUBLIC = generate()


class Written(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.file = Path(folder.name) / "notes", Path(folder.name) / "keys.json"
        self.file.write_text(json.dumps({"schema": "minimoi.caller-keys.v1", "installation": "home", "callers": {
            "codex": {"sources": ["note"], "sealed_from": "2020-01-01T00:00:00Z", "keys": [{"kid": "codex-1", "public_key": PUBLIC}]},
            "claude-code": {"sources": ["note"], "keys": [{"kid": "cc-1", "public_key": OTHER_PUBLIC}]}}}))
        self.env = {keys.FILE: str(self.file), "MINIMOI_CALLER_KEY_CODEX": "codex-1:" + PRIVATE}
        no_keychain = mock.patch.object(keys, "_keychain", lambda caller: None)     # never the real one in a test
        no_keychain.start()
        self.addCleanup(no_keychain.stop)

    def add(self, *more, by="codex", env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env if env is None else env), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            if env == {}:
                os.environ.pop(keys.FILE, None)
            code = mc_notes.main(["--root", str(self.root), "--json", "add", "--by", by, "--text", "Pinned.", *more])
        self.assertEqual(code, 0)
        return json.loads(out.getvalue()), err.getvalue()

    def test_a_note_carries_its_writers_seal_and_the_chain_still_holds(self):
        note, said = self.add("--topic", "staging", "--ref", "PR 1")
        known = keys.registry(self.env)
        self.assertEqual(said, "")
        self.assertEqual(check(known, items.note(note, "home"), note["seal"]).state, "verified")
        self.assertTrue(register.verify(str(self.root))["ok"])
        for field, other in (("text", "Moved."), ("said_by", "codex"), ("topic", "production"), ("ref", ""), ("by", "claude-code"),
                             ("for", "act"), ("replaces", ["n-20261112T150000Z-1a2b3c"])):
            with self.subTest(field):
                changed = items.note({**note, field: other}, "home")
                self.assertEqual(check(known, changed, note["seal"]).reason, "bad_signature")

    def test_without_a_key_file_nothing_changes(self):
        note, said = self.add(env={})
        self.assertEqual(("seal" in note, said), (False, ""))

    def test_a_missing_or_wrong_key_never_costs_the_note_and_says_so(self):
        for env in ({**self.env, "MINIMOI_CALLER_KEY_CODEX": ""}, {**self.env, "MINIMOI_CALLER_KEY_CODEX": "old-1:" + PRIVATE},
                    {keys.FILE: str(self.file) + ".absent"}):
            with self.subTest(env=sorted(env)):
                note, said = self.add(env=env)
                self.assertNotIn("seal", note)
                self.assertTrue(said.startswith("not signed: "))
                self.assertNotIn(PRIVATE, said)

    def test_a_session_cannot_sign_as_another_with_the_shared_keychain(self):
        """The Keychain holds every writer's key; a session gets only the one it is set up as, whatever --by says."""
        env, held = {keys.FILE: str(self.file)}, {"codex": "codex-1:" + PRIVATE, "claude-code": "cc-1:" + OTHER_PRIVATE}
        for mine, ok in (("codex", True), ("claude-code", False), (None, False)):
            sign, why = keys.signer("codex", {**env, **({"MINIMOI_CALLER": mine} if mine else {})}, keychain=held.get)
            self.assertEqual((sign is not None, why), (ok, "" if ok else "this session is not set up as codex"))


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Received(PostgresFixture, Written):
    migrations = ("core/occurrences/sql/001_occurrences.sql", "core/occurrences/sql/002_callers.sql")

    def setUp(self):
        super().setUp()
        self.sql("TRUNCATE guild.occurrences, guild.occurrence_callers, guild.intake_refused RESTART IDENTITY CASCADE")
        self.record = Occurrences(self.connect)

    def sql(self, text):
        with self.guard.cursor() as cur:
            cur.execute(text)
            rows = cur.fetchall() if cur.description else None
        self.guard.commit()
        return rows

    def take(self, env=None):
        return self.record.ingest_notes(register.all_notes(str(self.root)), judge=told.note_judge(self.record, self.env if env is None else env))

    def test_a_forged_author_is_refused_and_a_real_one_is_verified(self):
        real, _ = self.add()
        forged, _ = self.add(env={keys.FILE: str(self.file), "MINIMOI_CALLER_KEY_CODEX": ""})           # says codex, no seal
        claimed, _ = self.add(by="claude-code")                                                         # not required yet
        self.assertEqual((self.take(), self.take()), (2, 0))
        self.assertEqual(self.sql("SELECT o.source_id, c.state, c.caller FROM guild.occurrences o "
                                  "JOIN guild.occurrence_callers c USING (no) ORDER BY o.no"),
                         sorted([(real["id"], "verified", "codex"), (claimed["id"], "claimed", "")],
                                key=lambda r: [n["id"] for n in register.all_notes(str(self.root))].index(r[0])))
        self.assertEqual(self.sql("SELECT source, source_id, reason, times FROM guild.intake_refused"),
                         [("note", forged["id"], "seal_missing", 2)])

    def test_with_no_key_file_the_record_is_as_before(self):
        self.add()
        self.assertEqual(self.take(env={}), 1)
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_callers")[0][0], 0)

    def test_an_unusable_key_file_or_missing_migration_takes_nothing_in(self):
        self.add()
        with self.assertRaises(ValueError):
            self.take(env={keys.FILE: "/nowhere/keys.json"})
        self.sql("ALTER TABLE guild.intake_refused RENAME TO intake_refused_away")
        try:
            with self.assertRaises(RuntimeError):
                self.take()
        finally:
            self.sql("ALTER TABLE guild.intake_refused_away RENAME TO intake_refused")
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrences")[0][0], 0)

    def test_the_migration_runs_twice(self):
        self.sql((ROOT / self.migrations[1]).read_text())
        self.assertTrue(self.record.callers_ready())


if __name__ == "__main__":
    unittest.main()
