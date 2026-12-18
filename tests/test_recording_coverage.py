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

    def test_extends_matching_prefix_only_and_refresh_cancels_old_ticket(self):
        from channels_dvr.metadata_models import files_page
        self.load(page(file_row('a'), file_row('b'), total=3), MetadataError('http_error', 503))
        version, total, prefix = self.session.recordings_cursor()
        additions = files_page(page(file_row('c'), total=3), self.client.namespace).items
        self.assertFalse(self.session.accept_older_recordings(version, total, tuple(list(prefix)), additions))
        self.assertTrue(self.session.accept_older_recordings(version, total, prefix, additions))
        self.assertEqual(self.session.recordings().state, DataState.READY)
        self.assertEqual(tuple(x.id for x in self.session.recordings().items), ('a','b','c'))
        self.session.begin(self.generation + 1, NOW)
        self.assertFalse(self.session.accept_older_recordings(version, total, prefix, additions))


class OlderRecordingTests(TestCase):
    def setUp(self):
        from threading import Event
        from channels_dvr.metadata_models import files_page
        self.rows = [file_row(str(n)) for n in range(325)]
        self.calls = []
        self.client = SimpleNamespace(namespace='test', reported_version='1.0',
            verify_status=lambda: self.calls.append('status'), files_page=self.page)
        self.cancel = Event()
        self.prefix = files_page(page(*self.rows[:25], total=len(self.rows)), 'test').items

    def page(self, limit, offset):
        self.calls.append((limit, offset))
        return page(*self.rows[offset:offset + limit], total=len(self.rows))

    def test_chain_bounded_and_checks_head_and_overlap(self):
        from channels_dvr.recordings_older import extend
        added = extend(self.client, '1.0', self.prefix, len(self.rows), self.cancel)
        self.assertEqual([x.id for x in added], [str(n) for n in range(25,325)])
        self.assertEqual(self.calls, ['status', (20, 0), (20, 5),
                         (100, 25), (100, 125), (100, 225), (20, 0)])

    def test_changed_equal_count_and_new_overlapping_ids_refuse_extension(self):
        from channels_dvr.recordings_older import Shifted, extend
        self.rows[0], self.rows[1] = self.rows[1], self.rows[0]
        with self.assertRaises(Shifted):
            extend(self.client, '1.0', self.prefix, len(self.rows), self.cancel)
        self.rows[0], self.rows[1] = self.rows[1], self.rows[0]
        self.rows[300] = self.rows[24]
        with self.assertRaises(Shifted):
            extend(self.client, '1.0', self.prefix, len(self.rows), self.cancel)

    def test_cancel_after_network_operation_stops_next_read(self):
        from channels_dvr.recordings_older import Cancelled, extend
        real = self.client.files_page

        def cancel_read(limit, offset):
            self.cancel.set()
            return real(limit, offset)

        self.client.files_page = cancel_read
        with self.assertRaises(Cancelled):
            extend(self.client, '1.0', self.prefix, len(self.rows), self.cancel)
        self.assertEqual(self.calls, ['status', (20, 0)])

    def test_failed_read_and_version_change_do_not_supply_new_content(self):
        from channels_dvr.recordings_older import Shifted, extend
        self.client.reported_version = '2.0'
        with self.assertRaises(Shifted):
            extend(self.client, '1.0', self.prefix, len(self.rows), self.cancel)
        self.assertEqual(self.calls, ['status'])
        self.client.reported_version = '1.0'

        def fail(limit, offset):
            if offset >= 125:
                raise MetadataError('http_error', 503)
            return self.page(limit, offset)

        self.client.files_page = fail
        with self.assertRaises(MetadataError):
            extend(self.client, '1.0', self.prefix, len(self.rows), self.cancel)

    def test_owner_stop_and_server_switch_discard_pending_result(self):
        from channels_dvr.recordings_older import OlderRecordings
        from types import SimpleNamespace
        received = []
        session = SimpleNamespace(
            recordings_cursor=lambda: ('1.0', len(self.rows), self.prefix),
            accept_older_recordings=lambda *args: received.append(args))
        window = SimpleNamespace(view='Recordings', _live_session=session,
                                 _development_config='a', _development_blocked=None,
                                 _clear_search_cache=lambda: None)
        ctrl = OlderRecordings(window)
        self.assertEqual(ctrl.label(), 'recordings_load_older')
        for stop in (lambda: ctrl.action(), lambda: setattr(window, '_development_config', 'b')):
            ctrl.thread, ctrl.cancel, ctrl.intent = object(), type(self.cancel)(), ctrl._current()
            self.assertEqual(ctrl.label(), 'recordings_stop_older')
            stop()
            ctrl.results.put(('', ('unexpected',)))
            self.assertTrue(ctrl.poll())
            self.assertEqual(received, [])
            self.assertIsNone(ctrl.thread)


class ArchiveRecordingTests(TestCase):
    """On-demand DVR fixture: never constructs or stores 50,000 rows."""
    def setUp(self):
        from threading import Event

        self.total = 50000
        self.rows_override = {}
        self.calls = []
        self.now = NOW
        self.cancel = Event()
        self.client = FakeClient()
        self.client.files_page = self.page
        self.client.windows = [[] for _ in range(4)]
        self.client.reported_version = self.client.status['version']
        self.session = LiveDataSession(
            self.client.namespace, self.client.status['version'], clock=lambda: self.now)

    def page(self, limit, offset):
        self.calls.append((limit, offset))
        return page(*(self.rows_override.get(index, file_row(str(index)))
                      for index in range(offset, min(offset + limit, self.total))),
                    total=self.total)

    def open(self):
        self.session.begin(1, NOW)
        snapshot = replace(load_metadata(self.client, time_s=NOW, guide_windows=4), fetched_at=self.now)
        self.assertTrue(self.session.apply(LoadResult(1, NOW, 4, snapshot, None)))
        return self.session.recordings()

    def move(self, label):
        from channels_dvr.recordings_older import read_window

        self.calls.clear()
        cursor = self.session.recordings_window()
        target = dict(cursor.choices())[label]
        items, art = read_window(self.client, cursor, target, self.cancel)
        self.assertTrue(self.session.accept_recordings_window(cursor, target, items, art))
        self.assertLessEqual(len(self.calls), 6)  # at most two extra status GETs
        self.assertTrue(all(1 <= limit <= 100 for limit, _ in self.calls))
        result = self.session.recordings()
        self.assertEqual((result.state, result.can_browse), (DataState.PARTIAL, True))
        self.assertIs(result.items, items)
        self.assertIs(self.session.repository.recordings, items)
        self.assertEqual([x.id for x in result.items],
                         [str(i) for i in range(target, min(target + 300, self.total))])
        self.assertEqual(result.coverage_notice,
                         f'Recordings {target + 1}–{target + len(items)} of {self.total} reported'
                         ' | Sorting and filters apply to this page')
        self.assertFalse(self.session.accept_recordings_window(cursor, target, items, art))
        return result

    def test_50000_bounded_start_move_and_jump_in_both_directions(self):
        first = self.open()
        self.assertEqual(len(first.items), 300)
        self.assertEqual(self.calls, [(100, 0), (100, 100), (100, 200)])
        self.assertIsNone(self.session.recordings_cursor())
        self.move('recordings_page_older')
        self.move('recordings_page_newer')
        oldest = self.move('recordings_page_oldest')
        self.assertEqual((oldest.items[0].id, oldest.items[-1].id), ('49700', '49999'))
        self.move('recordings_page_newer')
        back = self.move('recordings_page_newest')
        self.assertEqual(back.items, first.items)
        self.assertEqual(len(self.session._recordings._partials), 1)

    def test_changed_total_wrong_anchor_duplicate_and_version_fail_closed(self):
        from channels_dvr.recordings_older import Shifted, read_window
        initial = self.open()
        cursor = self.session.recordings_window()
        self.total += 1
        with self.assertRaises(Shifted):
            read_window(self.client, cursor, 300, self.cancel)
        self.total -= 1
        for slot, data in ((0, file_row('changed')), (299, file_row('changed')),
                           (300, file_row('299')), (500, file_row('400'))):
            self.rows_override[slot] = data
            with self.assertRaises(Shifted):
                read_window(self.client, cursor, 300, self.cancel)
            self.rows_override.clear()
        self.client.reported_version = 'wrong'
        with self.assertRaises(Shifted):
            read_window(self.client, cursor, 300, self.cancel)
        self.assertIs(initial.items, self.session.recordings().items)

    def test_page_rejects_expired_refresh_and_unrequested_offsets(self):
        from channels_dvr.recordings_older import Shifted, read_window
        self.open()
        cursor = self.session.recordings_window()
        self.calls.clear()
        with self.assertRaises(Shifted):
            read_window(self.client, cursor, 3000, self.cancel)
        self.assertEqual(self.calls, [])
        items, art = read_window(self.client, cursor, 300, self.cancel)
        self.now += 301
        self.assertFalse(self.session.accept_recordings_window(cursor, 300, items, art))
        self.now = NOW
        self.session.begin(2, NOW)
        self.assertFalse(self.session.accept_recordings_window(cursor, 300, items, art))
        self.session.apply(LoadResult(2, NOW, 4, None, 'network'))
        self.assertIsNone(self.session.recordings_window())

    def test_incomplete_initial_window_can_fill_newest_after_moving_older(self):
        real = self.client.files_page
        def fail_once(limit, offset):
            if offset == 100:
                raise MetadataError('http_error', 503)
            return real(limit, offset)
        self.client.files_page = fail_once
        shown = self.open()
        self.assertEqual(len(shown.items), 100)
        self.client.files_page = real
        older = self.move('recordings_page_older')
        self.assertEqual(older.items[0].id, '100')
        first = self.move('recordings_page_newer')
        self.assertEqual((first.items[0].id, first.items[-1].id), ('0', '299'))

    def test_archive_cancel_after_one_metadata_read(self):
        from channels_dvr.recordings_older import Cancelled, read_window
        self.open()
        cursor = self.session.recordings_window()
        self.calls.clear()
        real = self.client.files_page
        def cancel_after(limit, offset):
            self.cancel.set()
            return real(limit, offset)
        self.client.files_page = cancel_after
        with self.assertRaises(Cancelled):
            read_window(self.client, cursor, 300, self.cancel)
        # Only the first head anchor was read; not even a page request started.
        self.assertEqual(self.calls, [(20, 0)])
