from contextlib import closing
from tempfile import TemporaryDirectory
from threading import Event as Signal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from channels_dvr.guide_archive_page import ArchiveSource, read_page
from channels_dvr.guide_cache_policy import warm
from channels_dvr.guide_cache_refresh import IdleGuideCache
from channels_dvr.guide_delivery import GuideDelivery
from channels_dvr.guide_disk_cache import BLOCK, GuideDiskCache, cache_scope
from channels_dvr.guide_fill_store import CADENCE, REPAIR_DELAY, SlotFillStore, saved_slots
from channels_dvr.guide_limits import DAY_SECONDS, SLOT
from channels_dvr.guide_screen import paint_guide_notice
from channels_dvr.guide_slot_fill import fill_next
from channels_dvr.guide_sync_report import GuideSyncHistory
from channels_dvr.live_loader import DevelopmentConfig
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_models import public_channels
from channels_dvr.models import ChannelKey, Event
from channels_dvr.normalization import DataState
from channels_dvr.operation_storage import sqlite3
from channels_dvr.ui_text import FALLBACK, text
from test_metadata_repository import FakeClient, channel, guide

START = 1_800_000_000 // BLOCK * BLOCK
CONFIG = DevelopmentConfig('http://192.0.2.1:8089', namespace='synthetic')
KEY = ChannelKey(CONFIG.namespace, 'source-a', '001')
VERSION = '2026.08.07.0346'
CATALOG = VERSION, frozenset((KEY,))


class SlotFillTests(unittest.TestCase):
    def setUp(self):
        profile = TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        self.cache = GuideDiskCache(profile.name, 2, storage_mode='128')
        self.scope = cache_scope(CONFIG, FakeClient().status, [KEY])
        self.client = FakeClient()
        self.history = GuideSyncHistory()

    def advance(self, tick, response, *, owner='open-hub', interval=0):
        self.client.windows = [response]
        return fill_next(self.cache, CONFIG, CATALOG, self.client, START+tick, interval,
                         'standard', owner, lambda: None, report=self.history.idle)

    def receipts(self):
        with closing(sqlite3.connect(str(self.cache.path))) as db:
            return db.execute('SELECT start,stage,outcome,segment FROM guide_fill_attempts '
                              'ORDER BY start').fetchall()

    def test_current_first_then_all_missing_then_paced_repair_and_final_retry_after_restart(self):
        fault = MetadataError('network_error')
        duration = 2*DAY_SECONDS//SLOT
        all_slots = list(range(START, START+2*DAY_SECONDS, SLOT))
        for i, start in enumerate(all_slots):
            payload = fault if i == 0 else [guide(start=start, duration=SLOT)]
            slot, progress, _ = self.advance(i*CADENCE, payload)
            self.assertEqual(slot, start)
        self.assertEqual((progress.checked, progress.available, progress.pending), (duration, duration-1, 1))
        self.assertEqual([start for method, start, duration in self.client.calls if method == 'guide'], all_slots)
        repair_time = duration*CADENCE
        self.assertEqual(self.advance(repair_time, fault)[0], START)
        calls = len(self.client.calls)
        self.assertIsNone(self.advance(repair_time+CADENCE, fault, owner='restarted')[0])
        self.assertEqual(len(self.client.calls), calls)
        final_time = repair_time+2*REPAIR_DELAY
        self.assertIsNone(self.advance(final_time, fault)[0])  # Repairs do not repeat in the same visit.
        reopened = GuideDiskCache(str(self.cache.path.parent), 2, storage_mode='128')
        self.cache = reopened
        slot, progress, _ = self.advance(final_time, fault, owner='restarted')
        self.assertEqual((slot, progress.checked, progress.pending, progress.failed), (START, duration, 0, 1))
        self.assertIsNone(self.advance(final_time+CADENCE, fault, owner='another-restart')[0])
        self.assertEqual(self.receipts()[0], (START, 2, 'transport', None))
        self.assertEqual(self.client.calls.count(('guide', START, SLOT)), 3)
        self.assertIn('Final retry — Guide read failed', self.history.text())
        self.assertIn('Retry exhausted', self.history.text())

    def test_known_empty_gap_and_partial_have_distinct_durable_observations(self):
        self.advance(0, [])
        matched_empty = guide(start=START+SLOT, duration=SLOT)
        matched_empty['Airings'] = []
        self.advance(CADENCE, [matched_empty])
        partial_start = START+2*SLOT
        self.advance(2*CADENCE, [guide(start=partial_start, duration=SLOT), None])
        observed = self.receipts()
        self.assertEqual([row[2] for row in observed], ['known_empty', 'row_gap', 'partial'])
        self.assertTrue(all(row[3] < 0 for row in observed))
        channels = public_channels([channel()], CONFIG.namespace).items
        source = ArchiveSource(str(self.cache.path.parent), VERSION, channels, START+2*CADENCE, 2)
        deliveries = []
        events, horizon = read_page(CONFIG, source, START, lambda: None, delivery=deliveries)
        self.assertEqual(horizon, (START, START+4*SLOT))
        self.assertEqual([e.start for e in events], [partial_start])
        self.assertFalse(events[0].action_qualified)
        self.assertEqual([item.start for item in deliveries], [START, START+SLOT, partial_start])
        self.assertEqual(deliveries[0].delivered, frozenset())
        self.assertEqual(deliveries[1].delivered, frozenset((KEY,)))
        partial = self.cache.search_with_coverage(self.scope, 'Synthetic', START+2*CADENCE, fill_slots=True)
        self.assertEqual(len(partial[0]), 1)
        self.assertEqual(partial[2], 2)
        self.assertIsNone(self.cache.page(self.scope, partial_start, partial_start+SLOT,
                                          START+2*CADENCE, complete_slot=True))

    def test_legacy_page_and_indexed_search_survive_slot_publication(self):
        old = Event('old', KEY, START, START+SLOT, 'Legacy verified listing')
        self.cache.publish_block(self.scope, START, (old,), START)
        at = START+BLOCK
        slot, _, _ = self.advance(CADENCE, [guide(start=at, duration=SLOT, title='New saved listing')])
        self.assertEqual(slot, at)
        self.assertEqual(self.cache.coverage(self.scope, START+CADENCE), (START,))
        self.assertEqual(self.cache.page(self.scope, START, START+SLOT, START+CADENCE)[0][5], old.title)
        rows, _, covered = self.cache.search_with_coverage(self.scope, 'listing', START+CADENCE, fill_slots=True)
        self.assertEqual([row[-1] for row in rows], [old.title, 'New saved listing'])
        self.assertEqual(covered, BLOCK//SLOT+1)
        self.cache.publish_block(self.scope, at+BLOCK, (), START+2*CADENCE)
        self.assertEqual(self.receipts()[0][:3], (at, 0, 'listings'))
        with self.cache._open() as db:
            self.assertTrue(saved_slots(db, self.scope, at, at+SLOT, START+2*CADENCE))

    def test_outdated_writer_or_empty_reply_preserves_positive_rows(self):
        check = lambda: None
        store = SlotFillStore(self.cache, self.scope, 'window-a', 'standard')
        first = store.claim(START, 0, 'earlier', check)
        newest = store.claim(START+CADENCE, 0, 'current', check)
        event = Event('old', KEY, START, START+SLOT, 'Previously verified')
        body = self.cache.encode_rows(START, START+SLOT, (event,), START, check)
        self.assertFalse(store.finish(first, START, 'listings', check, encoded=body))
        self.assertTrue(store.finish(newest, START+CADENCE, 'listings', check, encoded=body))
        self.assertFalse(store.finish(newest, START+CADENCE, 'transport', check))
        self.assertEqual(len(self.receipts()), 1)
        # Simulate a due refresh selection while keeping the database and exact scope.
        with self.cache._open(write=True) as db:
            db.execute("UPDATE guide_fill_runs SET token='refresh' WHERE scope=?", (self.scope,))
        from channels_dvr.guide_fill_store import SlotPlan
        plan = SlotPlan(START, 0, 'refresh')
        empty = self.cache.encode_rows(START, START+SLOT, (), START+30, check,
                                       delivery=(GuideDelivery(START, START+SLOT, frozenset(), frozenset()),))
        checks = 0
        def cancel_final():
            nonlocal checks
            checks += 1
            if checks == 2:
                raise ValueError('cancelled')
        with self.assertRaisesRegex(ValueError, 'cancelled'):
            store.finish(plan, START+30, 'known_empty', cancel_final, encoded=empty)
        self.assertEqual(self.receipts()[0][2], 'listings')
        observed = Mock()
        self.assertTrue(store.finish(plan, START+30, 'known_empty', check, encoded=empty, observed_result=observed))
        observed.assert_called_once_with('saved_retained', False)
        self.assertEqual(self.receipts()[0][2], 'empty_reply_retained')
        rows = self.cache.page(self.scope, START, START+SLOT, START+30, fill_slots=True)
        self.assertEqual(rows[0][5], event.title)

    def test_partial_refresh_preserves_prior_empty_slot_and_a_newer_complete_slot(self):
        check = lambda: None
        store = SlotFillStore(self.cache, self.scope, 'test', 'standard')
        empty = self.cache.encode_rows(START, START+SLOT, (), START, check)
        first = store.claim(START, 0, 'initial', check)
        self.assertTrue(store.finish(first, START, 'known_empty', check, encoded=empty))
        self.assertEqual(self.cache.page(self.scope, START, START+SLOT, START, complete_slot=True), ())
        from channels_dvr.guide_fill_store import SlotPlan

        def plan(token):
            with self.cache._open(write=True) as db:
                db.execute("UPDATE guide_fill_runs SET token=? WHERE scope=?", (token, self.scope))
            return SlotPlan(START, 0, token)

        event = Event('fixture', KEY, START, START+SLOT, 'Validated listing')
        rows = self.cache.encode_rows(START, START+SLOT, (event,), START+CADENCE, check)
        self.assertTrue(store.finish(plan('partial'), START+CADENCE, 'partial', check, encoded=rows))
        self.assertEqual(self.cache.page(self.scope, START, START+SLOT, START+CADENCE, fill_slots=True), ())
        self.assertTrue(store.finish(plan('refresh'), START+2*CADENCE, 'listings', check, encoded=rows))
        self.assertFalse(store.finish(plan('older'), START+CADENCE, 'partial', check, encoded=rows))
        displayed = self.cache.page(self.scope, START, START+SLOT, START+2*CADENCE, complete_slot=True)
        self.assertEqual(displayed[0][5], event.title)

    def test_unmatched_catalog_stops_before_guide_request(self):
        self.client.channels = [channel('source-b')]
        with self.assertRaisesRegex(ValueError, 'catalog changed'):
            self.advance(0, [])
        self.assertEqual(self.client.calls, [('status', 0, 0), ('channels', 0, 0)])
        self.assertEqual(self.receipts(), [])

    def test_inflight_idle_fill_cancels_without_disturbing_committed_page(self):
        self.cache.publish_block(self.scope, START, (Event('old', KEY, START, START+SLOT, 'Keep'),), START)
        entered, release = Signal(), Signal()
        class InFlight(FakeClient):
            def guide_window(self, time_s, duration):
                entered.set()
                release.wait(5)
                return [guide(start=time_s, duration=duration)]
        channels = public_channels([channel()], CONFIG.namespace).items
        warmer = IdleGuideCache(lambda config: InFlight())
        warmer.tick(100, CONFIG, str(self.cache.path.parent), START, 0, 2, storage_mode='128',
                    fill_catalog=(VERSION, channels))
        try:
            self.assertTrue(entered.wait(5))
            warmer.cancel()
            self.assertFalse(warmer.active)
        finally:
            release.set()
            warmer._thread.join(5)
        self.assertEqual(self.receipts(), [])
        self.assertEqual(self.cache.page(self.scope, START, START+SLOT, START)[0][5], 'Keep')

    def test_cold_guide_idle_policy_uses_exact_catalog_and_yields_to_watch_and_native_modal(self):
        self.client.windows = [[guide(start=START, duration=SLOT)]]
        channels = public_channels([channel()], CONFIG.namespace).items
        warmer = IdleGuideCache(lambda config: self.client)
        w = SimpleNamespace(view='Guide', _closed=False, _live_session=SimpleNamespace(actual_version=None),
                            _recording_ui=SimpleNamespace(_current_config=lambda: CONFIG),
                            _metadata_loader=SimpleNamespace(work_quiet=True),
                            _owns_playback_foreground=Mock(return_value=True),
                            _playback_ui=SimpleNamespace(live_pending=False), _route=SimpleNamespace(parent=None),
                            _chrome=SimpleNamespace(guide_region='grid'), utc_now=lambda: START,
                            get_setting=lambda key: {'guide_cache_days': '2', 'guide_cache_storage': '128'}.get(key, ''))
        source = SimpleNamespace(version=VERSION, channels=channels)
        runtime = SimpleNamespace(cache_resetting=False, _cache_invalid=False, window=w, standard_cache=True, ready=True, preview_display=True,
                                  display=SimpleNamespace(index_product=SimpleNamespace(source=source)),
                                  _next_disk_check=0, _last_input=95, _request=None, context=None,
                                  _disk_profile=str(self.cache.path.parent), _disk_cache=warmer)
        warm(runtime, 100)
        warmer._thread.join(5)
        self.assertEqual(self.client.calls, [("status", 0, 0), ("channels", 0, 0),
                                             ("guide", START, SLOT), ("status", 0, 0)])
        self.assertEqual(warmer.fill_progress.checked, 1)
        self.assertFalse(warmer.active)
        thread = warmer._thread
        w._playback_ui.live_pending = True
        warm(runtime, 115)
        w._playback_ui.live_pending = False
        w._owns_playback_foreground.return_value = False
        warm(runtime, 125)
        self.assertIs(warmer._thread, thread)
        self.assertEqual(len(self.client.calls), 4)

    def test_progress_remains_between_reads_and_setting_preserves_warning(self):
        self.advance(0, MetadataError('network_error'))
        progress = SlotFillStore(self.cache, self.scope, 'open-hub', 'standard').progress(START)
        warmer = SimpleNamespace(fill_progress=progress, active=False, status='current')
        runtime = SimpleNamespace(_disk_cache=warmer, guide_size=None, preview_display=False)
        data = SimpleNamespace(loading=False, state=DataState.READY, stale=False)
        w = SimpleNamespace(_guide_runtime=runtime, _development_blocked=None,
                            guide=SimpleNamespace(timeline_limit=None), _label=Mock(),
                            get_setting=Mock(return_value=True), t=lambda key, **kw: text(FALLBACK, key, **kw))
        paint_guide_notice(w, data)
        self.assertIn('1/96 checked', w._label.call_args.args[1])
        self.assertIn('Saved Guide has gaps', w._label.call_args.args[1])
        w.get_setting.return_value = False
        paint_guide_notice(w, data)
        w._label.assert_called_with(114, 'Saved Guide has gaps')
