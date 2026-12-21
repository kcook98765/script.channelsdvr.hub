"""Clock-driven all-source refresh tests with disposable exact-slot caches."""
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from channels_dvr.guide_cache_refresh import IdleGuideCache
from channels_dvr.guide_coverage_status import read_coverage
from channels_dvr.guide_disk_cache import GuideDiskCache, cache_scope
from channels_dvr.guide_fill_store import SlotFillStore
from channels_dvr.guide_limits import DAY_SECONDS, SLOT, refresh_interval
from channels_dvr.guide_slot_fill import fill_next
from channels_dvr.guide_storage_budget import StoragePaused
from channels_dvr.guide_sync_report import GuideSyncHistory
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_models import public_channels
from channels_dvr.operation_storage import sqlite3
from test_guide_slot_fill import CONFIG, START, VERSION
from test_metadata_repository import FakeClient, guide
from test_native_guide_omissions import guide_json, lineup


class GuideRecheckTests(unittest.TestCase):
    def setUp(self):
        profile = TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        self.profile = profile.name
        self.client = FakeClient()
        self.history = GuideSyncHistory()
        self.open_cache()
        self.bind()

    def bind(self):
        self.channels = public_channels(self.client.channels, CONFIG.namespace).items
        self.keys = frozenset(channel.key for channel in self.channels)
        self.scope = cache_scope(CONFIG, self.client.status, self.keys)

    def open_cache(self):
        self.cache = GuideDiskCache(self.profile, 14, storage_mode='128')

    def bound(self, count):
        limiter = patch('channels_dvr.guide_fill_store.browse_until', return_value=START+count*SLOT)
        limiter.start()
        self.addCleanup(limiter.stop)

    def fetch(self, elapsed, reply, *, interval=DAY_SECONDS, owner='visit'):
        self.client.windows = [reply]
        return fill_next(self.cache, CONFIG, (VERSION, self.keys), self.client, START+elapsed, interval,
                         'standard', owner, lambda: None, report=self.history.idle)

    @staticmethod
    def listings(index, *, title='Fixture programme', duration=SLOT):
        return [guide(start=START+index*SLOT, duration=duration, title=title)]

    def receipt(self, index):
        with self.cache._open() as db:
            return db.execute('SELECT attempted, stage, outcome FROM guide_fill_attempts WHERE scope=? AND start=?',
                              (self.scope, START+index*SLOT)).fetchone()

    def exact(self, index, elapsed):
        start = START+index*SLOT
        return self.cache.page(self.scope, start, start+SLOT, START+elapsed, fill_slots=True)

    def test_empty_future_reply_is_rechecked_only_when_near_and_old_enough(self):
        self.bound(8)
        target = 5
        for index in range(8):
            reply = [] if index == target else self.listings(index)
            self.assertEqual(self.fetch(index*10, reply)[0], START+index*SLOT)
        self.assertEqual(self.receipt(target), (START+50, 0, 'known_empty'))
        self.assertEqual(self.exact(target, 70), ())
        calls = len(self.client.calls)
        for elapsed in (SLOT-1, 2*SLOT-1, 2*SLOT+49):
            self.assertIsNone(self.fetch(elapsed, [])[0])
        self.open_cache()
        self.assertIsNone(self.fetch(2*SLOT+50, [], interval=refresh_interval('0'), owner='reopened')[0])
        self.assertEqual(len(self.client.calls), calls)

        elapsed = 2*SLOT+50
        self.assertEqual(self.fetch(elapsed, self.listings(target, title='Late free listing'), owner='reopened')[0],
                         START+target*SLOT)
        self.assertEqual(self.exact(target, elapsed)[0][5], 'Late free listing')
        self.assertEqual(self.receipt(target), (START+elapsed, 0, 'listings'))
        self.assertIn('Scheduled slot recheck — Listings received', self.history.text())
        self.assertNotIn('Pending retry', self.history.text())

    def test_sparse_nonempty_becomes_richer_and_touching_airings_stop_early_rechecks(self):
        self.bound(8)
        target = 4
        for index in range(8):
            self.fetch(index*10, self.listings(index, duration=SLOT//2 if index == target else SLOT))
        elapsed = 2*SLOT+50
        self.assertEqual(self.receipt(target)[-1], 'sparse_listings')
        richer = self.listings(target, duration=SLOT//2)
        later = guide(start=START+target*SLOT+SLOT//2, duration=SLOT//2, title='Second listing')
        richer[0]['Airings'].extend(later['Airings'])
        self.assertEqual(self.fetch(elapsed, richer)[0], START+target*SLOT)
        self.assertEqual(self.receipt(target)[-1], 'listings')
        self.assertEqual([(row[3], row[4]) for row in self.exact(target, elapsed)],
                         [(START+target*SLOT, START+target*SLOT+SLOT//2),
                          (START+target*SLOT+SLOT//2, START+(target+1)*SLOT)])
        self.assertIsNone(self.fetch(elapsed+SLOT*2, [])[0])

    def test_large_lineup_near_rechecks_share_the_lane_with_far_first_fill(self):
        delivered, omitted, hidden = lineup()
        self.client.channels = delivered + omitted + hidden
        self.bind()
        self.assertEqual(len(self.keys), 549)
        for index in range(8):
            self.assertEqual(self.fetch(index*10, guide_json(delivered+hidden, START+index*SLOT))[0],
                             START+index*SLOT)
        elapsed = 2*SLOT+60
        self.assertEqual(self.fetch(elapsed, guide_json(delivered+hidden, START+2*SLOT))[0], START+2*SLOT)
        self.open_cache()
        # A restart may continue the first fill. It cannot consume a second
        # early recheck or reset the age of the just-checked native window.
        for index in range(8, 13):
            self.assertEqual(self.fetch(elapsed+(index-7)*10, guide_json(delivered+hidden, START+index*SLOT),
                                        owner='reopened')[0], START+index*SLOT)
        self.assertEqual(self.fetch(elapsed+60, guide_json(delivered+hidden, START+3*SLOT),
                                    owner='reopened')[0], START+3*SLOT)
        self.assertEqual(self.receipt(2)[2], 'native_omissions')
        self.assertEqual(self.receipt(3)[2], 'native_omissions')
        gets = [call for call in self.client.calls if call[0] == 'guide']
        self.assertEqual(len(gets), 15)
        self.assertTrue(all(duration == SLOT for _, _, duration in gets))
        self.assertEqual(len(self.client.calls), 4*len(gets))
        self.assertTrue(all(row[0] != 'hidden' for row in self.exact(3, elapsed+60)))

    def test_unchecked_near_slots_still_go_before_a_due_recheck(self):
        for index in range(4):
            self.fetch(index*10, [] if index == 3 else self.listings(index))
        elapsed = 2*SLOT+30
        self.assertEqual(self.fetch(elapsed, self.listings(4))[0], START+4*SLOT)
        self.assertEqual(self.fetch(elapsed+10, self.listings(5))[0], START+5*SLOT)
        self.assertEqual(self.fetch(elapsed+20, self.listings(3))[0], START+3*SLOT)
        self.assertEqual(self.fetch(elapsed+30, self.listings(6))[0], START+6*SLOT)

    def test_due_far_windows_rotate_at_the_persisted_rate_and_worker_wakes_on_time(self):
        self.bound(22)
        for index in range(22):
            self.fetch(index*10, self.listings(index, duration=SLOT//2 if index == 20 else SLOT))
        calls = len(self.client.calls)
        interval = refresh_interval('6')
        self.assertIsNone(self.fetch(2*SLOT+240, [], interval=interval)[0])
        self.assertEqual(len(self.client.calls), calls)
        elapsed = interval+150
        self.assertEqual(self.fetch(elapsed, self.listings(12), interval=interval)[0], START+12*SLOT)
        worker = IdleGuideCache(lambda config: self.client)
        catalog = VERSION, self.channels

        def tick(offset, utc=None):
            now = START+elapsed+offset if utc is None else utc
            worker.tick(elapsed+offset, CONFIG, self.profile, now, interval, 14,
                        storage_mode='128', fill_catalog=catalog)
            worker._thread.join(10)
            self.assertFalse(worker.busy)

        calls = len(self.client.calls)
        tick(10)
        self.assertEqual(worker._next, elapsed+60)
        tick(59)
        self.assertEqual(len(self.client.calls), calls)
        self.client.windows = [self.listings(13)]
        tick(60)
        self.assertEqual([call for call in self.client.calls[calls:] if call[0] == 'guide'],
                         [('guide', START+13*SLOT, SLOT)])
        self.assertEqual(self.receipt(20)[0], START+200)
        calls = len(self.client.calls)
        tick(70, utc=START+elapsed-3600)
        self.assertEqual(worker._next, elapsed+70+300)
        self.assertEqual(len(self.client.calls), calls)

    def test_clean_empty_and_real_timeout_keep_saved_rows_with_different_retry_results(self):
        self.bound(8)
        target = 4
        for index in range(8):
            self.fetch(index*10, self.listings(index, duration=SLOT//2 if index == target else SLOT))
        elapsed = 2*SLOT+40
        previous = self.exact(target, elapsed)
        self.fetch(elapsed, [])
        self.open_cache()
        self.assertEqual(self.receipt(target)[-1], 'empty_reply_retained')
        self.assertEqual(self.exact(target, elapsed), previous)
        self.assertEqual(read_coverage(self.cache, self.scope, 'visit', START+elapsed, (), None).retry, 0)
        self.assertIsNone(self.fetch(elapsed+59, [], owner='reopened')[0])
        self.assertIsNone(self.fetch(elapsed+60, [], owner='reopened')[0])
        self.assertEqual(self.fetch(elapsed+3600, MetadataError('response_timeout'), owner='reopened')[0],
                         START+target*SLOT)
        self.assertEqual(self.exact(target, elapsed+3600), previous)
        self.assertEqual(self.receipt(target)[-1], 'transport')
        self.assertEqual(read_coverage(self.cache, self.scope, 'reopened', START+elapsed+3600, (), None).retry, 1)
        self.assertIsNone(self.fetch(elapsed+3659, [], owner='reopened')[0])
        self.assertEqual(self.fetch(elapsed+3660, self.listings(target, title='Recovered listing'),
                                    owner='reopened')[0], START+target*SLOT)
        self.assertEqual(self.receipt(target)[1:], (1, 'listings'))

    def test_explicit_empty_row_can_replace_its_old_listing_and_be_rechecked(self):
        self.bound(8)
        target = 4
        for index in range(8):
            self.fetch(index*10, self.listings(index, duration=SLOT//2 if index == target else SLOT))
        elapsed = 2*SLOT+40
        empty = self.listings(target)
        empty[0]['Airings'] = []
        self.assertEqual(self.fetch(elapsed, empty)[0], START+target*SLOT)
        self.assertEqual(self.exact(target, elapsed), ())
        self.assertEqual(self.receipt(target)[-1], 'row_gap')
        self.assertIsNone(self.fetch(elapsed+3599, [])[0])
        self.assertEqual(self.fetch(elapsed+3600, self.listings(target))[0], START+target*SLOT)
        self.assertEqual(self.receipt(target)[-1], 'listings')

    def test_plan_uses_receipts_without_programme_scan_and_storage_gates_the_read(self):
        self.bound(6)
        self.cache = GuideDiskCache(self.profile, 2, storage_mode='128')
        for index in range(6):
            self.fetch(index*10, [] if index == 5 else self.listings(index))
        now = START+2*SLOT+50
        store = SlotFillStore(self.cache, self.scope, 'visit', 'standard')
        tables = set()

        def authorize(action, table, column, database, trigger):
            if action == sqlite3.SQLITE_READ:
                tables.add(table)
            return sqlite3.SQLITE_OK

        with self.cache._open() as db:
            db.set_authorizer(authorize)
            self.assertEqual(store._choose(db, now, DAY_SECONDS), (START+5*SLOT, 0, True))
        self.assertEqual(tables, {'sqlite_master', 'guide_fill_attempts', 'guide_fill_runs', 'blocks'})
        before = self.cache.path.read_bytes()
        calls = tuple(self.client.calls)
        with patch.object(self.cache, '_space_budget', side_effect=StoragePaused('target')):
            with self.assertRaises(StoragePaused):
                self.fetch(now-START, self.listings(5))
        self.assertEqual(tuple(self.client.calls), calls)
        self.assertEqual(self.cache.path.read_bytes(), before)
