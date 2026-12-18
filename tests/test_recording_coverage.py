"""Regression cases for visible, validated and bounded recordings coverage."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from channels_dvr.live_loader import LoadResult
from channels_dvr.live_session import LiveDataSession
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_repository import collect_recordings, load_metadata
from channels_dvr.normalization import DataState
from channels_dvr.ui_recordings import progress_notice
from types import SimpleNamespace

from test_metadata_repository import FakeClient, NOW, file_row, page


class RecordingCoverageTests(TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.now = NOW
        self.session = LiveDataSession(
            self.client.namespace, self.client.status["version"], clock=lambda: self.now)
        self.generation = 0

    def load(self, *pages, guide_windows=4):
        self.client.pages = list(pages)
        self.client.windows = [[] for _ in range(guide_windows)]
        self.generation += 1
        self.session.begin(self.generation, NOW, guide_windows)
        snapshot = replace(load_metadata(self.client, time_s=NOW, guide_windows=guide_windows,
                                         page_size=2), fetched_at=self.now)
        self.assertTrue(self.session.apply(LoadResult(self.generation, NOW, guide_windows, snapshot, None)))
        return self.session.recordings()

    def test_late_failure_keeps_browsable_validated_prefix_and_notice(self):
        result = self.load(page(file_row('x'), file_row('y'), total=3),
                           MetadataError('http_error', 503))
        self.assertEqual((result.state, result.can_browse), (DataState.PARTIAL, True))
        self.assertEqual(tuple(row.id for row in result.items), ('x', 'y'))
        self.assertIs(self.session.repository.recordings, result.items)
        self.assertEqual(progress_notice(SimpleNamespace(), result),
                         'Incomplete recordings: 2 of 3 reported loaded')
        self.assertIn(self.session.guide().state, (DataState.READY, DataState.EMPTY))
        self.assertIn(self.session.jobs().state, (DataState.READY, DataState.EMPTY))
        order = [r[0] for r in self.client.calls]
        self.assertLess(order.index('jobs'), order.index('files'))
        self.assertLess(order.index('guide'), order.index('files'))

    def test_failed_refresh_keeps_complete_snapshot_then_complete_empty_clears(self):
        initial = self.load(page(file_row('x'), file_row('y'), total=2))
        self.now += 20
        partial = self.load(page(file_row('z'), total=2), MetadataError('http_error', 503))
        self.assertIs(partial.items, initial.items)
        self.assertEqual(partial.updated_at, initial.updated_at)
        self.assertTrue(partial.stale)
        self.assertEqual(partial.coverage_notice, 'Update incomplete; showing the last complete recording list')
        empty = self.load(page(total=0))
        self.assertEqual((empty.state, empty.items), (DataState.EMPTY, ()))

    def test_changing_total_is_not_stated_as_known(self):
        result = self.load(page(file_row('x'), total=3), page(file_row('y'), total=9))
        self.assertEqual(result.coverage_notice, 'Incomplete recordings: 2 loaded; total unconfirmed')

    def test_invalid_first_page_is_never_shown(self):
        result = self.load({'items': [file_row('x')], 'total': -1})
        self.assertEqual((result.items, result.can_browse), ((), False))

    def test_later_page_conflict_removes_prior_ambiguous_identity(self):
        result = self.load(page(file_row('a'), file_row('good'), total=5),
                           page(file_row('a', title='different'), file_row('a', title='another'),
                                total=5))
        self.assertEqual(tuple(i.id for i in result.items), ('good',))
        self.assertEqual(result.state, DataState.PARTIAL)

    def test_soft_deadline_leaves_browsable_prefix_without_starting_more_reads(self):
        self.client.pages = [page(file_row('x'), total=3)]
        with patch('channels_dvr.metadata_repository.time.monotonic', side_effect=[0.0, 3.5]):
            result = collect_recordings(self.client)
        self.assertEqual((result.state, len(result.items)), (DataState.PARTIAL, 1))
        self.assertIn('files_time_limit', result.warnings)
        self.assertEqual(self.client.calls, [('files', 100, 0)])
