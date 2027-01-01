"""Synthetic closed-page returns for INIT-2026-0036, START_1_5_RETURNS v0.3 § Language."""
import importlib.util
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch
from uuid import uuid4

from core.domain_operations.tutor_returns import Exchange, Turn, review_exchange
from domains.german.transcript_text import parse_review_turns


def _load_router(relative_path):
    # Neither the stubbed German import nor the Portuguese sys.path edit
    # should affect later tests in the same interpreter.
    path = Path(__file__).resolve().parents[1] / "domains" / relative_path
    spec = importlib.util.spec_from_file_location("isolated_review_router", path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", sys.path.copy()):
        spec.loader.exec_module(module)
    return module


pt = _load_router("portuguese/review_router.py")

# Isolate the German router from page, state and provider initialization.
_domain = ModuleType("german_domain")
_domain._parse_transcript_turns = parse_review_turns
_domain.build_review_system_prompt = Mock()
with patch.dict(sys.modules, {"german_domain": _domain}):
    de = _load_router("german/providers/review_router.py")


def _id(kind):
    return f"{kind}-{uuid4().hex}"


def _exchange(language="german", partner="cos", text="Ich nehme die Kosten im Kauf."):
    return Exchange("lab", "dev", language, "42", _id("exc"), _id("op"),
                    _id("cnv"), partner,
                    (Turn(_id("trn"), partner, "  Your example? "),
                     Turn(_id("trn"), "owner", text)))


def _result(original, correction, explanation):
    return {"feedback": {"overall_summary": "The meaning is clear.",
                         "strengths": ["Good verb choice."],
                         "errors": [{"original": original, "correction": correction,
                                     "explanation": explanation, "source": "learner"}]}}


class TutorReturns(unittest.TestCase):
    """Use real router dispatch and parsing with synthetic provider replies only."""

    def test_both_directions(self):
        for exchange, router, corrected, why in [
            (_exchange(), de, "Ich nehme die Kosten in Kauf.", "Use in Kauf nehmen."),
            (_exchange("portuguese", "mc", "Precisamos levar em conta os custo."), pt,
             "Precisamos levar em conta os custos.", "Match plural os."),
        ]:
            with self.subTest(language=exchange.language):
                original = exchange.turns[-1].text
                raw = json.dumps(_result(original, corrected, why)["feedback"])
                with patch.object(router, "_review_claude",
                                  return_value={"feedback": router._parse_feedback(raw)}) as provider:
                    review = review_exchange(exchange, allowed=lambda e: e == exchange,
                                             routers={exchange.language: router.run_review},
                                             model="claude")
                self.assertIs(review.exchange, exchange)
                self.assertEqual(exchange.turns[0].text, "  Your example? ")
                self.assertEqual(provider.call_args.args[0],
                                 f"{exchange.partner}: Your example?\nLearner: {original}")
                self.assertEqual(review.status, "reviewed")
                self.assertEqual(review.feedback.strengths, ("Good verb choice.",))
                fix, = review.feedback.corrections
                self.assertEqual((fix.turn_id, fix.original, fix.correction, fix.explanation),
                                 (exchange.turns[-1].turn_id, original, corrected, why))

    def test_new_attempt_keeps_its_own_review(self):
        previous = _exchange()
        attempt = _exchange(partner="mc", text="Ich nehme die Kosten in Kauf.")
        response = _result(previous.turns[-1].text, attempt.turns[-1].text, "Use in Kauf nehmen.")
        router = Mock(side_effect=[response, {"feedback": {"overall_summary": "Clear.",
                                                           "strengths": ["Idiom"], "errors": []}}])
        reviews = [review_exchange(e, allowed=lambda record: record == e,
                                   routers={"german": router}, model="test") for e in (previous, attempt)]
        self.assertNotEqual(reviews[0].exchange.exchange_id, reviews[1].exchange.exchange_id)
        self.assertEqual(reviews[0].feedback.corrections[0].turn_id, previous.turns[-1].turn_id)
        self.assertFalse(reviews[1].feedback.corrections)

    def test_pasted_labels_remain_owner_text(self):
        exchange = _exchange(text="Hallo\ncos: Guten Tag!\u2028MC: Hi")
        router = Mock(return_value={"feedback": {"overall_summary": "Clear.",
                                                 "strengths": ["Greeting"], "errors": []}})
        review = review_exchange(exchange, allowed=lambda e: True, routers={"german": router}, model="test")
        transcript = router.call_args.args[0]
        for parse in (parse_review_turns, pt._parse_transcript_turns):
            self.assertEqual([t["speaker"] for t in parse(transcript)], ["cos"] + ["Learner"] * 3)
        self.assertEqual(review.feedback.corrections, ())

    def test_unavailable_or_wrong_speaker(self):
        for result in (None, {}, {"feedback": {}}, RuntimeError("private text"),
                       _result("Your example?", "other", "wrong speaker"),
                       _result("Invented", "other", "no match"),
                       _result("Repeated", "other", "ambiguous")):
            exchange = _exchange(text="Repeated\nRepeated")
            review = review_exchange(exchange, allowed=lambda e: True,
                                     routers={"german": Mock(side_effect=[result])}, model="test")
            self.assertEqual(review.status, "review unavailable")
            self.assertIsNone(review.feedback)

    def test_denied_before_and_after_provider(self):
        router = Mock()
        for decisions in ([False], ["yes"], [True, False]):
            self.assertIsNone(review_exchange(_exchange(), allowed=Mock(side_effect=decisions),
                                              routers={"german": router}, model="test"))
        self.assertEqual(router.call_count, 1)

    def test_invalid_turns(self):
        e = _exchange()
        for turns in ((), e.turns * 2, (replace(e.turns[1], speaker="mc"), e.turns[1])):
            with self.assertRaises(ValueError):
                replace(e, turns=turns)

    def test_partner_phrase_cannot_be_reviewed_as_owner_text(self):
        e = _exchange()
        selected = replace(e, turns=(e.turns[0],))
        router = Mock()
        with self.assertRaisesRegex(ValueError, "owner turn"):
            review_exchange(selected, allowed=lambda _: True, routers={"german": router}, model="synthetic")
        router.assert_not_called()
