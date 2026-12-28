"""Synthetic evidence only for INIT-2026-0036, START_1_5_RETURNS v0.3 § Curator."""
from dataclasses import replace
import unittest
from uuid import uuid4

from core.domain_operations.curator_returns import Comment, Finding, Save, Source, assemble_evidence


def _id(kind):
    return f"{kind}-{uuid4().hex}"


class CuratorReturns(unittest.TestCase):
    """No store or partner reads. Exercise source, occasion and visibility boundaries."""

    def setUp(self):
        self.source = Source("lab", "dev", _id("lib"), "abc12", "https://example.test/cost")
        self.row = dict(article_id="abc12", url=self.source.url, timestamp="2026-01-01",
                        your_words='{"note":"Compare setup costs separately.","other":"omit"}')
        self.saves = tuple(Save(self.source, _id("sav"), _id("op"), _id("cnv"),
                                _id("trn"), reason) for reason in
                           ("Was training omitted?", "German writing style", None))

    def test_separate_occasions_and_prior_note(self):
        other = replace(self.source, environment="staging")
        result = assemble_evidence(self.source, saves=self.saves + (replace(self.saves[0], source=other),),
                                   rows=(self.row, dict(self.row, article_id="other", your_words="omit")),
                                   findings=(), allowed=lambda record: True)
        self.assertEqual(result.saves, self.saves)
        self.assertEqual(result.comments, (Comment(self.source, "Compare setup costs separately.",
                                                   None, "2026-01-01"),))
        self.assertEqual(result.findings, ())

    def test_attribution_revocation_and_supersession(self):
        row = dict(self.row, saved_from="owner_library_intake", timestamp="2026-01-02", your_words="First year",
                   owner_intake={"comments": [{"by": "owner", "at": "2026-01-02", "text": "First year"}]})
        old = Finding(self.source, "2026-02-01", "Training omitted.", False)
        new = Finding(self.source, "2026-02-03", "Appendix includes training.", True)
        revoked = set()
        def read():
            return assemble_evidence(self.source, saves=self.saves, rows=(row,), findings=(old, new),
                                     allowed=lambda record: record not in revoked)
        note = Comment(self.source, "First year", "owner", "2026-01-02")
        self.assertEqual(read().comments, (note,))
        self.assertEqual(read().findings, (new,))
        revoked.update((note, self.saves[0], new))
        self.assertFalse(read().comments or read().findings)
        self.assertEqual(read().saves, self.saves[1:])
        revoked.add(self.source)
        self.assertIsNone(read())

    def test_preserve_distinct_page_note(self):
        row = dict(self.row, saved_from="owner_library_intake",
                   owner_intake={"comments": [{"by": "owner", "at": "2026-01-01", "text": "Other"}]})
        result = assemble_evidence(self.source, saves=(), rows=(row,), findings=(), allowed=lambda r: True)
        self.assertEqual([c.text for c in result.comments], ["Other", "Compare setup costs separately."])

    def test_ambiguous_legacy_article(self):
        with self.assertRaisesRegex(ValueError, "Which source"):
            assemble_evidence(self.source, saves=(), rows=(dict(self.row, url="https://example.test/other"),),
                              findings=(), allowed=lambda record: True)

    def test_lost_reply_then_second_reason_and_later_correction(self):
        first, second, _ = self.saves
        repeated_reason = replace(self.saves[2], reason=first.reason)
        attempts = (first, replace(first), second, repeated_reason)
        def read(findings):
            return assemble_evidence(self.source, saves=attempts, rows=(self.row,),
                                     findings=findings, allowed=lambda record: True)
        before = read(())
        self.assertEqual(before.saves, (first, second, repeated_reason))
        self.assertEqual(before.findings, ())
        old = Finding(self.source, "2026-02-01", "Training omitted.", False)
        new = Finding(self.source, "2026-02-03", "Appendix includes training.", True)
        after = read((old, new))
        self.assertEqual(after.saves, before.saves)
        self.assertEqual(after.comments, before.comments)
        self.assertEqual(after.findings, (new,))

    def test_conflicting_save_links_require_resolution(self):
        first = self.saves[0]
        for change in (dict(reason="Changed"), dict(turn_id=_id("trn")),
                       dict(operation_id=_id("op")), dict(save_id=_id("sav")),
                       dict(conversation_id="")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "save identity"):
                assemble_evidence(self.source, saves=(first, replace(first, **change)),
                                  rows=(), findings=(), allowed=lambda record: True)

    def test_hidden_or_unrelated_saves_do_not_change_visible_result(self):
        first = self.saves[0]
        hidden = replace(first, reason="Private")
        unrelated = replace(first, source=replace(self.source, installation="other"))
        result = assemble_evidence(self.source, saves=(hidden, unrelated, first),
                                   rows=(), findings=(), allowed=lambda record: record != hidden)
        self.assertEqual(result.saves, (first,))
