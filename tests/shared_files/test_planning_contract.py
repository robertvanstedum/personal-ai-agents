"""Adversarial contract tests for planning_sources.select.

Does not implement the selector. Does not start a server. Codex runs these.
"""

import unittest
from math import inf, nan

from core.shared_files.planning_sources import Row, Snapshot, demo, select


def _snap(source='working', version='v1', checked=1.0, rows=()):
    return Snapshot(source, version, checked, rows)


class PlanningContract(unittest.TestCase):
    def setUp(self):
        self.views = demo()

    def test_demo_exposes_all_three_source_views(self):
        self.assertEqual(set(self.views), {'working', 'branch', 'published'})
        for name, snapshot in self.views.items():
            self.assertIs(type(snapshot), Snapshot)
            self.assertEqual(snapshot.source, name)
        versions = {snapshot.version for snapshot in self.views.values()}
        self.assertEqual(len(versions), 3)
        self.assertEqual(len(self.views['branch'].rows), 35)
        self.assertEqual(len(self.views['working'].rows), 1)
        self.assertEqual(len(self.views['published'].rows), 1)

    def test_same_id_on_two_sources_keeps_each_revision(self):
        working = select(self.views['working'], 'harbor-01')
        branch = select(self.views['branch'], 'harbor-01')
        self.assertEqual(len(working), 1)
        self.assertEqual(len(branch), 1)
        self.assertEqual(working[0].id, 'harbor-01')
        self.assertEqual(branch[0].id, 'harbor-01')
        self.assertEqual(working[0].revision, '7')
        self.assertEqual(branch[0].revision, '4')
        self.assertEqual(working[0].revision, self.views['working'].rows[0].revision)
        self.assertEqual(branch[0].revision, self.views['branch'].rows[0].revision)

    def test_unpublished_newer_draft_is_not_substituted_from_branch(self):
        draft = select(self.views['working'], 'harbor-01')
        self.assertEqual(draft[0].revision, '7')
        self.assertEqual(len(draft), 1)
        self.assertTrue(all(row.id == 'harbor-01' for row in draft))

    def test_lookup_by_exact_id(self):
        rows = (
            Row('kepler-recital', 'Unrelated recital program', '1'),
            Row('zeta-only', 'No overlap with the needle', '2'),
        )
        found = select(_snap(rows=rows), 'zeta-only')
        self.assertEqual(found, (rows[1],))

    def test_lookup_by_topic_is_case_insensitive_substring(self):
        rows = (
            Row('a-01', 'Harbor initiative pier ledger', '7'),
            Row('b-02', 'Other binder', '1'),
        )
        found = select(_snap(rows=rows), 'PIER LEDGER')
        self.assertEqual(found, (rows[0],))
        self.assertEqual(select(_snap(rows=rows), 'b-02')[0].id, 'b-02')

    def test_topic_and_exact_id_on_demo_views(self):
        by_id = select(self.views['published'], 'kepler-recital')
        by_topic = select(self.views['published'], 'recital')
        self.assertEqual(by_id, self.views['published'].rows)
        self.assertEqual(by_topic, self.views['published'].rows)
        pier = select(self.views['working'], 'pier')
        self.assertEqual(tuple(row.id for row in pier), ('harbor-01',))

    def test_deterministic_ambiguity_sorted_by_id(self):
        rows = (
            Row('harbor-03', 'Harbor initiative file 03', '1'),
            Row('harbor-01', 'Harbor initiative pier ledger', '4'),
            Row('harbor-02', 'Harbor initiative file 02', '1'),
        )
        found = select(_snap(rows=rows), 'Harbor initiative')
        self.assertEqual(tuple(row.id for row in found), ('harbor-01', 'harbor-02', 'harbor-03'))
        branch_hits = select(self.views['branch'], 'Harbor initiative')
        self.assertEqual(len(branch_hits), 35)
        ids = tuple(row.id for row in branch_hits)
        self.assertEqual(ids, tuple(sorted(ids)))

    def test_duplicate_ids_raise_generic_value_error(self):
        secret_id = 'dup-token-alpha'
        secret_topic = 'classified-topic-omega'
        snapshot = _snap(rows=(
            Row(secret_id, secret_topic, '1'),
            Row(secret_id, 'second copy', '2'),
        ))
        with self.assertRaises(ValueError) as caught:
            select(snapshot, secret_id)
        self._assert_no_leak(caught.exception, secret_id, secret_topic, 'second copy')

    def test_invalid_clocks_raise_generic_value_error(self):
        row = Row('clock-row', 'clock topic', '1')
        secrets = ('clock-row', 'clock topic')
        for checked in (
            -1,
            -0.01,
            nan,
            inf,
            -inf,
            None,
            '1000',
            True,
            False,
            object(),
        ):
            with self.subTest(checked=checked):
                with self.assertRaises(ValueError) as caught:
                    select(_snap(checked=checked, rows=(row,)), 'clock-row')
                self._assert_no_leak(caught.exception, *secrets)

    def test_empty_tuple_is_verified_empty(self):
        self.assertEqual(select(_snap(rows=()), 'harbor-01'), ())
        self.assertEqual(select(_snap(source='branch', rows=()), 'Harbor'), ())
        self.assertEqual(select(_snap(source='published', rows=()), 'kepler-recital'), ())

    def test_none_snapshot_is_unavailable(self):
        with self.assertRaises(LookupError) as caught:
            select(None, 'harbor-01')
        self._assert_no_leak(caught.exception, 'harbor-01')

    def test_no_silent_source_substitution(self):
        working_hits = select(self.views['working'], 'Harbor initiative')
        self.assertEqual(len(working_hits), 1)
        self.assertEqual(working_hits[0].id, 'harbor-01')
        self.assertEqual(working_hits[0].revision, '7')
        self.assertFalse(any(row.id.startswith('harbor-') and row.id != 'harbor-01'
                             for row in working_hits))

    def test_no_cross_source_disclosure(self):
        self.assertEqual(select(self.views['published'], 'harbor-01'), ())
        self.assertEqual(select(self.views['published'], 'Harbor'), ())
        self.assertEqual(select(self.views['working'], 'kepler-recital'), ())
        self.assertEqual(select(self.views['working'], 'recital'), ())
        self.assertEqual(select(self.views['branch'], 'kepler-recital'), ())
        self.assertEqual(select(self.views['branch'], 'Unrelated recital'), ())
        branch_ids = {row.id for row in select(self.views['branch'], 'Harbor initiative')}
        self.assertNotIn('kepler-recital', branch_ids)
        self.assertEqual(len(branch_ids), 35)

    def test_error_messages_do_not_disclose_row_data(self):
        secret_id = 'exfil-id-9f3c'
        secret_topic = 'exfil-topic-needle'
        secret_rev = 'rev-classified'
        secret_version = 'version-should-stay-inside'
        cases = [
            _snap(source='staging', version=secret_version, rows=(Row(secret_id, secret_topic, secret_rev),)),
            _snap(source=' working', rows=(Row(secret_id, secret_topic, secret_rev),)),
            _snap(version='  ', rows=(Row(secret_id, secret_topic, secret_rev),)),
            _snap(rows=(Row('  ', secret_topic, secret_rev),)),
            _snap(rows=(Row(secret_id, '', secret_rev),)),
            _snap(rows=(Row(secret_id, secret_topic, '\t'),)),
            _snap(rows=[Row(secret_id, secret_topic, secret_rev)]),
            _snap(rows=('not-a-row',)),
        ]
        for snapshot in cases:
            with self.subTest(snapshot=snapshot):
                with self.assertRaises(ValueError) as caught:
                    select(snapshot, secret_id)
                self._assert_no_leak(
                    caught.exception,
                    secret_id,
                    secret_topic,
                    secret_rev,
                    secret_version,
                )

    def test_blank_and_non_string_query_raise_generic_value_error(self):
        snapshot = _snap(rows=(Row('keep-id', 'keep-topic', '1'),))
        for query in ('', '   ', '\n', None, 1, b'keep-id'):
            with self.subTest(query=query):
                with self.assertRaises(ValueError) as caught:
                    select(snapshot, query)
                self._assert_no_leak(caught.exception, 'keep-id', 'keep-topic')

    def test_invalid_snapshot_type_raises_generic_value_error(self):
        for snapshot in ('working', {}, [], object(), self.views):
            with self.subTest(snapshot=type(snapshot).__name__):
                with self.assertRaises(ValueError) as caught:
                    select(snapshot, 'harbor-01')
                self._assert_no_leak(caught.exception, 'harbor-01')

    def test_disallowed_source_is_rejected_not_rewritten(self):
        row = Row('harbor-01', 'Harbor initiative pier ledger', '7')
        for source in ('Working', 'dropbox', 'synthetic', 'archive', ''):
            with self.subTest(source=source):
                with self.assertRaises(ValueError) as caught:
                    select(_snap(source=source, rows=(row,)), 'harbor-01')
                self._assert_no_leak(caught.exception, 'harbor-01', 'Harbor initiative pier ledger')

    def test_returns_original_revision_objects_without_freshness_claim(self):
        row = Row('harbor-01', 'Harbor initiative pier ledger', '7')
        found = select(_snap(checked=9.0, rows=(row,)), 'harbor-01')
        self.assertIs(found[0], row)
        self.assertEqual(found[0].revision, '7')
        self.assertEqual(found[0].__dict__.keys(), {'id', 'topic', 'revision'})

    def _assert_no_leak(self, exc, *secrets):
        text = f'{exc} {exc!r} {exc.args!r}'
        for secret in secrets:
            if secret:
                self.assertNotIn(str(secret), text)


if __name__ == '__main__':
    unittest.main()
