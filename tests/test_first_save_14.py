"""Closed-page synthetic first saves across INIT-2026-0037 §1a and INIT-2026-0036 returns."""
from dataclasses import asdict, replace
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock
from uuid import uuid4

if find_spec("core.platform_ids") is None:
    raise unittest.SkipTest("Requires the separate 1.4 names and ID build")

from core import names, platform_ids as ids
from core.domain_operations.curator_returns import Source, Save, assemble_evidence
from core.domain_operations.first_save import SaveRequest, SavedItem, curator_record, tutor_record
from core.domain_operations.return_context import Conversation
from core.domain_operations.tutor_history import Request, later_question, resolve_exchange
from core.domain_operations.tutor_returns import QUESTIONS, Turn
from test_tutor_history import _records, _submit


def _operation():
    return "op-" + uuid4().hex


def _conversation(seat):
    # Only use names from the registry. These are synthetic objects, never credentials.
    return Conversation(names.check_installation_settings(seats_installation="staging",
                                                         work_threads="staging"),
                        "staging", names.principal(), seat, ids.make("cnv"))


def _reload(raw):
    data = json.loads(raw)
    save = data.pop("save")
    save["source"] = Source(**save["source"])
    return SavedItem(save=Save(**save), origin=Conversation(**data.pop("origin")), **data)


class FirstSave(unittest.TestCase):
    """Run with 1.4's unmodified names and maker. Operation IDs remain caller-owned."""

    def setUp(self):
        self.mc, self.cos = _conversation("mc"), _conversation("cos")
        self.source = Source(self.mc.installation, self.mc.environment, ids.make("lib"),
                             "sample-article", "https://example.test/comparison")
        self.save = SaveRequest(self.mc, self.source, _operation(), ids.make("trn"),
                                "I think the price comparison leaves out training costs.")
        self.request = Request(self.cos, "german", "42", ids.make("itm"), _operation(), ids.make("trn"),
                               (Turn(ids.make("trn"), "owner", "Ich nehme die Kosten im Kauf."),),
                               "delivery", "in Kauf nehmen", review_requested=True)
        self.stamp = "2026-01-01T12:00:00Z"

    def test_two_reasons_after_lost_reply(self):
        # Serialized fixture only. No Curator lookup or partner access is installed.
        rows = {}
        def submit(req):
            prior = _reload(rows[req.operation_id]) if req.operation_id in rows else None
            item = curator_record(req, prior, saved_at=self.stamp)
            rows[req.operation_id] = json.dumps(asdict(item))
            return item.reference

        original = submit(self.save)
        self.assertEqual(submit(self.save), original)
        self.assertEqual(len(rows), 1)
        other = replace(self.save, operation_id=_operation(), turn_id=ids.make("trn"),
                        origin=self.cos, reason="An example of German business writing.")
        second = submit(other)
        self.assertNotEqual(original, second)
        self.assertEqual(ids.parse(original.platform_id, original.kind).kind, "sav")
        items = [_reload(raw) for raw in rows.values()]
        fresh = _conversation("cos")
        permitted = {fresh.conversation_id}
        def ask():
            return assemble_evidence(self.source, saves=tuple(i.save for i in items),
                                     rows=({"article_id": self.source.article_id, "url": self.source.url,
                                            "your_words": "Consider setup costs separately."},),
                                     findings=(), allowed=lambda _: fresh.conversation_id in permitted)
        result = ask()
        self.assertEqual([(s.turn_id, s.reason) for s in result.saves],
                         [(r.turn_id, r.reason) for r in (self.save, other)])
        self.assertEqual({s.source.source_id for s in result.saves}, {self.source.source_id})
        self.assertEqual([i.origin.partner for i in items], ["mc", "cos"])
        self.assertEqual(result.comments[0].text, "Consider setup costs separately.")
        self.assertFalse(result.findings)
        permitted.clear()
        self.assertIsNone(ask())
        with self.assertRaises(ValueError):
            submit(replace(self.save, reason=other.reason))
        self.assertEqual(len(rows), 2)

    def test_domain_recovery_for_both_tutors(self):
        portuguese = replace(self.request, origin=self.mc, language="portuguese", topic="supplier",
                             item_id=ids.make("itm"), operation_id=_operation(), target="custos",
                             turns=(Turn(ids.make("trn"), "owner", "Precisamos levar em conta os custo."),))
        for req, later in ((self.request, self.mc), (portuguese, self.cos)):
            with self.subTest(language=req.language), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "fixture.db"
                record, created = _submit(path, req, tutor_record)
                self.assertTrue(created)
                self.assertEqual(ids.parse(record.exchange_id, record.reference.kind).kind, "exc")
                self.assertEqual(_submit(path, req, tutor_record), (record, False))
                again = replace(req, operation_id=_operation(), requesting_turn=ids.make("trn"),
                                turns=(replace(req.turns[0], turn_id=ids.make("trn")),))
                second, _ = _submit(path, again, tutor_record)
                self.assertNotEqual(record.reference, second.reference)
                self.assertEqual(record.request.item_id, second.request.item_id)
                allowed = Mock(return_value=True)
                question = later_question(later, _records(path), language=req.language,
                                          topic=req.topic, questions=QUESTIONS, allowed=allowed)
                self.assertEqual(question, QUESTIONS[req.language, req.topic])
                self.assertEqual(resolve_exchange(later, record.reference, _records(path),
                                                  allowed=allowed), record)
                allowed.return_value = False
                self.assertIsNone(resolve_exchange(later, record.reference, _records(path), allowed=allowed))

    def test_partner_restarts_with_its_own_request_after_lost_reply(self):
        # The partner retains only its outbound request. Recovery must not
        # require the returned exchange ID or access to the tutor's transcript.
        with tempfile.TemporaryDirectory() as tmp:
            outbound = Path(tmp) / "outbound.json"
            database = Path(tmp) / "german.db"
            outbound.write_text(json.dumps(asdict(self.request)))
            original, _ = _submit(database, self.request, tutor_record)
            script = """
import json, sys
sys.path.insert(0, 'tests')
from test_first_save_14 import Conversation, Request, Turn, _submit, tutor_record
with open(sys.argv[1]) as source:
    request = json.load(source)
request["origin"] = Conversation(**request["origin"])
request["turns"] = tuple(Turn(**turn) for turn in request["turns"])
record, created = _submit(sys.argv[2], Request(**request), tutor_record)
if created:
    raise RuntimeError("retry created another exchange")
print(record.reference.platform_id)
"""
            reply = subprocess.run([sys.executable, "-B", "-c", script, str(outbound), str(database)],
                                   cwd=Path(__file__).resolve().parents[1], check=True,
                                   capture_output=True, text=True)
            self.assertEqual(reply.stdout.strip(), original.exchange_id)
            self.assertEqual(_records(database), [original])

    def test_refuse_kind_confusion_short_thread_and_scope_mismatch(self):
        for req in (replace(self.request, item_id=ids.make("exc")),
                    replace(self.request, requesting_turn=ids.make("cnv")),
                    replace(self.request, work_id="T-12345678"),
                    replace(self.request, turns=(replace(self.request.turns[0], turn_id=ids.make("itm")),)),
                    replace(self.request, origin=replace(self.cos, principal="owner"))):
            with self.assertRaises(ValueError):
                tutor_record(req, None, saved_at=self.stamp)
        for source in (replace(self.source, environment="dev"), replace(self.source, source_id=ids.make("sav"))):
            with self.assertRaises(ValueError):
                curator_record(replace(self.save, source=source), None, saved_at=self.stamp)
        work = ids.show_thread(uuid4())
        item = curator_record(replace(self.save, work_id=work), None, saved_at=self.stamp)
        self.assertEqual(item.save.work_id, work)
