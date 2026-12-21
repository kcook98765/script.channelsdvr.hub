"""Offline status qualification with the product idle scheduler and SQLite."""
from contextlib import closing, contextmanager
from dataclasses import replace
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from channels_dvr import guide_cache_refresh, guide_storage_budget as storage
from channels_dvr.guide_archive_page import ArchiveSource, prefer_saved_preview, read_page
from channels_dvr.guide_cache_policy import warm
from channels_dvr.guide_cache_refresh import IdleGuideCache
from channels_dvr.guide_delivery import GuideDelivery
from channels_dvr.guide_disk_cache import BLOCK, GuideDiskCache, cache_scope
from channels_dvr.guide_fill_store import CADENCE, SlotFillStore, SlotPlan
from channels_dvr.guide_limits import DAY_SECONDS, MIB, SLOT
from channels_dvr.guide_recording import recording_action
from channels_dvr.guide_response_ui import diagnostic
from channels_dvr.guide_screen import paint_guide_notice
from channels_dvr.live_loader import DevelopmentConfig
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_models import public_channels
from channels_dvr.models import Event as Airing
from channels_dvr.normalization import DataState
from channels_dvr.operation_storage import sqlite3
from channels_dvr.sync_status import saved_coverage
from channels_dvr.ui_text import FALLBACK, text

START = 1_800_000_000 // BLOCK * BLOCK
VERSION = '2026.10.24.0621'
CONFIG = DevelopmentConfig.from_address('192.0.2.10')


class Feed:
    def __init__(self, count, *, sources=('source-a', 'source-b'), long_keys=False):
        prefix = 'test-channel-long-key-' if long_keys else ''
        self.lineup = [
            dict(id=prefix + str(i//len(sources)+1), number=str(i//len(sources)+1),
                 source_id=sources[i % len(sources)], name='Fixture', station_id='station')
            for i in range(count)
        ]
        self.keys = public_channels(self.lineup, CONFIG.namespace).items
        self.response = 'sparse'
        self.gets = []
        self.calls = []

    def verify_status(self):
        self.calls.append('status')
        return {'identity_verified': True, 'version': VERSION}

    def public_channels(self):
        self.calls.append('lineup')
        return self.lineup

    def guide_window(self, start, duration):
        self.calls.append('guide')
        self.gets.append(start)
        if self.response == 'failed':
            raise MetadataError('network_error')
        if self.response == 'omitted':
            return []
        result = []
        for i, row in enumerate(self.lineup):
            if self.response == 'subset' and i == len(self.lineup)-1:
                break
            airings = []
            if (self.response in ('dense', 'large')
                    or self.response in ('sparse', 'subset') and (i+start//SLOT) % 4 == 0):
                airings.append(dict(ProgramID='program-' + str(i), Title='Test programme',
                                    Time=start, Duration=duration,
                                    Summary='Details for a synthetic listing. ' *
                                    (95 if self.response == 'large' else 4)))
            result.append(dict(Channel=dict(DeviceID=row['source_id'], ChannelID=row['id'],
                                            Station='station'), Airings=airings))
        return result


class CoverageStatusTests(unittest.TestCase):
    def setUp(self):
        profile = TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        self.profile = profile.name
        self.settings = {'show_sync_progress': True, 'guide_cache_days': '2',
                         'guide_cache_storage': '128', 'guide_refresh_hours': '0'}
        self.now = START
        self.tick = 100
        self.feed = Feed(8)
        self.window_setup()

    def window_setup(self):
        self.warmer = IdleGuideCache(lambda config: self.feed)
        w = self.w = SimpleNamespace(
            view='Guide', _closed=False, _live_session=SimpleNamespace(actual_version=VERSION),
            _development_config=CONFIG, _development_blocked=None, _saved_config=lambda: self.w._development_config,
            repository=SimpleNamespace(channels=self.feed.keys),
            _recording_ui=SimpleNamespace(_current_config=lambda: self.w._development_config),
            _metadata_loader=SimpleNamespace(work_quiet=True), _owns_playback_foreground=Mock(return_value=True),
            _playback_ui=SimpleNamespace(live_pending=False), _route=SimpleNamespace(parent=None),
            _chrome=SimpleNamespace(guide_region='grid'), utc_now=lambda: self.now, get_setting=self.settings.get,
            guide=SimpleNamespace(timeline_limit=None, source_filter=None), _label=Mock(),
            t=lambda key, **kw: text(FALLBACK, key, **kw))
        self.runtime = w._guide_runtime = SimpleNamespace(
            window=w, standard_cache=True, cache_resetting=False, _cache_invalid=False, ready=True, preview_display=False, _next_disk_check=0,
            _last_input=0, _request=None, context=None, _disk_profile=self.profile, _disk_cache=self.warmer,
            _mode=None, guide_size=None)
        self.data = SimpleNamespace(loading=False, state=DataState.READY, stale=False)

    def bind(self, feed):
        self.feed = feed
        self.w.repository.channels = feed.keys

    def step(self, response='sparse', *, seconds=CADENCE):
        self.feed.response = response
        warm(self.runtime, self.tick)
        self.warmer._thread.join(10)
        self.assertFalse(self.warmer.busy)
        result = saved_coverage(self.w)
        self.tick += seconds
        self.now += seconds
        return result

    def scope(self):
        return cache_scope(self.w._development_config, {'version': VERSION, 'identity_verified': True},
                           (c.key for c in self.feed.keys))

    def archive(self):
        return GuideDiskCache(self.profile, self.settings['guide_cache_days'],
                              storage_mode=self.settings['guide_cache_storage'])

    def receipts(self):
        with closing(sqlite3.connect(str(self.archive().path))) as db:
            return db.execute('SELECT start,outcome FROM guide_fill_attempts ORDER BY start').fetchall()

    @staticmethod
    def space_for(mib):
        total = 16 * 1024 * MIB
        free = storage.disk_reserve(total) + storage.STAGING + 2*65536 + 36*mib*MIB
        return SimpleNamespace(total=total, free=free)

    def test_small_and_large_sparse_use_committed_growth_and_no_new_reads(self):
        reports = []
        for count in (250, 8000):
            with self.subTest(count=count), TemporaryDirectory() as profile:
                self.profile = profile
                self.tick = 100
                self.now = START
                self.feed = Feed(count)
                self.window_setup()
                with patch.object(storage, 'disk_usage', return_value=self.space_for(12)):
                    first, _ = self.step()
                    self.assertIsNone(first.estimate)
                    for _ in range(4):
                        saved, pause = self.step()
                    report = self.archive().storage_status()
                self.assertEqual((saved.total, saved.contiguous, saved.saved, saved.empty), (96, 5, 5, 0))
                self.assertEqual(pause, '')
                self.assertGreaterEqual(saved.estimate, saved.saved)
                self.assertEqual(self.feed.calls, ['status', 'lineup', 'guide', 'status']*5)
                reports.append(saved.estimate)
                print('fixture', count, 'channels, five saved half-hours, growth',
                      [x[2] for x in self.warmer._growth], 'used', report.used,
                      'target', report.target, 'estimated half-hours', saved.estimate, flush=True)
        self.assertEqual(reports[0], 96)
        self.assertLess(reports[1], reports[0])

    def test_hole_known_empty_partial_and_omitted_are_distinct(self):
        for outcome in ('sparse', 'failed', 'empty', 'omitted', 'subset', 'sparse'):
            saved, _ = self.step(outcome)
        self.assertEqual([receipt[1] for receipt in self.receipts()],
                         ['sparse_listings', 'transport', 'row_gap', 'known_empty', 'native_omissions', 'sparse_listings'])
        self.assertEqual((saved.contiguous, saved.saved, saved.empty, saved.native, saved.retry), (1, 4, 1, 1, 1))
        self.assertIsNone(saved.estimate)
        details = diagnostic(self.w)
        self.assertIn('2 days ahead across all sources', details)
        self.assertIn('1 consecutive half-hours', details)
        self.assertIn('4 half-hours (1 verified empty) · 92 uncovered', details)
        self.assertIn('Half-hours saved with native Guide omissions · 1', details)
        self.assertIn('Checked without verified coverage · 1 half-hours', details)
        self.assertIn('Capacity estimate waiting for more saved listings', details)
        self.assertIn('Storage mode · 128 MiB', details)
        self.assertNotIn('source-a', details)
        calls = tuple(self.feed.calls)
        with patch.object(GuideDiskCache, '_open', side_effect=AssertionError('UI SQLite access')):
            paint_guide_notice(self.w, self.data)
            self.assertIn('4/96 half-hours · 1 to retry', self.w._label.call_args.args[1])
            self.settings['show_sync_progress'] = False
            paint_guide_notice(self.w, self.data)
            self.w._label.assert_called_with(114, 'Saved Guide has gaps')
            self.assertEqual(diagnostic(self.w), details)
        self.assertEqual(tuple(self.feed.calls), calls)

    def test_filter_switch_keeps_all_sources_catalog_change_and_dvr_do_not(self):
        first, _ = self.step()
        self.w.guide.source_filter = (CONFIG.namespace, 'source-a')
        self.assertEqual(saved_coverage(self.w)[0], first)
        self.w.guide.source_filter = (CONFIG.namespace, 'source-b')
        self.assertEqual(saved_coverage(self.w)[0], first)
        original = self.feed
        self.bind(Feed(8, sources=('replacement', 'source-b')))
        self.assertIsNone(saved_coverage(self.w)[0])
        replacement, _ = self.step('empty')
        self.assertEqual((replacement.saved, replacement.empty), (1, 1))
        self.bind(original)
        self.w._development_config = DevelopmentConfig.from_address('192.0.2.11')
        self.assertIsNone(saved_coverage(self.w)[0])
        other, _ = self.step('failed')
        self.assertEqual((other.saved, other.empty, other.retry), (0, 0, 1))
        self.w._development_config = CONFIG
        self.assertIsNone(saved_coverage(self.w)[0])
        restored, _ = self.step()
        self.assertEqual((restored.saved, restored.empty), (2, 0))

    def test_horizon_reduction_and_freshness_do_not_count_outside_requested_time(self):
        self.settings['guide_cache_days'] = '7'
        cache = self.archive()
        scope = self.scope()
        store = SlotFillStore(cache, scope, 'seed', 'standard')
        self.assertIsNotNone(store.claim(START, 0, 'seed', lambda: None))
        delivered = frozenset(c.key for c in self.feed.keys)
        # Fixture pins compatible receipts on either side of the new boundary.
        for offset in (DAY_SECONDS, 2*DAY_SECONDS, 6*DAY_SECONDS):
            with cache._open(write=True) as db:
                db.execute("UPDATE guide_fill_runs SET token='seed',next_at=? WHERE scope=?", (START, scope))
            start = START+offset
            delivery = (GuideDelivery(start, start+SLOT, delivered, frozenset()),)
            encoded = cache.encode_rows(start, start+SLOT, (), START, lambda: None, delivery=delivery)
            self.assertTrue(store.finish(SlotPlan(start, 0, 'seed'), START, 'row_gap',
                                         lambda: None, encoded=encoded))
        seven, _ = self.step('empty')
        self.assertEqual((seven.total, seven.saved), (336, 4))
        self.settings['guide_cache_days'] = '2'
        self.assertIsNone(saved_coverage(self.w)[0])
        two, _ = self.step('empty')
        self.assertEqual((two.total, two.saved, two.contiguous), (96, 3, 2))
        self.now = START+2*DAY_SECONDS+SLOT
        self.assertIsNone(saved_coverage(self.w)[0])
        newer, _ = self.step('omitted')
        self.assertEqual((newer.total, newer.saved), (96, 0))

    def test_large_delivery_cutoff_and_overflow_are_reported_conservatively(self):
        self.bind(Feed(8500))
        expanded, _ = self.step('dense')
        self.assertEqual(self.receipts()[0][1], 'expanded')
        self.assertEqual((expanded.saved, expanded.empty), (1, 0))
        self.bind(Feed(15000, long_keys=True))
        oversized_ledger, _ = self.step()
        self.assertEqual((oversized_ledger.saved, oversized_ledger.empty), (0, 0))
        self.assertEqual(oversized_ledger.unproven, 1)
        with self.archive()._open() as db:
            populated, = db.execute('SELECT populated FROM guide_fill_attempts WHERE scope=?', (self.scope(),)).fetchone()
        self.assertEqual(populated, 1)
        self.assertIsNone(oversized_ledger.estimate)

    def test_real_full_rolls_back_and_reopen_reads_same_saved_values(self):
        self.bind(Feed(800))
        with patch.object(storage, 'disk_usage', return_value=self.space_for(2)):
            before, _ = self.step('empty')
            full, reason = self.step('large', seconds=300)
            self.assertEqual(reason, 'full')
            self.assertEqual((full.saved, full.empty, full.contiguous), (before.saved, before.empty, before.contiguous))
            self.assertIsNone(full.estimate)
            self.assertEqual(self.receipts(), [(START, 'row_gap')])
            self.assertIn('SQLite could not allocate', diagnostic(self.w))
            self.window_setup()
            reopened, reason = self.step('large')
            self.assertEqual(reason, 'full')
            self.assertEqual((reopened.saved, reopened.empty, reopened.contiguous), (1, 1, 1))
            self.assertEqual(self.receipts(), [(START, 'row_gap')])
            self.assertEqual(self.feed.gets, [START, START+SLOT, START+SLOT])
            # A backward wall clock hides observations made in its future.
            self.now = START-1
            self.assertIsNone(saved_coverage(self.w)[0])
            self.tick += 300
            past, _ = self.step('omitted')
            self.assertEqual(past.saved, 0)

    def test_unknown_and_readonly_freeze_saved_coverage(self):
        first, _ = self.step()
        count = len(self.feed.gets)
        with patch.object(storage, 'disk_usage', side_effect=OSError('space unknown')):
            unknown, reason = self.step(seconds=300)
        self.assertEqual((unknown.saved, reason), (first.saved, 'unknown'))
        self.assertIn('Capacity estimate paused', diagnostic(self.w))
        self.assertIn('The target shown is the fallback', diagnostic(self.w))
        self.assertEqual(len(self.feed.gets), count)
        path = self.archive().path
        path.chmod(0o444)
        try:
            self.window_setup()
            readonly, reason = self.step()
            self.assertEqual((readonly.saved, reason), (first.saved, 'unavailable'))
            self.assertEqual(len(self.feed.gets), count)
            self.assertIn('unavailable for updates', diagnostic(self.w))
        finally:
            path.chmod(0o600)

    def test_lower_target_keeps_over_cap_database_readable(self):
        self.settings['guide_cache_storage'] = '512'
        self.step()
        path = self.archive().path
        # Create actual free pages inside a valid SQLite main file, then lower
        # the preset. The exact writer must still deny the next claim.
        with closing(sqlite3.connect(str(path))) as db, db:
            db.execute('CREATE TABLE fixture_padding (bytes BLOB)')
            db.execute('INSERT INTO fixture_padding VALUES (zeroblob(?))', (129*MIB,))
            db.execute('DROP TABLE fixture_padding')
        self.assertGreater(path.stat().st_size, 128*MIB)
        self.settings['guide_cache_storage'] = '128'
        self.assertIsNone(saved_coverage(self.w)[0])
        saved, reason = self.step()
        self.assertEqual((saved.saved, reason, len(self.feed.gets)), (1, 'target', 1))
        self.assertIsNone(saved.estimate)
        self.assertEqual(self.archive().storage_status().target, 128*MIB)
        self.assertIn('128.00 MiB target', diagnostic(self.w))

    def test_final_retry_reports_reopen_then_exhausted_after_restart(self):
        self.step('failed')
        for _ in range(95):
            self.step('empty')
        before, _ = self.step('failed')
        self.assertEqual((before.saved, before.retry, before.reopen, before.exhausted), (95, 0, 1, 0))
        paint_guide_notice(self.w, self.data)
        self.assertNotIn('to retry', self.w._label.call_args.args[1])
        self.assertIn('Final retry after reopening Hub', diagnostic(self.w))
        self.step('failed', seconds=300)
        self.assertEqual(self.feed.gets.count(START), 2)
        self.window_setup()
        after, _ = self.step('failed')
        self.assertEqual((after.saved, after.retry, after.reopen, after.exhausted), (95, 0, 0, 1))
        self.assertIn('Retries exhausted', diagnostic(self.w))
        self.assertEqual(self.feed.gets.count(START), 3)

    def test_cancelled_worker_and_superseded_claim_publish_no_coverage(self):
        first, _ = self.step()
        samples = tuple(self.warmer._growth)
        entered, release = Event(), Event()
        original = self.feed.guide_window

        def wait(start, duration):
            entered.set()
            self.assertTrue(release.wait(5))
            return original(start, duration)

        with patch.object(self.feed, 'guide_window', side_effect=wait):
            warm(self.runtime, self.tick)
            try:
                self.assertTrue(entered.wait(5))
                self.warmer.cancel()
            finally:
                release.set()
                self.warmer._thread.join(10)
        self.assertEqual(saved_coverage(self.w)[0], first)
        self.now += CADENCE
        self.tick += CADENCE
        original = self.feed.guide_window

        def supersede(start, duration):
            store = SlotFillStore(self.archive(), self.scope(), 'other-owner', 'standard')
            self.assertIsNotNone(store.claim(self.now+CADENCE, 0, 'other-token', lambda: None))
            return original(start, duration)

        with patch.object(self.feed, 'guide_window', side_effect=supersede):
            superseded, _ = self.step()
        self.assertEqual((superseded.saved, superseded.contiguous), (1, 1))
        self.assertEqual(len(self.receipts()), 1)
        self.assertEqual(tuple(self.warmer._growth), samples)

    def test_warm_respects_view_gates_and_saved_record_action_stays_disabled(self):
        self.w.view = 'Settings'
        warm(self.runtime, self.tick)
        self.assertFalse(self.feed.calls)
        self.w.view = 'Guide'
        self.w._chrome.guide_region = 'picker'
        warm(self.runtime, self.tick+1)
        self.assertFalse(self.feed.calls)
        self.w._chrome.guide_region = 'grid'
        self.tick += 2
        self.step()
        self.step()
        self.step()
        source = ArchiveSource(self.profile, VERSION, self.feed.keys, self.now, 2)
        events, _ = read_page(CONFIG, source, START, lambda: None)
        future = next(event for event in events if event.start == START+2*SLOT)
        self.assertFalse(future.action_qualified)
        jobs = SimpleNamespace(loading=False, stale=False, updated_at=self.now, state=DataState.EMPTY, items=())
        self.assertFalse(recording_action(future, jobs, self.now, create_allowed=True).enabled)
        self.assertTrue(recording_action(replace(future, action_qualified=True),
                                         jobs, self.now, create_allowed=True).enabled)

    def test_worker_status_query_reads_receipt_keys_without_airings_or_payloads(self):
        self.step()
        read = guide_cache_refresh.read_coverage
        queries = []

        def inspect(cache, *args):
            open_db = cache._open

            def authorize(action, table, column, *_):
                if action == sqlite3.SQLITE_READ and (table in ('airings', 'guide_slot_extra', 'airing_art',
                                                               'guide_programmes', 'guide_programme_airings')
                                                      or column == 'rows'):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            @contextmanager
            def traced():
                with open_db() as db:
                    db.set_authorizer(authorize)
                    db.set_trace_callback(queries.append)
                    yield db
                    db.set_trace_callback(None)
                    query, = [line for line in queries if 'FROM guide_fill_attempts s' in line]
                    plan = db.execute('EXPLAIN QUERY PLAN ' + query).fetchall()
                    self.assertTrue(any('SEARCH s USING PRIMARY KEY' in row[3].replace('SEARCH TABLE ', 'SEARCH ')
                                        for row in plan), plan)

            with patch.object(cache, '_open', traced):
                return read(cache, *args)

        with patch.object(guide_cache_refresh, 'read_coverage', side_effect=inspect):
            saved, pause = self.step('empty')
        self.assertEqual((saved.saved, saved.empty, pause), (2, 1, ''))

    def test_retained_complete_proof_and_retry_remain_independent_after_reopen(self):
        for response in ('dense', 'empty', 'omitted'):
            self.step(response)
        cache = self.archive()
        store = SlotFillStore(cache, self.scope(), 'refresh', 'standard')
        for index in range(3):
            start = START+index*SLOT
            with patch.object(store, '_choose', return_value=(start, 0, False)):
                plan = store.claim(self.now, 1, 'refresh-'+str(index), lambda: None)
            self.assertTrue(store.finish(plan, self.now, 'transport', lambda: None))
            self.now += CADENCE
        restarted = self.archive()
        saved = guide_cache_refresh.read_coverage(
            restarted, self.scope(), 'new-owner', self.now, (), restarted.storage_status())
        self.assertEqual((saved.contiguous, saved.saved, saved.empty, saved.retry, saved.unproven),
                         (2, 2, 1, 3, 1))
        events, _ = read_page(CONFIG, ArchiveSource(self.profile, VERSION, self.feed.keys, self.now),
                              START, lambda: None)
        self.assertEqual(len(events), len(self.feed.lineup))
        self.assertTrue(all(not event.action_qualified for event in events))

    def test_unproven_saved_window_keeps_delivered_live_preview(self):
        self.step('omitted')
        key = self.feed.keys[0].key
        live = Airing('partial-live', key, START+40, START+80, 'Validated listing', action_qualified=False)
        snapshot = SimpleNamespace(channels=SimpleNamespace(items=self.feed.keys), version=VERSION,
                                   fetched_at=self.now, horizon=(START, START+SLOT),
                                   events=SimpleNamespace(counts=()))
        output = prefer_saved_preview(CONFIG, self.profile, snapshot, (live,), lambda: None)
        self.assertEqual(output, (live,))

    def test_estimate_resamples_after_schema_and_lower_effective_target(self):
        self.bind(Feed(250))
        with patch.object(storage, 'disk_usage', return_value=self.space_for(12)):
            for _ in range(5):
                before, _ = self.step()
            self.assertIsNotNone(before.estimate)
            with self.archive()._open(write=True) as db:
                db.execute('PRAGMA main.schema_version=1000')
            reset, _ = self.step()
            self.assertIsNone(reset.estimate)
            for _ in range(3):
                recovered, _ = self.step()
            self.assertIsNotNone(recovered.estimate)
        with patch.object(storage, 'disk_usage', return_value=self.space_for(8)):
            lowered, pause = self.step()
            self.assertEqual(pause, '')
            self.assertIsNone(lowered.estimate)
            self.assertEqual(lowered.saved, recovered.saved+1)
            self.assertEqual(len(self.warmer._growth), 1)
            for _ in range(3):
                resumed, _ = self.step()
            self.assertIsNotNone(resumed.estimate)
            self.assertGreaterEqual(resumed.estimate, resumed.saved)
            self.assertEqual(len(self.feed.gets), resumed.saved)
