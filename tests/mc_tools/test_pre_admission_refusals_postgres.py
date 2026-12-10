"""Real PostgreSQL migration, rollback, idempotency and room-attribution coverage."""
import unittest
from unittest.mock import patch

from test_tool_path_postgres import Base, MIGRATIONS, DSN, OWNER, CONV, NOTE
from core.mc_tools import binding, refusals


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class RefusalsPostgres(Base, unittest.TestCase):
    migrations = (*MIGRATIONS, "core/mc_tools/sql/022_pre_admission_refusals.sql")

    def setUp(self):
        super().setUp()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("TRUNCATE guild.mc_tool_refusals")

    def reason_lines(self, **changes):
        args = dict(principal=OWNER, environment="dev", ledger_id=self.ledger_id,
                    generation=1, conversation_id=CONV, note_id=NOTE)
        args.update(changes)
        with self.connect() as conn:
            return refusals.for_turn(conn, **args)

    def test_invalid_draft_saved_once_without_admission_or_private_text(self):
        args = {"title": "x", "body": "private synthetic draft not to retain"}
        first = self.call("minimoi_issue_create", args, call_id="bad-draft")
        second = self.call("minimoi_issue_create", args, call_id="bad-draft")
        self.assertEqual(first["data"]["refusal_id"], second["data"]["refusal_id"])
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_admissions")[0], 0)
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_refusals")[0], 1)
        row = self.one("SELECT row_to_json(r)::text FROM guild.mc_tool_refusals r")[0]
        self.assertNotIn(args["body"], row)
        self.assertEqual(len(self.reason_lines()), 1)
        self.assertIn("tool_argument_invalid", self.reason_lines()[0])
        self.assertEqual(len(self.page), 1)

    def test_no_cross_turn_principal_environment_or_conversation_read(self):
        self.call("minimoi_issue_create", {"title": "x", "body": "synthetic draft"})
        for changes in ({"principal": "other"}, {"environment": "prod"}, {"generation": 2},
                        {"conversation_id": "another"}, {"note_id": "other-note"}, {"ledger_id": 999999}):
            self.assertEqual(self.reason_lines(**changes), [])

    def test_unbound_attempt_persists_without_owner_note(self):
        result = self.call("minimoi_issue_create", {"title": "x", "body": "synthetic draft"}, run=None)
        self.assertTrue(result["data"]["refusal_recorded"])
        self.assertEqual(self.one("SELECT ledger_id, claim_generation FROM guild.mc_tool_refusals"), (None, None))
        self.assertEqual(self.shown, [])
        self.assertEqual(self.reason_lines(), [])

    def test_admission_rollback_still_records_reason(self):
        def rollback(args, caller, observation):
            with self.service._tx() as conn:
                self.service._bind(conn, caller)
                raise binding.NotBound("tool_policy_changed")
        with patch.object(self.service, "_issue_create", side_effect=rollback):
            result = self.call("minimoi_issue_create", {"title": "Valid title", "body": "Synthetic draft body"})
        self.assertEqual(result["code"], "tool_policy_changed")
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_admissions")[0], 0)
        self.assertEqual(self.one("SELECT code FROM guild.mc_tool_refusals")[0], "tool_policy_changed")
        self.assertIn("tool_policy_changed", self.reason_lines()[0])

    def test_policy_refusal_is_recorded_without_admission(self):
        self.service.policy = None
        result = self.call("minimoi_issue_create", {"title": "Valid title", "body": "Synthetic draft body"})
        self.assertEqual(result["code"], "policy_unavailable")
        self.assertTrue(result["data"]["refusal_recorded"])
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_admissions")[0], 0)

    def test_migration_is_repeatable(self):
        from pathlib import Path
        sql = (Path(__file__).resolve().parents[2] / self.migrations[-1]).read_text()
        self.call("minimoi_issue_create", {"title": "x", "body": "synthetic draft"})
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(sql)
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_refusals")[0], 1)

    def test_unworded_refusal_code_is_kept_and_visible_in_room(self):
        def fail(args, caller, observation):
            raise binding.NotBound("proposal_code_unavailable")
        with patch.object(self.service, "_issue_create", side_effect=fail):
            result = self.call("minimoi_issue_create", {"title": "Valid title", "body": "Synthetic draft body"})
        self.assertTrue(result["data"]["refusal_recorded"])
        # Chain break 72: the real code is kept, with fixed words saying MC was given the reason.
        self.assertEqual(self.one("SELECT code FROM guild.mc_tool_refusals")[0], "proposal_code_unavailable")
        self.assertIn("proposal_code_unavailable", self.reason_lines()[0])
        self.assertIn("Nothing was done", self.reason_lines()[0])
