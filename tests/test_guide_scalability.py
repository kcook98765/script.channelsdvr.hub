"""Transactional exact-slot regressions for the local scalability candidate."""
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from channels_dvr.guide_archive_page import ArchiveSource, read_page
from channels_dvr.guide_disk_cache import GuideDiskCache, MAX_ROWS, MAX_SLOT_ROWS, cache_scope
from channels_dvr.guide_fill_store import CADENCE, SlotFillStore
from channels_dvr.guide_limits import SLOT
from channels_dvr.guide_slot_fill import fill_next
from channels_dvr.guide_storage_budget import StoragePaused
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_models import public_channels
from channels_dvr.metadata_repository import load_metadata
from channels_dvr.models import Event
from channels_dvr.normalization import DataState
from channels_dvr.operation_storage import sqlite3
from test_guide_slot_fill import CONFIG, KEY, START, VERSION
from test_metadata_repository import FakeClient, channel, guide


def noop():
    pass


def response(count, start=START, *, overlap=None):
    row = guide(start=start)
    row['Airings'] = [dict(ProgramID='row-%05d' % i, Title='Dense %05d' % i,
                           Time=start + 1000 + i % 100, Duration=80)
                      for i in range(count)]
    if overlap is not None:
        row['Airings'].append(overlap)
    return [row]


class ExpandedSlotTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = directory.name
        self.client = FakeClient()
        self.channels = public_channels(self.client.channels, CONFIG.namespace).items
        self.catalog = VERSION, frozenset((KEY,))
        self.scope = cache_scope(CONFIG, self.client.status, self.catalog[1])
        self.cache = GuideDiskCache(self.profile, 2, storage_mode='128')

    def fill(self, payload, tick=0, owner='first'):
        self.client.windows = [payload]
        return fill_next(self.cache, CONFIG, self.catalog, self.client, START + tick, 0,
                         'low', owner, noop)

    def exact(self, now=START, start=START):
        return self.cache.page(self.scope, start, start + SLOT, now, complete_slot=True)

    def page(self, tick=CADENCE, start=START):
        proof = []
        source = ArchiveSource(self.profile, VERSION, self.channels, START + tick, 2)
        result = read_page(CONFIG, source, start, noop, delivery=proof)
        return result, proof

    def tables(self):
        with self.cache._open() as db:
            return {name for (name,) in db.execute('SELECT name FROM sqlite_master WHERE type=\'table\'')}

    def claim_replacement(self, tick=CADENCE):
        store = SlotFillStore(self.cache, self.scope, 'new', 'low')
        with patch.object(store, '_choose', return_value=(START, 0, False)):
            plan = store.claim(START + tick, 0, 'replacement', noop)
        assert plan is not None
        return store, plan

    def finish_expanded(self, store, plan, check=noop, extra=None):
        now = START + CADENCE
        base = (Event('new-%05d' % i, KEY, START + 1000, START + 1200, 'Replacement')
                for i in range(MAX_ROWS))
        encoded = self.cache.encode_rows(START, START + SLOT, base, now, noop)
        if extra is None:
            extra = (Event('overflow', KEY, START + 1010, START + 1200, 'Overflow'),)
        return store.finish(plan, now, 'expanded', check, encoded=encoded,
                            extra=extra, delivered={(KEY.source_id, KEY.channel_id)})

    def test_bounds_and_browse_authority_through_archive_and_search(self):
        counts = (7999, 8000, 8001, 15001)
        for i, count in enumerate(counts):
            start = START + i * SLOT
            self.fill(response(count, start), i * CADENCE)
            self.assertEqual(len(self.exact(START + i * CADENCE, start)), count)
        (events, horizon), proof = self.page(3 * CADENCE)
        # The fourth slot cannot fit the 32,000 work budget. Browse it by starting there.
        self.assertEqual(horizon, (START, START + 3 * SLOT))
        self.assertEqual(len(events), sum(counts[:3]))
        self.assertEqual(len(proof), 3)
        (tail, _), proof = self.page(3 * CADENCE, START + 3 * SLOT)
        self.assertEqual(len(tail), 15001)
        self.assertTrue(all(not event.action_qualified for event in events + tail))
        self.assertEqual(proof[0].delivered, frozenset((KEY,)))
        matches, more, covered = self.cache.search_with_coverage(
            self.scope, 'Dense 15000', START + 3 * CADENCE, fill_slots=True)
        self.assertEqual((len(matches), more, covered), (1, False, 4))

    def test_overflow_art_round_trips_and_populated_refresh_cascades(self):
        rows = response(8001)
        poster = 'https://tmsimg.fancybits.co/assets/p123.jpg'
        rows[0]['Airings'][-1]['Image'] = poster
        self.fill(rows)
        with self.cache._open() as db:
            self.assertEqual(db.execute(
                'SELECT p.poster FROM guide_programme_airings a JOIN guide_programmes p ON p.id=a.programme '
                'WHERE a.part=1').fetchall(), [(poster,)])
        (events, _), _ = self.page(0)
        self.assertEqual(events[-1].archive_art, poster)
        store, plan = self.claim_replacement()
        now = START + CADENCE
        event = Event('ordinary', KEY, START + 1100, START + 1200, 'Ordinary')
        encoded = self.cache.encode_rows(START, START + SLOT, (event,), now, noop)
        self.assertTrue(store.finish(plan, now, 'listings', noop, encoded=encoded,
                                     delivered={(KEY.source_id, KEY.channel_id)}))
        self.assertEqual(self.exact(now)[0][2], 'ordinary')
        with self.cache._open() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM guide_programme_airings WHERE part=1').fetchone(), (0,))
            self.assertEqual(db.execute('SELECT count(*) FROM guide_programmes').fetchone(), (1,))
            self.assertEqual(db.execute('SELECT count(*) FROM guide_slot_delivery').fetchone(), (0,))
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_limit_and_changed_retry_remain_incomplete_until_recovered(self):
        oversized = response(MAX_SLOT_ROWS + 1)
        self.fill(oversized)
        self.fill(response(1, START + SLOT), CADENCE)
        self.assertIsNone(self.exact(START + CADENCE))
        (events, _), proof = self.page()
        self.assertEqual([e.start for e in events], [START + SLOT + 1000])
        self.assertEqual([w.start for w in proof], [START + SLOT])
        foreground = FakeClient()
        foreground.windows = [oversized, [], [], []]
        snapshot = load_metadata(foreground, time_s=START, guide_windows=4)
        self.assertEqual(snapshot.events.state, DataState.READY)
        self.assertEqual(len(snapshot.events.items), MAX_SLOT_ROWS + 1)
        with patch.object(SlotFillStore, '_bounds', return_value=(START, START + 2 * SLOT)):
            _, progress, _ = self.fill(MetadataError('network_error'), 60)
            self.assertEqual(progress.pending, 1)
            _, progress, _ = self.fill(response(8001), 180, owner='second')
        self.assertEqual((progress.available, progress.failed), (2, 0))
        self.assertEqual(len(self.exact(START + 180)), 8001)

    def test_long_repeat_across_parts_and_slots_and_contradiction(self):
        long = dict(ProgramID='overlap', Time=START + 1300, Duration=1200, Title='Overlap')
        first = response(8000, overlap=long)
        first[0]['Airings'].append(first[0]['Airings'][0])
        self.fill(first)
        second = response(8000, START + SLOT, overlap=long)
        self.fill(second, CADENCE)
        (events, _), proof = self.page()
        self.assertEqual(sum(e.id == 'overlap' for e in events), 1)
        self.assertEqual(len(events), 16001)
        self.assertTrue(all(not row.suppressed for row in proof))
        third = response(8000, START + 2 * SLOT, overlap=dict(long, Time=START + 1300, Duration=2600,
                                                               Title='Disagrees'))
        self.fill(third, 2 * CADENCE)
        (events, _), proof = self.page(2 * CADENCE)
        self.assertFalse(any(e.id == 'overlap' for e in events))
        self.assertTrue(all(row.suppressed == frozenset((KEY,)) for row in proof))

    def test_unknown_duration_keeps_positive_rows_without_complete_coverage(self):
        unknown = dict(ProgramID='unknown-duration', Time=START+500, Title='Unknown end')
        self.fill(response(1, overlap=unknown))
        self.assertIsNone(self.exact())
        (events, _), proof = self.page(0)
        self.assertEqual([event.id for event in events], ['row-00000'])
        self.assertEqual(proof[0].gap_label((KEY,)), 'guide_gap_unusable')

        next_slot = START + SLOT
        self.fill(response(8001, next_slot, overlap=dict(unknown, Time=next_slot+500)), CADENCE)
        self.assertIsNone(self.exact(START + CADENCE, next_slot))
        self.assertIsNone(self.page(CADENCE, next_slot)[0])

    def test_transaction_failure_and_stale_claim_keep_previous_observation(self):
        self.fill(response(1))
        store, plan = self.claim_replacement()
        before = self.exact(START + CADENCE)

        def injected(exc):
            yield Event('overflow', KEY, START + 1010, START + 1200, 'Overflow')
            raise exc

        with self.assertRaisesRegex(ValueError, 'serialization'):
            self.finish_expanded(store, plan, extra=injected(ValueError('serialization')))
        with self.assertRaises(StoragePaused) as failure:
            self.finish_expanded(store, plan, extra=injected(sqlite3.OperationalError('database or disk is full')))
        self.assertEqual(failure.exception.reason, 'full')

        def cancelled():
            raise InterruptedError('after base write')

        def cancelled_extra():
            cancelled()
            yield

        with self.assertRaises(InterruptedError):
            self.finish_expanded(store, plan, extra=cancelled_extra())
        self.assertEqual(self.exact(START + CADENCE), before)
        self.assertNotIn('guide_slot_extra', self.tables())
        with patch.object(store, '_choose', return_value=(START, 0, False)):
            store.claim(START + 2 * CADENCE, 0, 'superseded', noop)
        self.assertFalse(self.finish_expanded(store, plan))
        self.assertEqual(self.exact(START + 2 * CADENCE), before)

    def test_reader_sees_committed_slot_during_overflow_and_reread_sees_new_slot(self):
        self.fill(response(1))
        store, plan = self.claim_replacement()
        previous = self.exact(START + CADENCE)

        def extra():
            self.assertEqual(self.exact(START + CADENCE), previous)
            yield Event('overflow', KEY, START + 1010, START + 1200, 'Overflow')

        self.assertTrue(self.finish_expanded(store, plan, extra=extra()))
        self.assertEqual(len(self.exact(START + CADENCE)), 8001)

    def test_expanded_slot_rejects_future_stale_and_other_scope(self):
        self.fill(response(8001), CADENCE)
        self.assertIsNone(self.exact(START))
        self.assertIsNone(self.exact(START + 2 * 86400 + 1))
        self.assertIsNone(self.cache.page('0' * 64, START, START + SLOT, START + CADENCE,
                                          complete_slot=True))
        self.assertEqual(len(self.exact(START + CADENCE)), 8001)

    @unittest.skipUnless(hasattr(os, 'fork'), 'Unix process exit and SQLite recovery')
    def test_process_exit_during_expanded_transaction_recovers_without_staging(self):
        self.fill(response(2))
        store, plan = self.claim_replacement()
        previous = self.exact(START + CADENCE)
        child = os.fork()
        if child == 0:
            try:
                def extra():
                    for i in range(256):
                        yield Event('extra-%d' % i, KEY, START + 1010, START + 1200,
                                    'Overflow', 'x' * 3000)
                    os._exit(81)
                self.finish_expanded(store, plan, extra=extra())
            finally:
                os._exit(82)
        self.assertEqual(os.waitpid(child, 0)[1], 81 << 8)
        journal = self.cache.path.with_name(self.cache.path.name + '-journal')
        self.assertTrue(journal.is_file())
        # Cold validation must finish guarded journal recovery before exposing rows.
        self.assertEqual(self.exact(START + 2 * CADENCE), previous)
        # Re-enter the real idle fill path on a new cache object and advance its clock.
        self.cache = GuideDiskCache(self.profile, 2, storage_mode='128')
        self.assertEqual(self.fill(response(1, START + SLOT), 2 * CADENCE)[0], START + SLOT)
        with self.cache._open() as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone(), ('ok',))
        self.assertEqual(self.exact(START + 2 * CADENCE), previous)
        self.assertNotIn('guide_slot_extra', self.tables())
        self.assertFalse(journal.exists())


if __name__ == '__main__':
    unittest.main()
