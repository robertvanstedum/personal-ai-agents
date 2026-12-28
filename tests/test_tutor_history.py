"""Disposable tutor transactions for INIT-2026-0036 Language and INIT-2026-0037 §1a."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock
from uuid import uuid4

from core.domain_operations.tutor_history import (
    Conversation, Record, Request, later_question, recover_or_create, requested_review, resolve_exchange,
)
from core.domain_operations.tutor_returns import QUESTIONS, Correction, Turn, TutorFeedback


def _id(kind):
    return f"{kind}-{uuid4().hex}"


def _decode(raw):
    data = json.loads(raw)
    request = data.pop("request")
    request["origin"] = Conversation(**request["origin"])
    request["turns"] = tuple(Turn(**t) for t in request["turns"])
    if data["feedback"]:
        f = data["feedback"]
        data["feedback"] = TutorFeedback(f["summary"], tuple(f["strengths"]),
                                         tuple(Correction(**c) for c in f["corrections"]))
    return Record(request=Request(**request), **data)


def _submit(path, request, build=None):
    # One temporary file per synthetic tutor and principal. Reopening on
    # every call rules out accidental recovery from in-process state.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS exchanges (op TEXT PRIMARY KEY, data TEXT)")
        row = db.execute("SELECT data FROM exchanges WHERE op=?", (request.operation_id,)).fetchone()
        prior = _decode(row[0]) if row else None
        stamp = "2026-01-01T00:00:00Z"
        if build is None:
            record = recover_or_create(request, prior, make_id=lambda: _id("exc"), saved_at=stamp)
        else:
            record = build(request, prior, saved_at=stamp)
        if not row:
            db.execute("INSERT INTO exchanges VALUES (?, ?)",
                       (request.operation_id, json.dumps(asdict(record))))
        return record, not row


def _records(path):
    with closing(sqlite3.connect(path)) as db:
        return [_decode(row[0]) for row in db.execute("SELECT data FROM exchanges")]


class TutorHistory(unittest.TestCase):
    """Trusted conversation fixtures simulate separate partner sessions and permissions."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "tutor.db"
        self.first = Conversation("lab", "dev", "synthetic", "cos", _id("cnv"))
        self.other = replace(self.first, partner="mc", conversation_id=_id("cnv"))
        self.req = Request(self.first, "german", "42", _id("itm"), _id("op"), _id("trn"),
                           (Turn(_id("trn"), "owner", "Ich nehme die Kosten im Kauf."),),
                           "delivery", "in Kauf nehmen", "Trade-offs", review_requested=True)
        self.allowed = Mock(return_value=True)

    def _finish(self, pending, completed):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute("UPDATE exchanges SET data=? WHERE op=? AND data=?",
                              (json.dumps(asdict(completed)), pending.request.operation_id,
                               json.dumps(asdict(pending)))).rowcount == 1

    def _ask(self, caller, request, questions=QUESTIONS):
        return later_question(caller, _records(self.path), language=request.language,
                              topic=request.topic, questions=questions, allowed=self.allowed)

    def test_lost_reply_and_new_conversation(self):
        for req, later, correction in [
            (self.req, self.other, "Ich nehme die Kosten in Kauf."),
            (replace(self.req, origin=self.other, language="portuguese", topic="supplier",
                     target="custos", turns=(Turn(_id("trn"), "owner",
                                                  "Precisamos levar em conta os custo."),)),
             self.first, "Precisamos levar em conta os custos."),
        ]:
            with self.subTest(language=req.language):
                self.path = self.path.with_name(req.language + ".db")
                record, created = _submit(self.path, req)
                self.assertTrue(created)
                router = Mock(return_value={"feedback": {
                    "overall_summary": "Clear.", "strengths": ["Good verb."],
                    "errors": [{"original": req.turns[0].text, "correction": correction,
                                "explanation": "Check the ending."}]}})
                result = requested_review(req.origin, record, created=created, finish=self._finish,
                                          allowed=self.allowed,
                                          routers={req.language: router}, model="synthetic")
                self.assertEqual(result.feedback.corrections[0].correction, correction)
                self.assertEqual(result.exchange.exchange_id, record.exchange_id)
                retry, created = _submit(self.path, req)
                self.assertFalse(created)
                self.assertEqual(retry.reference, record.reference)
                self.assertEqual(_records(self.path), [retry])
                replay = requested_review(req.origin, retry, created=created, finish=self._finish,
                                          allowed=self.allowed, routers={req.language: router}, model="synthetic")
                self.assertEqual(replay, result)
                self.assertFalse(self._finish(record, retry))
                self.assertIsNone(requested_review(req.origin, retry, created=False, finish=self._finish,
                                                   allowed=lambda *_: False, routers={}, model="synthetic"))
                self.assertIsNone(self._ask(req.origin, req))
                self.assertEqual(self._ask(later, req), QUESTIONS[req.language, req.topic])
                self.assertIsNone(requested_review(later, retry, created=False, finish=self._finish,
                                                   allowed=self.allowed,
                                                   routers={req.language: router}, model="synthetic"))
                router.assert_called_once()

    def test_retry_in_fresh_interpreter(self):
        record, _ = _submit(self.path, self.req)
        script = """
import sys
sys.path.insert(0, 'tests')
from test_tutor_history import _records, _submit
original, = _records(sys.argv[1])
recovered, created = _submit(sys.argv[1], original.request)
if created or recovered.exchange_id != sys.argv[2]:
    raise RuntimeError('different exchange after restart')
"""
        subprocess.run([sys.executable, "-B", "-c", script, str(self.path), record.exchange_id],
                       cwd=Path(__file__).resolve().parents[1], check=True)

    def test_pending_retry_and_failed_completion(self):
        record, _ = _submit(self.path, self.req)
        router = Mock(side_effect=RuntimeError("provider failed"))
        def run(created, finish):
            return requested_review(self.first, record, created=created, finish=finish,
                                    allowed=self.allowed, routers={"german": router}, model="test")
        self.assertEqual(run(False, self._finish), "review pending")
        self.allowed.return_value = False
        self.assertIsNone(run(False, self._finish))
        self.allowed.return_value = True
        router.assert_not_called()
        self.assertIsNone(run(True, lambda *_: False))
        self.assertFalse(_records(self.path)[0].review_finished)

    def test_failed_provider_is_not_retried_as_a_new_review(self):
        router = Mock(side_effect=RuntimeError("provider failed"))
        for attempt in range(2):
            record, created = _submit(self.path, self.req)
            result = requested_review(self.first, record, created=created, finish=self._finish,
                                      allowed=self.allowed, routers={"german": router}, model="test")
            self.assertEqual(result.status, "review unavailable")
            self.assertIsNone(result.feedback)
        router.assert_called_once()

    def test_concurrent_delivery(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda _: _submit(self.path, self.req), range(8)))
        self.assertEqual(sum(created for _, created in outcomes), 1)
        self.assertEqual(len({record.reference for record, _ in outcomes}), 1)

    def test_changed_intent(self):
        original, _ = _submit(self.path, self.req)
        for changes in (dict(reason="different"), dict(review_requested=False),
                        dict(requesting_turn=_id("trn")), dict(origin=self.other),
                        dict(target="other"), dict(work_id=_id("work"))):
            with self.assertRaisesRegex(ValueError, "conflicts"):
                _submit(self.path, replace(self.req, **changes))
        self.assertEqual(_records(self.path), [original])

    def test_exact_return_and_withdrawal(self):
        first, _ = _submit(self.path, self.req)
        second, _ = _submit(self.path, replace(self.req, operation_id=_id("op"), reason=None,
                                                requesting_turn=_id("trn"), review_requested=False))
        self.assertNotEqual(first.reference, second.reference)
        self.assertEqual(first.request.item_id, second.request.item_id)
        router = Mock()
        self.assertIsNone(requested_review(self.first, second, created=True, finish=self._finish,
                                           allowed=self.allowed,
                                           routers={"german": router}, model="synthetic"))
        router.assert_not_called()
        self.assertEqual(resolve_exchange(self.other, first.reference, _records(self.path),
                                          allowed=self.allowed), first)
        self.assertIsNone(resolve_exchange(self.other, first.reference, [second], allowed=self.allowed))
        self.allowed.return_value = False
        self.assertIsNone(resolve_exchange(self.other, first.reference, [first], allowed=self.allowed))
        self.assertIsNone(self._ask(self.other, self.req))

    def test_fresh_access_and_scope(self):
        record, _ = _submit(self.path, self.req)
        for changes in (dict(installation="elsewhere"), dict(environment="staging"), dict(principal="other")):
            caller = replace(self.other, **changes)
            self.assertIsNone(self._ask(caller, self.req))
            self.assertIsNone(resolve_exchange(caller, record.reference, [record], allowed=self.allowed))
        self.allowed.assert_not_called()
        self.allowed.side_effect = [True, False]
        self.assertIsNone(self._ask(self.other, self.req))

    def test_question_suppression(self):
        req = replace(self.req, topic="meeting", target="verschieben")
        _submit(self.path, req)
        self.assertEqual(self._ask(self.other, req), QUESTIONS["german", "meeting"])
        self.assertIsNone(self._ask(self.other, req, {("german", "meeting"): "Termin VERSCHIEBEN?"}))
        self.assertIsNone(self._ask(self.other, self.req))
        _submit(self.path, replace(req, operation_id=_id("op"), item_id=_id("itm"), target="absagen"))
        self.assertIsNone(self._ask(self.other, req))

    def test_save_only_keeps_supplied_words_without_a_practice_plan(self):
        supplied = Turn(_id("trn"), "cos", "Ich nehme die Kosten in Kauf.")
        req = Request(self.first, "german", "42", _id("itm"), _id("op"),
                      _id("trn"), (supplied,))
        record, _ = _submit(self.path, req)
        returned = resolve_exchange(self.other, record.reference, _records(self.path), allowed=self.allowed)
        self.assertEqual(returned.request.turns, (supplied,))
        self.assertIsNone(self._ask(self.other, self.req))
        with self.assertRaisesRegex(ValueError, "owner turn"):
            replace(req, review_requested=True)

    def test_review_without_a_practice_plan(self):
        req = replace(self.req, topic=None, target=None)
        record, created = _submit(self.path, req)
        router = Mock(return_value={"feedback": {"overall_summary": "Clear.", "strengths": ["Verb"],
                                                 "errors": []}})
        result = requested_review(self.first, record, created=created, finish=self._finish,
                                  allowed=self.allowed, routers={"german": router}, model="test")
        self.assertEqual(result.status, "reviewed")
        self.assertIsNone(self._ask(self.other, self.req))
