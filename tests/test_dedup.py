"""Normalized Guide storage regressions using the pinned provider adapter."""
from dataclasses import replace
from errno import ENOSPC
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from channels_dvr import guide_programme_store as programmes
from channels_dvr import guide_storage_budget as storage
from channels_dvr.guide_archive_page import ArchiveSource, prefer_saved_preview, read_page
from channels_dvr.guide_delivery import GuideDelivery
from channels_dvr.guide_disk_cache import GuideDiskCache, cache_scope
from channels_dvr.guide_fill_store import SlotFillStore
from channels_dvr.guide_limits import SLOT
from channels_dvr.guide_slot_fill import fill_next
from channels_dvr.metadata_models import GuideChannelLookup, public_channels
from channels_dvr.models import Channel, ChannelKey, Event
from channels_dvr.operation_storage import sqlite3
from test_guide_slot_fill import CONFIG, START, VERSION
from test_metadata_repository import FakeClient, channel


def noop():
    pass


class ProgrammeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.profile = work.name
        self.cache = GuideDiskCache(work.name, 2, storage_mode='128')
        self.a = ChannelKey(CONFIG.namespace, 'first', '001')
        self.b = replace(self.a, channel_id='002')
        self.c = replace(self.a, source_id='second')
        self.keys = (self.a, self.b, self.c)
        self.scope = cache_scope(CONFIG, self.client().status, self.keys)

    def client(self):
        return FakeClient()

    def store(self, scope=None):
        return SlotFillStore(self.cache, scope or self.scope, 'study', 'default')

    def commit(self, rows, tick=0, scope=None):
        store = self.store(scope)
        now = START+tick
        plan = store.claim(now, 0, str(tick), noop)
        self.assertIsNotNone(plan)
        proof = GuideDelivery(plan.start, plan.start+SLOT, frozenset(self.keys), frozenset())
        encoded = self.cache.encode_rows(plan.start, plan.start+SLOT, rows, now, noop, revisions=True,
                                         delivery=(proof,))
        self.assertTrue(store.finish(plan, now, 'listings', noop, encoded=encoded))
        return plan.start

    def page(self, now=0, begin=START, *, scope=None, width=SLOT, proof=None, art=False):
        return self.cache.page(scope or self.scope, begin, begin+width, START+now,
                               fill_slots=True, include_art=art, delivery=proof)

    def test_collision_source_scope_exact_rows_and_full_search(self):
        first = Event('reused', self.a, START, START+2*SLOT, 'CAFÉ Night', 'The harbor')
        with patch.object(programmes, '_fingerprint', return_value=b'same hash'):
            self.commit([first, replace(first, channel=self.b), replace(first, channel=self.c)])
            sequel = replace(first, start=START+SLOT, end=START+2*SLOT,
                             title='Café Night', description='The old library')
            self.commit([first, replace(first, channel=self.b), replace(first, channel=self.c), sequel], 10)
            self.commit([first], 20, 'f'*64)
        self.assertEqual(len(self.page(10, width=2*SLOT)), 4)
        self.assertEqual(self.page(20, scope='f'*64)[0][:5], ('first', '001', 'reused', START, START+2*SLOT))
        found, more, covered = self.cache.search_with_coverage(
            self.scope, 'cafe\u0301 NIGHT', START+10, fill_slots=True)
        self.assertEqual([(r[0], r[1], r[3]) for r in found],
                         [('first', '001', START), ('first', '002', START),
                          ('second', '001', START), ('first', '001', START+SLOT)])
        self.assertEqual((more, covered), (False, 2))
        self.assertEqual(len(self.cache.search_with_coverage(
            self.scope, 'old library', START+10, fill_slots=True)[0]), 1)
        with self.cache._open() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM guide_programmes').fetchone(), (4,))
            self.assertEqual(db.execute('SELECT count(*) FROM guide_programme_airings').fetchone(), (8,))
            self.assertEqual(db.execute('SELECT count(DISTINCT fingerprint) FROM guide_programmes').fetchone(), (1,))
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_serialized_episode_and_artwork_revisions_do_not_leak_into_archive_authority(self):
        client = FakeClient()
        base = dict(ProgramID='fixed', Time=START+100, Duration=2*SLOT, Title='Regional Digest',
                    Summary='The harbor', EpisodeID='episode', SeriesID='series', SeasonNumber=2,
                    EpisodeNumber=3, PartNumber=1, EpisodeDetail='chapter', EpisodeTitle='Part One',
                    Image='/art/a.jpg')
        changes = (
            {}, {}, {'Title': 'REGIONAL DIGEST'}, {'Summary': 'The library'}, {'EpisodeID': 'other'},
            {'SeriesID': 'other'}, {'SeasonNumber': 3}, {'EpisodeNumber': 7}, {'PartNumber': 2},
            {'EpisodeDetail': 'other'}, {'EpisodeTitle': 'Part Two'}, {'Image': '/art/b.jpg'},
        )
        same_source = [dict(channel(), id=str(i), source_id='source') for i in range(len(changes))]
        client.channels = same_source
        lineup = public_channels(client.channels, CONFIG.namespace).items
        keys = frozenset(c.key for c in lineup)
        scope = cache_scope(CONFIG, client.status, keys)
        rows = [dict(Channel=dict(DeviceID=item['source_id'], ChannelID=item['id'], Station='station'),
                     Airings=[dict(base, **change)]) for item, change in zip(same_source, changes)]
        client.windows = [rows]
        fill_next(self.cache, CONFIG, (VERSION, keys), client, START, 0, 'default', 'new', noop)
        with self.cache._open() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM guide_programmes').fetchone(), (11,))
        result, horizon = read_page(CONFIG, ArchiveSource(self.profile, VERSION, lineup, START), START, noop)
        self.assertEqual(len(result), 12)
        self.assertEqual(horizon[0], START)
        self.assertTrue(all(not e.action_qualified and not e.episode_title and e.facts.episode is None
                            for e in result))
        self.assertEqual({e.archive_art for e in result}, {'/art/a.jpg', '/art/b.jpg'})
        fresh = GuideChannelLookup.from_channels(lineup, CONFIG.namespace).window(
            rows, START, require_station=True)
        self.assertTrue(all(e.action_qualified for e in fresh.items))
        self.assertTrue(fresh.items)

    def test_conflicting_known_overlap_suppresses_view_but_keeps_each_observation(self):
        first = Event('p', self.a, START, START+2*SLOT, 'Title', 'Same',
                      archive_episode=(('EpisodeID', 'first'),))
        self.commit([first])
        self.commit([replace(first, archive_episode=(('EpisodeID', 'second'),))], 10)
        self.assertEqual(len(self.page(10)), 1)
        self.assertEqual(len(self.page(10, START+SLOT)), 1)
        self.assertEqual(self.page(10, width=2*SLOT), ())
        inventory = tuple(Channel(key, key.channel_id, 'Synthetic') for key in self.keys)
        snapshot = SimpleNamespace(channels=SimpleNamespace(items=inventory), version=VERSION,
                                   fetched_at=START+10, horizon=(START, START+2*SLOT),
                                   events=SimpleNamespace(counts=()))
        self.assertEqual(prefer_saved_preview(CONFIG, self.profile, snapshot, (), noop), ())
        with self.cache._open() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM guide_programmes').fetchone(), (2,))

    def test_normalized_overflow_art_and_replacement_cleanup(self):
        from test_guide_scalability import ExpandedSlotTests, response

        fixture = ExpandedSlotTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        payload = response(8001)
        poster = '/posters/tail.jpg'
        payload[0]['Airings'][-1]['Image'] = poster
        fixture.fill(payload)
        with fixture.cache._open() as db:
            self.assertEqual(db.execute(
                'SELECT p.poster FROM guide_programme_airings a JOIN guide_programmes p ON p.id=a.programme '
                'WHERE a.part=1').fetchall(), [(poster,)])
        (events, _), proof = fixture.page(0)
        self.assertEqual((len(events), events[-1].archive_art, len(proof)), (8001, poster, 1))
        by_key = replace(ArchiveSource(fixture.profile, VERSION, fixture.channels, START),
                         viewport_keys=(fixture.channels[0].key,))
        self.assertEqual(read_page(CONFIG, by_key, START, noop)[0], events)
        self.assertEqual(read_page(CONFIG, replace(by_key, viewport_keys=()), START, noop)[0], ())
        store, plan = fixture.claim_replacement()
        event = Event('new', fixture.channels[0].key, START+1000, START+1100, 'New')
        encoded = fixture.cache.encode_rows(START, START+SLOT, [event], START+10, noop, revisions=True)
        key = event.channel.source_id, event.channel.channel_id
        self.assertTrue(store.finish(plan, START+10, 'listings', noop, encoded=encoded, delivered={key}))
        with fixture.cache._open() as db:
            self.assertEqual(db.execute('SELECT program FROM guide_programmes').fetchall(), [('new',)])
            self.assertEqual(db.execute('SELECT count(*) FROM guide_slot_delivery').fetchone(), (0,))
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_one_expired_slot_retires_only_last_reference(self):
        first = Event('p', self.a, START, START+2*SLOT, 'Shared', 'Repeat')
        self.commit([first, replace(first, id='only-first')])
        self.commit([first], 10)
        self.commit([replace(first, id='future', start=START+2*SLOT, end=START+3*SLOT)], 20)
        store = self.store()
        for now, expected in ((START+SLOT, [('future',), ('p',)]),
                              (START+2*SLOT, [('future',)])):
            self.assertIsNotNone(store.claim(now, 0, str(now), noop))
            with self.cache._open() as db:
                self.assertEqual(db.execute('SELECT program FROM guide_programmes ORDER BY program').fetchall(),
                                 expected)
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_storage_retry_reclaim_respects_normalized_airing_still_in_progress(self):
        crossing = Event('long', self.a, START, START+2*SLOT, 'Crossing slot boundary')
        self.commit([crossing])
        self.assertFalse(self.store().reclaim_expired(START+SLOT, noop))
        self.assertTrue(self.store().reclaim_expired(START+2*SLOT, noop))
        with self.cache._open() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM guide_programmes').fetchone(), (0,))
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_sqlite_full_os_reserve_and_os_errno_keep_previous_slot(self):
        old = Event('before', self.a, START, START+SLOT, 'Saved')
        self.commit([old])
        store = self.store()
        with patch.object(store, '_choose', return_value=(START, 0, False)):
            plan = store.claim(START+10, 0, 'failure', noop)
        new = [replace(old, id='new-{}'.format(i), description='x'*3000) for i in range(300)]
        rows = self.cache.encode_rows(START, START+SLOT, new, START+10, noop, revisions=True)
        roomy = (512*1024**3, 256*1024**3)
        used = self.cache.path.stat().st_size
        caps = []
        for mode in ('sqlite', 'reserve', 'errno'):
            with self.subTest(mode=mode):
                def check():
                    if mode == 'errno':
                        raise OSError(ENOSPC, 'No space left on device')

                original = self.cache._space_budget

                def budget(*args, **kwargs):
                    result, space = original(*args, **kwargs)
                    return (replace(result, target=used+4096) if mode == 'sqlite' else result), space

                spaces = [roomy, roomy, roomy, (roomy[0], 0)]
                with patch.object(self.cache, '_space_budget', side_effect=budget), patch.object(
                        storage, 'profile_space', side_effect=spaces if mode == 'reserve' else None,
                        return_value=roomy), self.assertRaises(storage.StoragePaused) as error:
                    if mode == 'errno':
                        original_store = self.cache.store_rows

                        def store_then_fail(*args):
                            original_store(*args)
                            check()

                        with patch.object(self.cache, 'store_rows', side_effect=store_then_fail):
                            store.finish(plan, START+10, 'listings', noop, encoded=rows,
                                         delivered={('first', '001')})
                    else:
                        store.finish(plan, START+10, 'listings', noop, encoded=rows,
                                     delivered={('first', '001')})
                if mode == 'sqlite':
                    sqlite_error = error.exception.__context__
                    self.assertIsInstance(sqlite_error, sqlite3.Error)
                    self.assertEqual(getattr(sqlite_error, 'sqlite_errorcode', 13) & 255, 13)
                caps.append(error.exception.reason)
                self.assertEqual(self.page(10)[0][2], 'before')
                with self.cache._open() as db:
                    self.assertEqual(db.execute('PRAGMA quick_check').fetchone(), ('ok',))
        self.assertEqual(caps, ['full', 'low', 'full'])


if __name__ == '__main__':
    unittest.main()
