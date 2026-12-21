"""Synthetic native all-source replies and their exact-slot persistence."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from channels_dvr import cache_lifecycle
from channels_dvr.guide_archive_page import ArchiveSource, read_page
from channels_dvr.guide_coverage_status import read_coverage
from channels_dvr.guide_disk_cache import GuideDiskCache, cache_scope
from channels_dvr.guide_fill_store import CADENCE
from channels_dvr.guide_limits import SLOT
from channels_dvr.guide_slot_fill import fill_next
from channels_dvr.guide_sync_report import GuideRequestTiming, GuideSyncHistory
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_models import public_channels
from channels_dvr.metadata_repository import load_metadata
from channels_dvr.operation_storage import sqlite3
from test_guide_slot_fill import CONFIG, START, VERSION
from test_metadata_repository import FakeClient, channel


def lineup():
    def rows(source, numbers, hidden=False):
        return [dict(channel(source, hidden=hidden), id=str(number), number=str(number))
                for number in numbers]

    delivered = rows('primary', range(1, 472)) + rows('alternate', range(1, 28))
    omitted = rows('alternate', range(28, 55)) + rows('primary', range(472, 496))
    hidden = rows('hidden', (496, 497), hidden=True)
    return delivered, omitted, hidden


def guide_json(rows, start):
    reply = [
        {'Channel': {'DeviceID': row['source_id'], 'ChannelID': row['id'], 'Number': row['number']},
         'Airings': [] if row['id'] == '471' else [
             {'ProgramID': 'show-' + row['id'], 'Title': 'Fixture ' + row['id'],
              'Time': start + 15, 'Duration': SLOT - 15}]}
        for row in rows
    ]
    return json.loads(json.dumps(reply))


class NativeGuideOmissionTests(unittest.TestCase):
    def setUp(self):
        profile = TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        self.profile = Path(profile.name)
        self.cache = GuideDiskCache(profile.name, 2, storage_mode='128')
        self.delivered, self.omitted, self.hidden = lineup()
        self.client = FakeClient()
        self.client.channels = self.delivered + self.omitted + self.hidden
        self.channels = public_channels(self.client.channels, CONFIG.namespace).items
        self.keys = frozenset(channel.key for channel in self.channels)
        self.scope = cache_scope(CONFIG, self.client.status, self.keys)
        self.history = GuideSyncHistory()
        # Two adjacent windows exercise normal slot selection without seeding
        # receipts by hand or waiting for a whole simulated two-day fill.
        bounds = patch('channels_dvr.guide_fill_store.browse_until', return_value=START + 2*SLOT)
        bounds.start()
        self.addCleanup(bounds.stop)

    def slot(self, tick, reply, interval=0):
        self.client.windows = [reply]
        return fill_next(self.cache, CONFIG, (VERSION, self.keys), self.client, START+tick,
                         interval, 'standard', 'active', lambda: None, report=self.history.idle)

    def coverage(self, tick):
        return read_coverage(self.cache, self.scope, 'active', START+tick, (), None)

    def archived(self, tick, start=START):
        source = ArchiveSource(str(self.profile), VERSION, self.channels, START+tick, 2)
        delivery = []
        events, horizon = read_page(CONFIG, source, start, lambda: None, delivery=delivery)
        return events, horizon, delivery

    def test_exact_delivery_reopens_and_normal_refresh_can_return_omissions(self):
        base = self.delivered + self.hidden
        first = guide_json(base, START)
        all_numbers = {channel.number for channel in self.channels}
        native_numbers = {entry['Channel']['Number'] for entry in first
                          if entry['Channel']['DeviceID'] != 'hidden'}
        self.assertEqual((len(self.keys), len(first), len(self.hidden), len(self.omitted)), (549, 500, 2, 51))
        self.assertEqual((len(native_numbers), len(all_numbers-native_numbers)), (471, 24))
        self.assertEqual(self.slot(0, first)[0], START)
        self.assertEqual(self.slot(CADENCE, guide_json(base, START+SLOT))[0], START+SLOT)
        self.cache = GuideDiskCache(str(self.profile), 2, storage_mode='128')

        coverage = self.coverage(CADENCE)
        self.assertEqual((coverage.saved, coverage.native, coverage.empty, coverage.retry), (2, 2, 0, 0))
        output = self.history.text()
        self.assertIn('matched visible channel/source keys 498/549 · omitted visible keys 51', output)
        self.assertIn('rows saved', output)
        self.assertNotIn('Pending retry', output)
        events, _, evidence = self.archived(CADENCE)
        self.assertEqual([len(window.delivered) for window in evidence], [498, 498])
        by_exact = {(key.source_id, key.channel_id): key for key in evidence[0].delivered}
        self.assertEqual(evidence[0].gap_label((by_exact['primary', '471'],)), 'no_listing')
        unseen = next(key for key in self.keys if key.channel_id == '472')
        self.assertEqual(evidence[0].gap_label((unseen,)), 'guide_gap_omitted')
        pair = by_exact['primary', '1'], by_exact['alternate', '1']
        self.assertEqual({e.channel for e in events if e.start == START+15 and e.id == 'show-1'}, set(pair))
        self.assertTrue(all(not event.action_qualified for event in events))
        self.assertEqual(self.cache.search_with_coverage(self.scope, 'Fixture 472', START+CADENCE, fill_slots=True),
                         ((), False, 0))

        calls = len(self.client.calls)
        self.assertIsNone(self.slot(119, first, interval=120)[0])
        self.assertIsNone(self.slot(120, first, interval=0)[0])
        self.assertEqual(len(self.client.calls), calls)
        recovered = self.omitted[-1]
        self.assertEqual(self.slot(120, guide_json(base + [recovered], START), interval=120)[0], START)
        events, _, evidence = self.archived(120)
        self.assertEqual([len(window.delivered) for window in evidence], [499, 498])
        recovered_key = next(key for key in self.keys if key.channel_id == recovered['id'])
        self.assertEqual([(event.start, event.end) for event in events if event.channel == recovered_key],
                         [(START+15, START+SLOT)])
        self.assertTrue(all(call[2] == SLOT for call in self.client.calls if call[0] == 'guide'))
        self.assertEqual(self.slot(180, guide_json(base, START+SLOT), interval=120)[0], START+SLOT)
        self.assertEqual(self.slot(240, first, interval=120)[0], START)
        events, _, evidence = self.archived(240)
        self.assertFalse(any(event.channel == recovered_key for event in events))
        self.assertNotIn(recovered_key, evidence[0].delivered)

    def test_explicit_empty_subset_can_revise_previously_populated_slot(self):
        normal = guide_json(self.delivered + self.omitted + self.hidden, START)
        self.slot(0, normal)
        self.slot(CADENCE, guide_json(self.delivered, START+SLOT))
        explicit_empty = guide_json([self.delivered[470]], START)
        self.assertEqual(self.slot(120, explicit_empty, interval=120)[0], START)
        self.assertEqual(self.cache.page(self.scope, START, START+SLOT, START+120, fill_slots=True), ())
        coverage = self.coverage(120)
        self.assertEqual((coverage.saved, coverage.native, coverage.empty, coverage.retry), (2, 2, 0, 0))
        _, _, windows = self.archived(120)
        key, = windows[0].delivered
        self.assertEqual((key.channel_id, windows[0].gap_label((key,))), ('471', 'no_listing'))
        self.slot(180, guide_json(self.delivered, START+SLOT), interval=120)
        self.assertEqual(self.slot(240, [], interval=120)[0], START)
        self.assertEqual((self.coverage(240).native, self.coverage(240).retry), (2, 0))
        self.assertEqual(self.archived(240)[2][0].delivered, {key})

    def test_true_receipt_failures_retain_native_delivery_and_retry(self):
        base = self.delivered + self.hidden
        normal = guide_json(base, START)
        self.slot(0, normal)
        self.slot(CADENCE, guide_json(base, START+SLOT))
        self.client.guide_request_timing = GuideRequestTiming(101, 80, None, 160, False, 'body')
        self.assertEqual(self.slot(120, MetadataError('response_timeout'), interval=120)[0], START)
        self.assertIn('Response body read timed out', self.history.text())
        self.assertEqual((self.coverage(120).native, self.coverage(120).retry), (2, 1))
        self.cache = GuideDiskCache(str(self.profile), 2, storage_mode='128')
        self.assertEqual(len(self.archived(120)[2][0].delivered), 498)
        self.assertEqual(self.slot(180, MetadataError('malformed_json'))[0], START)
        self.assertIn('Data envelope rejected', self.history.text())
        self.assertEqual((self.coverage(180).native, self.coverage(180).reopen), (2, 1))

    def test_unclean_subsets_keep_their_retry_classification(self):
        base = guide_json(self.delivered + self.hidden, START)
        unmatched, invalid, conflict, unknown_end = (deepcopy(base[0]) for _ in range(4))
        unmatched['Channel']['DeviceID'] = 'unknown-source'
        invalid['Airings'] = None
        conflict['Airings'][0]['Title'] = 'Disagreement on the same airing'
        del unknown_end['Airings'][0]['Duration']
        faults = (None, [*base, unmatched], [*base, invalid], [*base, conflict],
                  [unknown_end, *base[1:]], guide_json(self.hidden, START))
        for i, reply in enumerate(faults):
            with self.subTest(case=i), TemporaryDirectory() as profile:
                self.cache = GuideDiskCache(profile, 2, storage_mode='128')
                slot, progress, _ = self.slot(0, reply)
                self.assertEqual((slot, progress.pending, self.coverage(0).native), (START, 1, 0))

    def test_changed_dvr_or_exact_catalog_cannot_publish_native_omissions(self):
        normal = guide_json(self.delivered, START)
        changed = dict(self.client.status, version='changed')
        with patch.object(self.client, 'verify_status', side_effect=[self.client.status, changed]):
            with self.assertRaisesRegex(ValueError, 'identity changed'):
                self.slot(0, normal)
        self.assertEqual((self.coverage(0).saved, self.coverage(0).retry), (0, 0))
        self.client.calls.clear()
        self.client.channels = self.client.channels[:-3]
        with self.assertRaisesRegex(ValueError, 'catalog changed'):
            self.slot(CADENCE, normal)
        self.assertEqual(self.client.calls, [('status', 0, 0), ('channels', 0, 0)])

    def test_overflow_persists_the_same_proof_and_receipt_requires_the_ledger(self):
        subset = guide_json(self.delivered[:15], START)
        with patch('channels_dvr.guide_disk_cache.MAX_DELIVERY_BYTES', 1):
            with self.assertRaisesRegex(ValueError, 'native Guide delivery could not be saved'):
                self.slot(0, subset)
        self.assertEqual((self.coverage(0).saved, self.coverage(0).native), (0, 0))
        with patch('channels_dvr.guide_slot_fill.MAX_ROWS', 10), patch('channels_dvr.guide_disk_cache.MAX_ROWS', 10):
            self.assertEqual(self.slot(CADENCE, subset)[0], START)
        events, _, windows = self.archived(CADENCE)
        self.assertEqual((len(events), len(windows[0].delivered), self.coverage(CADENCE).native), (15, 15, 1))

    def test_write_rollback_and_interrupted_reset_keep_receipts_atomic(self):
        base = self.delivered + self.hidden
        self.slot(0, guide_json(base, START))
        self.slot(CADENCE, guide_json(base, START+SLOT))
        replacement = guide_json(base + self.omitted, START)
        store_rows = self.cache.store_rows

        def fail_after_rows(*args):
            store_rows(*args)
            raise sqlite3.OperationalError('synthetic commit interruption')

        with patch.object(self.cache, 'store_rows', side_effect=fail_after_rows):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'synthetic commit interruption'):
                self.slot(120, replacement, interval=120)
        self.assertIn('cache write failed', self.history.text())
        self.cache = GuideDiskCache(str(self.profile), 2, storage_mode='128')
        self.assertEqual((self.coverage(120).native, len(self.archived(120)[2][0].delivered)), (2, 498))
        self.assertIsNone(self.slot(179, replacement, interval=120)[0])
        self.assertEqual(self.slot(180, replacement, interval=120)[0], START)
        self.assertEqual(self.coverage(180).native, 1)
        cache_lifecycle.mark_reset(self.profile, cache_lifecycle.RESET_GUIDE)
        with self.assertRaises(cache_lifecycle.CacheBlocked):
            self.cache.validate()
        cache_lifecycle.resume_resets(self.profile)
        self.assertFalse(self.cache.path.exists())
        self.assertEqual(self.coverage(180).saved, 0)

    def test_foreground_refresh_revises_live_listings_and_keeps_inventory(self):
        first = guide_json(self.delivered + self.hidden, START)
        alternate = self.omitted[-1]
        for rows, delivered in ((first, 498), (guide_json(self.delivered + [alternate], START), 499), (first, 498)):
            self.client.windows = [rows]
            self.client.pages = [{'items': [], 'total': 0}]
            snapshot = load_metadata(self.client, time_s=START, guide_windows=1)
            self.assertEqual(len(snapshot.channels.items), 549)
            self.assertEqual(len(snapshot.guide_delivery[0].delivered), delivered)
            self.assertEqual(any(e.channel.channel_id == alternate['id'] for e in snapshot.events.items),
                             delivered == 499)
