import tempfile
import unittest
from contextlib import closing
from errno import ENOSPC
from hashlib import sha256
import json
from pathlib import Path
from threading import Event as Signal, get_ident
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree

from channels_dvr.guide_cache_refresh import GuideChannelLookup, IdleGuideCache, refresh_one
from channels_dvr.guide_disk_cache import BLOCK,HORIZON,GuideDiskCache,cache_scope
from channels_dvr import guide_storage_budget as budget
from channels_dvr.operation_storage import sqlite3
from channels_dvr.live_loader import DevelopmentConfig
from channels_dvr.metadata_http import MetadataError
from channels_dvr.models import ChannelKey, Event
from test_metadata_repository import FakeClient, guide

NOW=1_800_000_000
START=NOW-NOW%BLOCK
LANE=ChannelKey('synthetic','source-a','001')
CFG=DevelopmentConfig('http://192.0.2.1:8089',namespace='synthetic')
MIB = budget.MIB
ROOMY = 512 * 1024 * MIB, 256 * 1024 * MIB
_PROBE_PROFILE_SPACE = budget.profile_space


class StorageBudgetTests(unittest.TestCase):
    def setUp(self):
        profile = tempfile.TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        self.store = GuideDiskCache(profile.name)
        self.scope = cache_scope(CFG, FakeClient().status, [LANE])
        self.old = Event('old', LANE, START, START + 1800, 'Verified listing')
        self.space = self.enter_patch(patch.object(budget, 'profile_space', return_value=ROOMY))

    def enter_patch(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def read_old(self, store):
        return store.window(self.scope, START, START + 1800, [('source-a', '001')])

    def seed(self):
        self.store.publish_block(self.scope, START, [self.old], START)

    def test_settings_are_advanced_and_separate_from_the_http_preset(self):
        path = Path(__file__).resolve().parents[1] / 'script.channelsdvr.hub' / 'resources/settings.xml'
        guide_settings = ElementTree.parse(path).find(".//category[@id='guide']")
        setting = guide_settings.find(f".//setting[@id='{budget.SETTING}']")
        self.assertEqual(setting.findtext('default'), 'auto')
        self.assertEqual(setting.findtext('level'), '2')
        self.assertEqual([option.text for option in setting.findall('constraints/options/option')],
                         ['auto', *budget.PRESETS, 'available'])
        self.assertEqual(guide_settings.findtext(".//setting[@id='guide_response_limit']/default"), 'standard')
        for value in ('', None, True, 512, '512 ', 'unlimited'):
            self.assertEqual(budget.storage_mode(value), 'auto')

    def test_auto_and_manual_modes_share_physical_guard(self):
        self.assertEqual(self.store.storage_status().target, 2048 * MIB)
        for mode, target in budget.PRESETS.items():
            store = GuideDiskCache(str(self.store.path.parent), storage_mode=mode)
            self.assertEqual(store.storage_status().target, target)
        available = GuideDiskCache(str(self.store.path.parent), storage_mode='available')
        self.assertGreater(available.storage_status().target, 4 * 1024 * MIB)
        self.space.return_value = 8 * 1024 * MIB, 3 * 1024 * MIB
        auto_target = self.store.storage_status().target
        self.assertGreater(auto_target, 32 * MIB)
        self.assertLess(auto_target, MIB * 128)
        self.assertEqual(auto_target, available.storage_status().target)
        self.space.return_value = 8 * 1024 * MIB, 256 * MIB
        self.assertEqual(available.storage_status().reason, 'low')
        self.assertEqual(available.storage_status().target, 0)

    def test_profile_probe_and_allocation_credit(self):
        profile = self.store.path.parent / 'new-profile'
        with patch.object(budget, 'disk_usage', side_effect=(FileNotFoundError(), OSError(ENOSPC, 'full'))):
            # Exercise the actual function rather than the per-test probe stub.
            self.assertIsNone(_PROBE_PROFILE_SPACE(profile, allow_parent=True))
        with patch.object(budget, 'disk_usage', wraps=budget.disk_usage) as probe:
            self.assertIsNotNone(_PROBE_PROFILE_SPACE(profile, allow_parent=True))
            self.assertEqual([call.args[0] for call in probe.call_args_list], [profile, profile.parent])
        empty = budget.Footprint(0, 0, 0, False)
        allocated = budget.Footprint(40 * MIB, 40 * MIB, 0, False)
        before = budget.storage_budget('auto', empty, (16 * 1024 * MIB, 3 * 1024 * MIB))
        after = budget.storage_budget('auto', allocated, (16 * 1024 * MIB, (3 * 1024 - 40) * MIB))
        self.assertEqual(before.target, after.target)

    def test_unknown_space_keeps_reads_and_warmer_pauses_off_owner(self):
        from channels_dvr.guide_response_ui import diagnostic
        from channels_dvr.ui_text import text

        self.seed()
        owner = get_ident()
        probed = []
        def unknown(profile, **options):
            probed.append((get_ident(), profile))
            return None
        self.space.side_effect = unknown
        client = FakeClient()
        warmer = IdleGuideCache(lambda cfg: client)
        profile = str(self.store.path.parent)
        warmer.tick(1, CFG, profile, START, 86400, storage_mode='available')
        warmer._thread.join(5)
        self.assertFalse(warmer.busy)
        self.assertEqual(warmer.status, 'storage_paused')
        self.assertEqual(client.calls, [])
        report = warmer.storage_report(CFG, profile, 'available')
        self.assertEqual((report.used, report.target, report.reason),
                         (self.store.path.stat().st_size, budget.FALLBACK, 'unknown'))
        self.assertTrue(probed)
        self.assertTrue(all(thread != owner and str(path) == profile for thread, path in probed))
        self.assertIsNone(warmer.storage_report(CFG, profile, '128'))
        self.assertIsNone(warmer.storage_report(CFG, profile + '-different', 'available'))
        self.assertEqual(self.read_old(self.store)[0][5], 'Verified listing')
        window = SimpleNamespace(
            get_setting=lambda key: {budget.SETTING: 'available'}.get(key, ''),
            t=lambda key, **values: text({}, key, **values), _live_session=object(),
            _development_blocked=None, _saved_config=lambda: CFG, _development_config=CFG,
            _guide_runtime=SimpleNamespace(_mode=None, guide_size=None, _disk_cache=warmer,
                                           _disk_profile=profile))
        details = diagnostic(window)
        self.assertIn('Saved Guide storage', details)
        self.assertIn('96.00 MiB target', details)
        self.assertIn('Saving paused', details)
        self.assertNotIn(profile, details)
        self.assertNotIn(CFG.origin, details)

    def test_lowered_target_keeps_real_database_above_legacy_ceiling_readable(self):
        self.seed()
        with closing(sqlite3.connect(self.store.path)) as db, db:
            # Allocate and free pages using the actual current schema.
            db.execute('UPDATE airings SET synopsis=zeroblob(?)', (129 * MIB,))
            db.execute("UPDATE airings SET synopsis=''")
        before = self.store.path.stat().st_size
        self.assertGreater(before, 128 * MIB)
        limited = GuideDiskCache(str(self.store.path.parent), storage_mode='128')
        self.assertEqual(limited.storage_status(), budget.StorageBudget(before, 128 * MIB, 'target'))
        self.assertEqual(limited.page(self.scope, START, START + BLOCK, START)[0][5], 'Verified listing')
        self.assertEqual(limited.search(self.scope, 'verified', START)[0][0][5], 'Verified listing')
        with self.assertRaises(budget.StoragePaused):
            limited.publish_block(self.scope, START + BLOCK, [], START)
        self.assertEqual(limited.path.stat().st_size, before)
        roomy = GuideDiskCache(str(self.store.path.parent), storage_mode='2048')
        with roomy._open(write=True) as db:
            size = db.execute('PRAGMA page_size').fetchone()[0]
            self.assertEqual(db.execute('PRAGMA max_page_count').fetchone()[0], 2048 * MIB // size)
        roomy.publish_block(self.scope, START + BLOCK, [], START)
        self.assertEqual(roomy.coverage(self.scope, START), (START, START + BLOCK))

    def test_commit_rechecks_disk_and_rolls_back_after_journal_write(self):
        self.seed()
        before = self.store.path.read_bytes()
        journal_sizes = []
        journal = self.store.path.with_name(self.store.path.name + '-journal')
        def disk_fills():
            if journal.is_file():
                journal_sizes.append(journal.stat().st_size)
                self.space.return_value = ROOMY[0], 16 * MIB
        with self.assertRaises(budget.StoragePaused) as caught:
            self.store.publish_block(self.scope, START, [], START + 1, disk_fills)
        self.assertEqual(caught.exception.reason, 'low')
        self.assertGreater(journal_sizes[-1], 0)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.read_old(self.store)[0][5], 'Verified listing')

    def test_sqlite_full_during_replacement_retains_good_rows(self):
        self.seed()
        before = self.store.path.read_bytes()
        with patch.dict(budget.PRESETS, {'128': len(before) + 8 * 4096}):
            limited = GuideDiskCache(str(self.store.path.parent), storage_mode='128')
            events = [Event(str(i), LANE, START, START + 1800, 'Replacement', 'x' * 3000)
                      for i in range(256)]
            with self.assertRaises(budget.StoragePaused) as caught:
                limited.publish_block(self.scope, START, events, START + 1)
        self.assertEqual(caught.exception.reason, 'full')
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.read_old(self.store)[0][5], 'Verified listing')
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone(), ('ok',))

    def test_profiles_and_wal_sidecars_are_isolated(self):
        self.seed()
        other = GuideDiskCache(str(self.store.path.parent / 'other-profile'), storage_mode='available')
        self.assertIsNone(self.read_old(other))
        self.assertFalse(other.path.parent.exists())
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
            with db:
                db.execute('UPDATE airings SET title=?', ('Verified WAL listing',))
            paths = [self.store.path, *(self.store.path.with_name(self.store.path.name + suffix)
                                       for suffix in ('-wal', '-shm'))]
            report = self.store.storage_status()
            self.assertEqual(report.used, sum(path.stat().st_size for path in paths))
            self.assertEqual(report.reason, 'unavailable')
            with self.assertRaises(budget.StoragePaused):
                self.store.publish_block(self.scope, START, [], START + 1)
            self.assertEqual(self.read_old(self.store)[0][5], 'Verified WAL listing')
        self.assertEqual(self.store.storage_status().reason, 'unavailable')
        self.assertFalse(other.path.exists())

    def test_foreground_cache_miss_uses_browse_only_preview_when_writes_pause(self):
        from channels_dvr.guide_archive_page import ArchiveSource, fill_page
        from channels_dvr.models import Channel

        self.seed()
        self.space.return_value = None
        miss = START + BLOCK
        source = ArchiveSource(str(self.store.path.parent), FakeClient().status['version'],
                               (Channel(LANE, '7.1', 'Fixture'),), START, storage_mode='128')
        client = FakeClient()
        client.windows = [[guide(start=miss, title='Live preview')], [], [], []]
        events, horizon = fill_page(CFG, source, miss, lambda cfg: client, lambda: None)
        self.assertEqual(horizon, (miss, miss + 4 * 1800))
        self.assertEqual([(event.title, event.action_qualified) for event in events],
                         [('Live preview', False)])
        self.assertEqual(self.store.coverage(self.scope, START), (START,))
        self.assertEqual(self.read_old(self.store)[0][5], 'Verified listing')


class RollingCacheTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=GuideDiskCache(tmp.name)
        self.scope=cache_scope(CFG,FakeClient().status,[LANE])

    def test_small_first_and_coverage_distinguishes_missing(self):
        client=FakeClient()
        client.windows=[[guide(start=START,title='First block')]]
        self.assertEqual(refresh_one(self.store,CFG,client,START),(self.scope,START))
        channels=[('source-a','001')]
        self.assertEqual(self.store.window(self.scope,START,START+1800,channels)[0][5],'First block')
        self.assertIsNone(self.store.window(self.scope,START+BLOCK-1800,START+BLOCK+1800,channels))
        client.windows=[[]]
        self.assertEqual(refresh_one(self.store,CFG,client,START),(self.scope,START+BLOCK))
        self.assertEqual(self.store.window(self.scope,START+BLOCK,START+BLOCK+1800,channels),())
        self.assertIsNone(self.store.window('f'*64,START,START+1800,channels))

    def test_legacy_station_filtered_scope_misses_then_roundtrips_read_only_airings(self):
        from channels_dvr.guide_archive_page import ArchiveSource, read_page
        from channels_dvr.metadata_models import public_channels
        from test_metadata_repository import channel

        client = FakeClient()
        client.channels = [channel(station=''), channel('source-b', station=None), channel('mapped'),
                           channel('hidden', hidden=True, station='')]
        channels = public_channels(client.channels, CFG.namespace).items
        ids = sorted((c.key.source_id, c.key.channel_id) for c in channels)
        old_parts = CFG.origin, CFG.namespace, client.status['version'], ids
        old_scope = sha256(json.dumps(old_parts, separators=(',', ':')).encode()).hexdigest()
        self.store.publish_block(old_scope, START, [], START)
        before = self.store.path.read_bytes()
        source = ArchiveSource(str(self.store.path.parent), client.status['version'], channels, START)
        self.assertIsNone(read_page(CFG, source, START, lambda: None))
        self.assertEqual(self.store.path.read_bytes(), before)

        client.windows = [[guide(start=START, station='', title='Fixture blank'),
                           guide('source-b', start=START, station=None, title='Fixture omitted'),
                           guide('mapped', start=START, title='Fixture mapped'),
                           guide('hidden', start=START, station='', title='Fixture hidden')]]
        scope, block = refresh_one(self.store, CFG, client, START, preferred=START)
        self.assertEqual(block, START)
        self.assertNotEqual(scope, old_scope)
        self.assertEqual(self.store.coverage(old_scope, START), ())
        events, _ = read_page(CFG, source, START, lambda: None)
        self.assertEqual({(e.channel.source_id, e.id, e.title, e.action_qualified) for e in events},
                         {('source-a', 'program', 'Fixture blank', False),
                          ('source-b', 'program', 'Fixture omitted', False),
                          ('mapped', 'program', 'Fixture mapped', False)})
        new_store = GuideDiskCache(str(self.store.path.parent))
        rows, more, coverage = new_store.search_with_coverage(scope, 'Fixture', START)
        self.assertEqual({row[:2] for row in rows}, set(ids))
        self.assertFalse(more)
        self.assertEqual(coverage, 1)
        other_config = DevelopmentConfig('http://192.0.2.2:8089', namespace=CFG.namespace)
        self.assertIsNone(read_page(other_config, source, START, lambda: None))

    def test_conflicts_use_a_separate_archive_scope_without_ambiguous_rows(self):
        from test_metadata_repository import channel
        client = FakeClient()
        clean, suspect = channel(), channel('other')
        client.channels = [clean, suspect, dict(suspect, station_id='changed')]
        client.windows = [[guide(start=START), guide('other', start=START)]]
        old_key = ChannelKey('synthetic', 'other', '001')
        old_scope = cache_scope(CFG, client.status, [LANE, old_key])
        self.store.publish_block(old_scope, START,
                                 [Event('old', old_key, START, START+1800, 'Old scope')], START)
        self.assertEqual(refresh_one(self.store, CFG, client, START), (self.scope, START))
        entries = self.store.window(self.scope, START, START+1800, [('source-a','001'), ('other','001')])
        self.assertEqual([entry[:2] for entry in entries], [('source-a','001')])

    def test_cached_poster_is_exact_bounded_and_persists_without_image_requests(self):
        from channels_dvr.guide_archive_page import ArchiveSource, read_page
        from channels_dvr.models import Channel
        from channels_dvr.operation_storage import sqlite3
        g = guide(start=START, duration=1800)
        g['Airings'][0]['Image'] = 'https://images.example/cache.jpg'
        signed = guide(start=START+1800, duration=1800)
        signed['Airings'][0]['Image'] = 'https://images.example/hidden.jpg?secret=x'
        action = guide(start=START+3600, duration=1800)
        action['Airings'][0]['Image'] = '/dvr/files/1/hls'
        client=FakeClient()
        client.windows=[[g, signed, action]]
        refresh_one(self.store,CFG,client,START)
        source=ArchiveSource(str(self.store.path.parent), client.status['version'],
                             (Channel(LANE,'07.1','Synthetic'),), START)
        def art():
            events, _ = read_page(CFG,source,START,lambda:None)
            return {e.start:e.archive_art for e in events}
        self.assertEqual(art(), {START:'https://images.example/cache.jpg',
                                 START+1800:'', START+3600:''})
        self.assertNotIn(b'secret=x', self.store.path.read_bytes())
        # The same format tag with a missing required table is invalid.
        with sqlite3.connect(self.store.path) as db:
            db.execute('DROP TABLE airing_art')
        self.assertIsNone(read_page(CFG, source, START, lambda: None))
        self.assertFalse(self.store.path.exists())
        with self.store._open(write=True) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM airing_art').fetchone(), (0,))

    def test_two_weeks_roll_and_refresh_changed_schedule(self):
        for dt in range(0,HORIZON,BLOCK):
            item=Event('p',LANE,START+dt,START+dt+1800,'Fixture day ten' if dt==10*86400 else 'Regular')
            self.store.publish_block(self.scope,START+dt,[item],START)
        self.assertEqual(len(self.store.coverage(self.scope,START)),56)
        self.assertIsNone(self.store.next_block(self.scope,START))
        self.assertEqual(self.store.search(self.scope,'day ten',START)[0][0][3],START+10*86400)
        tomorrow=START+86400
        for dt in range(0,86400,BLOCK):
            b=START+HORIZON+dt
            self.assertEqual(self.store.next_block(self.scope,tomorrow),b)
            self.store.publish_block(self.scope,b,[],tomorrow)
        self.assertEqual(self.store.coverage(self.scope,tomorrow)[0],tomorrow)
        self.assertEqual(self.store.next_block(self.scope,tomorrow),tomorrow)
        self.store.publish_block(self.scope,tomorrow,[Event('new',LANE,tomorrow,tomorrow+1800,'Revised')],tomorrow)
        self.assertEqual(self.store.search(self.scope,'Revised',tomorrow)[0][0][-1],'Revised')
        self.assertEqual(self.store.next_block(self.scope,tomorrow),tomorrow+BLOCK)

    def test_rollback_on_final_cancellation_and_old_writer(self):
        old=Event('p',LANE,START,START+1800,'Last good')
        self.store.publish_block(self.scope,START,[old],START+1)
        calls=[]
        def check():
            calls.append(True)
            if len(calls)==3:
                raise RuntimeError('cancelled')
        with self.assertRaises(RuntimeError):
            self.store.publish_block(self.scope,START,[Event('new',LANE,START,START+1800,'Rollback')],START+2,check)
        with self.assertRaises(ValueError):
            self.store.publish_block(self.scope,START,[],START)
        self.assertTrue(self.store.search(self.scope,'Last good',START+1)[0])
        self.assertFalse(self.store.search(self.scope,'Rollback',START)[0])

    def test_block_split_and_exact_search_overlap(self):
        client=FakeClient()
        e=guide(start=START+1800,title='Contains % percent')
        client.windows=[MetadataError('response_too_large')]+[
            [e] if 1<=i<5 else [] for i in range(12)]
        with patch.object(GuideChannelLookup,'from_channels',wraps=GuideChannelLookup.from_channels) as join:
            self.assertEqual(refresh_one(self.store,CFG,client,START)[1],START)
        self.assertEqual(join.call_count,1)
        self.assertEqual(len(client.calls),16)
        self.assertEqual(len(self.store.search(self.scope,'%',START)[0]),1)
        self.assertFalse(self.store.search(self.scope,"x' OR 1=1 --",START)[0])

    def test_dense_rolling_cache_avoids_futile_six_hour_request(self):
        client = FakeClient()
        client.windows = [[guide(start=START+i*1800, duration=1800)] for i in range(12)]
        with patch('channels_dvr.guide_cache_refresh._PROBE_LINEUP', 1), \
                patch('channels_dvr.guide_cache_refresh.MAX_ROWS', 2):
            with self.assertRaisesRegex(ValueError, 'row budget'):
                refresh_one(self.store, CFG, client, START)
        self.assertEqual([d for name,_,d in client.calls if name=='guide'], [1800,1800,1800])
        self.assertEqual(self.store.coverage(self.scope, START), ())

    def test_sparse_large_lineup_probes_once_then_keeps_fast_wide_read(self):
        client = FakeClient()
        event = guide(start=START, duration=BLOCK)
        client.windows = [[event], [event]]
        with patch('channels_dvr.guide_cache_refresh._PROBE_LINEUP', 1):
            self.assertEqual(refresh_one(self.store, CFG, client, START), (self.scope, START))
        self.assertEqual([d for name,_,d in client.calls if name=='guide'], [1800, BLOCK])
        self.assertEqual(self.store.coverage(self.scope, START), (START,))

    def test_compact_fallback_reuses_probe_and_deduplicates_long_airings(self):
        client = FakeClient()
        event = guide(start=START, duration=BLOCK)
        client.windows = [[event], MetadataError('response_too_large')] + [[event]]*11
        with patch('channels_dvr.guide_cache_refresh._PROBE_LINEUP', 1), \
                patch('channels_dvr.guide_cache_refresh.MAX_ROWS', 1):
            self.assertEqual(refresh_one(self.store, CFG, client, START), (self.scope, START))
        self.assertEqual(len(client.calls), 16)
        self.assertEqual([d for name,_,d in client.calls if name=='guide'], [1800, BLOCK]+[1800]*11)
        self.assertEqual(len(self.store.search(self.scope, 'Synthetic', START)[0]), 1)

    def test_compact_fallback_rejects_conflicting_overlap(self):
        client = FakeClient()
        client.windows = [MetadataError('response_too_large'),
                          [guide(start=START, duration=BLOCK, title='First')],
                          [guide(start=START, duration=BLOCK, title='Conflicting')]]
        with self.assertRaisesRegex(ValueError, 'conflicting guide row'):
            refresh_one(self.store, CFG, client, START)
        self.assertEqual(self.store.coverage(self.scope, START), ())

    def test_bookend_change_leaves_existing_file(self):
        self.store.publish_block(self.scope,START,[],START)
        previous=self.store.path.read_bytes()
        class Changed(FakeClient):
            def verify_status(self):
                status=super().verify_status()
                return status if len(self.calls)==1 else dict(status,version='other')
        with self.assertRaisesRegex(ValueError,'identity changed'):
            refresh_one(self.store,CFG,Changed(),START)
        self.assertEqual(previous,self.store.path.read_bytes())

    def test_off_means_no_worker_and_input_cancels_block(self):
        entered,release=Signal(),Signal()
        class Slow(FakeClient):
            def guide_window(self,*args,**kwargs):
                entered.set()
                release.wait(5)
                return []
        warmer=IdleGuideCache(lambda cfg: Slow())
        warmer.tick(10,None,None,START,86400)
        self.assertIsNone(warmer._thread)
        warmer.tick(11,CFG,str(self.store.path.parent),START,86400)
        try:
            self.assertTrue(entered.wait(5))
            warmer.cancel()
            self.assertTrue(warmer.busy)
            self.assertFalse(warmer.active)
        finally:
            release.set()
            warmer._thread.join(5)
        self.assertFalse(self.store.path.exists())

    def test_idle_refresh_applies_preset_and_publishes_only_recovered_block(self):
        import json
        from channels_dvr.guide_limits import MIB
        from channels_dvr.metadata_http import GuideSizeRejection
        from test_metadata_http import FakeOpener, FakeResponse, status_response
        from test_metadata_repository import channel

        lineup = json.dumps([channel()]).encode()
        listings = json.dumps([guide(start=START)]).encode()
        size = 12 * MIB + 1
        first = FakeResponse(fail_read=True)
        first.headers['Content-Length'] = str(size)
        compact = FakeResponse(fail_read=True)
        compact.headers['Content-Length'] = str(size)
        recovered = FakeResponse(listings + b' ' * (size - len(listings)))
        recovered.headers['Content-Length'] = str(size)
        status = status_response(CFG.expected_version)
        second_status = status_response(CFG.expected_version)
        bookend = status_response(CFG.expected_version)
        warmer = IdleGuideCache()
        with patch('channels_dvr.metadata_http.build_opener', side_effect=(
                FakeOpener(status, FakeResponse(lineup), first, compact),
                FakeOpener(second_status, FakeResponse(lineup), recovered, bookend))):
            profile = str(self.store.path.parent)
            warmer.tick(10, CFG, profile, START, 86400)
            warmer._thread.join(5)
            self.assertFalse(warmer.busy)
            self.assertEqual(warmer.size_failure(CFG, 'standard'), GuideSizeRejection(12 * MIB, size))
            self.assertEqual(first.position, 0)
            self.assertEqual(compact.position, 0)
            self.assertFalse(self.store.path.exists())
            warmer.tick(11, CFG, profile, START, 86400, guide_preset='large')
            warmer._thread.join(5)
            self.assertFalse(warmer.busy)
            self.assertIsNone(warmer.size_failure(CFG, 'large'))
            self.assertEqual(recovered.position, size)
            self.assertEqual(len(self.store.window(self.scope, START, START + 1800, [('source-a', '001')])), 1)

    def test_worker_archive_hit_creates_no_client_and_proves_no_live_snapshot(self):
        import time
        from channels_dvr.guide_archive_page import ArchiveSource
        from channels_dvr.live_loader import MetadataLoader, RetirementBundle
        from channels_dvr.models import Channel
        known=(Channel(LANE,'101','Test Station'),)
        self.store.publish_block(self.scope,START,[Event('p',LANE,START,START+1800,'Cached')],START)
        archive=ArchiveSource(str(self.store.path.parent),FakeClient().status['version'],known,START)
        made=[]
        def factory(_):
            made.append(True)
            return FakeClient()
        loader=MetadataLoader(factory)
        try:
            loader.request(CFG,START,archive=archive,index_owner=object(),index_ticket=object())
            cutoff=time.monotonic()+3
            result=None
            while result is None and time.monotonic()<cutoff:
                result=loader.poll()
                time.sleep(.01)
            self.assertIsNotNone(result)
            self.assertIs(result.archive,archive)
            self.assertIsNone(result.snapshot)
            self.assertIsNone(result.status_observation)
            self.assertEqual(result.index_product.events[0].title,'Cached')
            self.assertFalse(made)
            token=loader.offer_retirement(RetirementBundle(result=result))
            self.assertIsNotNone(token)
            loader.commit_retirement(token)
        finally:
            loader.close()

    def test_page_miss_when_only_part_of_window_is_covered_or_scope_stale(self):
        self.store.publish_block(self.scope,START,[],START)
        self.assertIsNone(self.store.page(self.scope,START+1800,START+BLOCK+1800,START))
        self.assertIsNone(self.store.page('f'*64,START,START+BLOCK,START))
        self.assertEqual(self.store.page(self.scope,START,START+BLOCK,START),())

    def test_incomplete_cache_uses_normal_live_loader(self):
        from unittest.mock import patch
        from channels_dvr.guide_archive_page import ArchiveSource
        from channels_dvr.live_loader import MetadataLoader, MetadataSubmission, _Intent
        from channels_dvr.models import Channel
        client=FakeClient()
        client.windows=[[guide(start=START,title='Fresh listing')]]
        config=CFG
        scope=ArchiveSource(str(self.store.path.parent),client.status['version'],
                            (Channel(LANE,'101','Synthetic'),),START)
        token=MetadataSubmission(1,1,object(),object(),1)
        intent=_Intent(1,config,START,1,token,archive=scope)
        loader=MetadataLoader(lambda _:client)
        try:
            with patch.object(loader,'_check_prepare'), patch.object(loader,'_check'):
                result=loader._load(intent)
            self.assertIsNone(result.archive)
            self.assertIsNotNone(result.snapshot)
            self.assertEqual(result.index_product.events[0].title,'Fresh listing')
            self.assertIn(('guide',START,1800),client.calls)
        finally:
            loader.close()

    def test_profile_reopen_reuses_same_schedule_and_pending_fill(self):
        db_path=self.store.path
        b=START+BLOCK
        first=Event('p',LANE,b,b+1800,'Persistent listing')
        for a,events in ((START,[]),(b,[first])):
            self.store.publish_block(self.scope,a,events,START)
        reopened=GuideDiskCache(str(db_path.parent))
        self.assertEqual(reopened.page(self.scope,b,b+BLOCK,START)[0][5],first.title)
        client=FakeClient()
        client.windows=[[guide(start=b+BLOCK,title='Only next block')]]
        self.assertEqual(refresh_one(reopened,CFG,client,START)[1],b+BLOCK)
        self.assertEqual([c for c in client.calls if c[0]=='guide'],[('guide',b+BLOCK,BLOCK)])
        self.assertEqual(self.store.coverage(self.scope,START),(START,b,b+BLOCK))

    def test_prune_happens_even_on_outage_and_does_not_remove_current_airing(self):
        import sqlite3
        b=START+BLOCK
        self.store.publish_block(self.scope,START,[Event('before',LANE,START,START+1800,'Old block')],START)
        items=[Event('old',LANE,b,b+1800,'Just finished'),Event('on',LANE,b+1800,b+5400,'On now')]
        self.store.publish_block(self.scope,b,items,START)
        bad=FakeClient()
        bad.status=MetadataError('outage')
        with self.assertRaises(MetadataError):
            refresh_one(self.store,CFG,bad,b+1800)
        with sqlite3.connect(self.store.path) as db:
            self.assertEqual(db.execute('SELECT start FROM blocks').fetchall(),[(b,)])
            self.assertEqual(db.execute('SELECT program FROM airings').fetchall(),[('on',)])
        self.assertEqual(self.store.next_block(self.scope,b+1800),b+BLOCK)

    def test_daily_refresh_updates_due_block_and_preserves_rest(self):
        for dt in range(0,HORIZON,BLOCK):
            t=START+dt
            self.store.publish_block(self.scope,t,[Event('original',LANE,t,t+5400,'Original')],START)
        self.assertIsNone(self.store.next_block(self.scope,START+30))
        # First append fresh tail blocks at the next day boundary.
        now=START+86400
        for dt in range(0,86400,BLOCK):
            self.store.publish_block(self.scope,START+HORIZON+dt,[],now)
        client=FakeClient()
        client.windows=[[guide(start=now,duration=5400,title='Revised by DVR')]]
        self.assertEqual(refresh_one(self.store,CFG,client,now)[1],now)
        self.assertEqual(self.store.page(self.scope,now,now+BLOCK,now)[0][5],'Revised by DVR')
        self.assertEqual(len(self.store.coverage(self.scope,now)),56)
        self.assertEqual(self.store.next_block(self.scope,now),now+BLOCK)

    def test_saved_search_and_same_programme_are_future_scoped_and_bounded(self):
        from channels_dvr.models import Event
        now=START+1800
        b=START+10*86400
        self.store.publish_block(self.scope,START,[
            Event('episode',LANE,now,now+3600,'Blue Harbor'),
            Event('expired',LANE,START,now,'Blue Harbor')],now)
        self.store.publish_block(self.scope,b,[
            Event('episode',LANE,b,b+5400,'Blue Harbor'),
            Event('episode',LANE,b+5400,b+7200,'Unrelated recycled programme ID'),
            Event('different',LANE,b+7200,b+9000,'Blue Harbor')],now)
        rows,more,blocks=self.store.search_with_coverage(self.scope,'harbor',now,2)
        self.assertEqual(blocks,2)
        self.assertEqual([row[3] for row in rows],[now,b])
        self.assertTrue(more)
        rows,more,blocks=self.store.search_with_coverage(self.scope,'BLUE HARBOR',now,2,
            same=(LANE.source_id,LANE.channel_id,'episode',now))
        self.assertEqual([row[3] for row in rows],[b])
        self.assertEqual(blocks,2)
        self.assertFalse(more)
        stale=now+3*86400
        self.assertEqual(self.store.search_with_coverage(self.scope,'harbor',stale),((),False,0))

    def test_days_ahead_clips_exact_view_and_prunes_when_reduced(self):
        from channels_dvr.guide_disk_cache import browse_until,cache_window,guide_days
        self.assertEqual([guide_days(x) for x in ('2','3','14','1','15','',None)], [2,3,14,3,3,3,3])
        now=START+1800
        first,last=cache_window(now,3)
        self.assertEqual(first,START)
        self.assertEqual(browse_until(now,3),START+12*BLOCK+1800)
        self.assertEqual(last,START+13*BLOCK)
        for off in range(0,13*BLOCK,BLOCK):
            self.store.publish_block(self.scope,START+off,[],now)
        smaller=GuideDiskCache(str(self.store.path.parent),2)
        smaller.prune_expired(now)
        self.assertEqual(smaller.coverage(self.scope,now),tuple(range(START,START+9*BLOCK,BLOCK)))
        cap=browse_until(now,2)
        self.assertIsNone(smaller.page(self.scope,cap,cap+1800,now))
        self.assertEqual(smaller.page(self.scope,cap-1800,cap+1800,now),())

    def test_cache_only_gap_fetches_target_blocks_without_legacy_metadata(self):
        from unittest.mock import patch
        from channels_dvr.guide_archive_page import ArchiveSource
        from channels_dvr.live_loader import MetadataLoader,MetadataSubmission,_Intent
        from channels_dvr.models import Channel
        client=FakeClient()
        wanted=START+7*BLOCK
        client.windows=[[guide(start=wanted,title='Demand cached')]]
        channels=(Channel(LANE,'101','Synthetic'),)
        source=ArchiveSource(str(self.store.path.parent),client.status['version'],channels,START,3,True)
        receipt=MetadataSubmission(1,1,object(),object(),1)
        loader=MetadataLoader(lambda _:client)
        try:
            with patch.object(loader,'_check_prepare'),patch.object(loader,'_check'):
                res=loader._load(_Intent(1,CFG,wanted,4,receipt,archive=source))
                self.assertIs(res.archive,source)
                self.assertIsNone(res.snapshot)
                self.assertEqual(res.index_product.events[0].title,'Demand cached')
                self.assertEqual([x for x in client.calls if x[0]=='guide'],[('guide',wanted,BLOCK)])
                self.assertFalse(any(x[0] in ('files','jobs') for x in client.calls))
                client.windows=[MetadataError('outage')]
                missed=loader._load(_Intent(1,CFG,wanted+BLOCK,4,receipt,archive=source))
                self.assertIs(missed.archive,source)
                self.assertIsNone(missed.snapshot)
                self.assertIsNone(missed.index_product)
                self.assertEqual(missed.index_error,'cache_page_pending')
                self.assertFalse(any(x[0] in ('files','jobs') for x in client.calls))
        finally:
            loader.close()
