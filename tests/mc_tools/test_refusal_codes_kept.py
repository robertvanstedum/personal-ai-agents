"""Chain break 72: a refusal keeps its own code in the record, the room note and the platform note (no database)."""
import contextlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.mc_tools import catalogue, refusals
from core.mc_tools.github import bad_arguments
from core.mc_tools.service import REFUSED_WORDS


class _Cursor:
    def __init__(self, store, rows=(), tool="unknown", done_later=False):
        self.store, self.rows, self.tool, self.done_later = store, list(rows), tool, done_later

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params):
        if sql.lstrip().startswith("INSERT"):
            self.store.append(params)

    def fetchone(self):
        return ("11111111-1111-1111-1111-111111111111",)

    def fetchall(self):
        return [(self.tool, code, self.done_later) for code in self.rows]


class _Conn:
    def __init__(self, rows=(), tool="unknown", done_later=False):
        self.inserted, self.rows, self.tool, self.done_later = [], rows, tool, done_later

    def cursor(self):
        return _Cursor(self.inserted, self.rows, self.tool, self.done_later)


class RefusalCodesKept(unittest.TestCase):
    def record(self, answer):
        conn, shown = _Conn(), []

        @contextlib.contextmanager
        def tx():
            yield conn

        service = SimpleNamespace(_tx=tx, allowed_agents=("mc-chat",), principal="owner", environment="dev",
                                  show=object(), _show=lambda conv, key, text, owner_turn: shown.append(text))
        live = SimpleNamespace(ledger_id=7, generation=1, conversation_id="conv", note_request_id="note")
        with patch.object(refusals.binding, "resolve", return_value=live):
            refusals.record(service, "minimoi_github_issues", answer, run_id=None, tool_call_id=None)
        return conn.inserted[0][4], shown[0]

    def test_tool_own_code_is_kept_with_fixed_words(self):
        code, note = self.record({"status": "refused", "code": "not_found", "message": "provider text kept out"})
        self.assertEqual(code, "not_found")
        self.assertIn("(reference: not_found)", note)
        self.assertIn(refusals.OWNER_WORDS["not_found"], note)
        self.assertNotIn("provider text", note)

    def test_the_owner_reads_words_first_and_the_code_only_as_a_reference(self):
        for code in ("vault_timeout", "register_writer_domain_changed", "register_card_bound", "some_new_code"):
            _, note = self.record({"status": "refused", "code": code})
            self.assertIn(refusals.owner_words(code), note)
            self.assertTrue(note.endswith(f"(reference: {code})"), note)
            self.assertNotIn("refused (", note)
        self.assertEqual(refusals.owner_words("register_card_bound"), refusals.OWNER_WORDS["register_refused"])
        self.assertEqual(refusals.owner_words("some_new_code"), refusals.UNWORDED)
        for unsure in ("update_not_verified", "artifact_readback_mismatch", "register_prior_publication_uncertain"):
            self.assertEqual(refusals.owner_words(unsure), refusals.NOT_CONFIRMED)
        # A read that stopped before reading anything is not an unconfirmed write.
        self.assertNotEqual(refusals.owner_words("recall_floor_mismatch"), refusals.NOT_CONFIRMED)
        for code in REFUSED_WORDS:
            words = refusals.owner_words(code)
            for asked_of_mc in ("tell Robert", "Tell Robert", "Answer from", "do not infer", "Say "):
                self.assertNotIn(asked_of_mc, words, code)

    def test_worded_code_keeps_its_words(self):
        code, note = self.record({"status": "refused", "code": "tool_unknown"})
        self.assertEqual(code, "tool_unknown")
        self.assertIn(refusals.owner_words("tool_unknown"), note)

    def test_odd_code_falls_back(self):
        for odd in (None, 12, "Not Valid!", "x" * 65, ""):
            code, note = self.record({"status": "refused", "code": odd})
            self.assertEqual(code, "tool_refused")
            self.assertIn(refusals.owner_words("tool_refused"), note)

    def test_platform_note_names_every_kept_code(self):
        conn = _Conn(rows=["not_found", "tool_unknown", "not_found", "Bad Code"])
        lines = refusals.for_turn(conn, principal="owner", environment="dev", ledger_id=7, generation=1,
                                  conversation_id="conv", note_id="note")
        self.assertEqual(len(lines), 2)
        self.assertIn("(not_found): " + refusals.OTHER_WORDS, lines[0])
        self.assertIn("(tool_unknown): " + REFUSED_WORDS["tool_unknown"], lines[1])


class TheRefusalSaysWhichCall(unittest.TestCase):
    """The owner and Master Craftsman learn the tool and, for bad arguments, which argument: names only (11 Dec)."""

    def problems(self, name, arguments):
        with self.assertRaises(catalogue.ArgumentsRefused) as caught:
            catalogue.validate(name, arguments)
        return caught.exception.problems

    def test_the_argument_at_fault_is_named_never_its_value(self):
        self.assertEqual(self.problems("minimoi_github_issues", {"hours": 9999}), {"invalid": ["hours"]})
        self.assertEqual(self.problems("minimoi_github_issues", {"view": "secret words"}), {"unknown": ["view"]})
        self.assertEqual(self.problems("minimoi_build_log_item", {}), {"missing": ["number"]})
        for made_up in ("ghp_AbC123secret", "correcthorsebattery"):          # a value sent as a name stays unsaid
            odd = self.problems("minimoi_github_issues", {made_up: 1})
            self.assertEqual(odd, {"unknown": [catalogue.ODD_NAME]})
        self.assertEqual(bad_arguments({"operation": "window", "query": "x", "view": 1}),
                         {"unknown": ["query", "view"]})
        self.assertEqual(bad_arguments({"operation": "issue"}), {"missing": ["number"]})

    def test_the_owner_line_names_the_tool_and_the_argument(self):
        line = refusals.owner_line("tool_argument_invalid", "minimoi_github_issues", {"invalid": ["hours"]})
        self.assertIn("did not go through: Read GitHub issues.", line)
        self.assertIn("Arguments at fault: hours (value not accepted).", line)
        self.assertTrue(line.endswith("(reference: tool_argument_invalid)"), line)
        self.assertIn("did not go through. ", refusals.owner_line("not_found", "unknown"))

    def test_the_note_to_master_craftsman_names_the_tool(self):
        conn = _Conn(rows=["unreadable"], tool="minimoi_github_issues")
        lines = refusals.for_turn(conn, principal="owner", environment="dev", ledger_id=7, generation=1,
                                  conversation_id="conv", note_id="note")
        self.assertIn("(minimoi_github_issues, unreadable)", lines[0])

    def test_a_refused_save_that_was_then_done_is_not_told_as_a_failed_save(self):
        turn = dict(principal="owner", environment="dev", ledger_id=7, generation=1, conversation_id="conv", note_id="note")
        rows = dict(rows=["artifact_id_unknown"], tool="minimoi_work_save")
        failed = refusals.for_turn(_Conn(**rows), **turn)[0]
        recovered = refusals.for_turn(_Conn(**rows, done_later=True), **turn)[0]
        self.assertIn("that attempt saved nothing", failed)
        self.assertNotIn("was done", failed)
        self.assertEqual(recovered, failed + " A later request with the same tool in this reply was done.")

    def test_a_refused_save_has_words_for_the_owner(self):
        for code in ("artifact_id_unknown", "artifact_id_missing", "artifact_revision_conflict"):
            self.assertIn("saved nothing", refusals.owner_line(code, "minimoi_work_save"))


if __name__ == "__main__":
    unittest.main()


class TaskServiceRefusalCode(unittest.TestCase):
    """The answer's code is the task service's code; its detail (a scope word or contract text) stays in data."""

    def test_detail_is_not_the_code(self):
        from core.mc_tools import tasks_adapter

        class Seat:
            def submit(self, cmd):
                return {"outcome": "refused", "code": "not_authorized", "detail": "scope"}

        class Effect:
            def finish(self, conn, kind, outcome, *, verified):
                self.outcome = outcome
                return {"receipt_id": "r-1"}

        effect = Effect()

        @contextlib.contextmanager
        def tx():
            yield object()

        host = SimpleNamespace(_tx=tx, _bind_again=lambda conn, caller, b: b, principal="owner", environment="dev",
                               worker="mc-tools")
        adapter = tasks_adapter.TasksAdapter.__new__(tasks_adapter.TasksAdapter)
        adapter.client = Seat()
        with patch.object(tasks_adapter.effects, "request", return_value={}), \
             patch.object(tasks_adapter.effects, "receipt_exists", return_value=False), \
             patch.object(tasks_adapter.effects, "begin_standing_effect", return_value=effect):
            out = adapter._effect(host, None, SimpleNamespace(), "task.update", {}, "op-1",
                                  [lambda: {"kind": "x"}], lambda: True, "done")
        self.assertEqual((out["status"], out["code"]), ("refused", "not_authorized"))
        self.assertEqual(out["data"]["code"], "scope")
        self.assertEqual(effect.outcome["code"], "scope")      # the evidence record keeps what it kept before
