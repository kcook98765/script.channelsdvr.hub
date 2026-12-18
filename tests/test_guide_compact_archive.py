from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event as Signal
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from channels_dvr.guide_archive_page import (ArchiveSource, CompactPreviewConflict, compact_preview,
                                            fill_page, read_page)
from channels_dvr.guide_disk_cache import GuideDiskCache, browse_until
from channels_dvr.guide_limits import SLOT
from channels_dvr.live_loader import DevelopmentConfig, MetadataLoader, RetirementBundle
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_models import public_channels
from test_metadata_repository import FakeClient


NOW = 1_800_000_000 - 1_800_000_000 % SLOT
START = NOW + 12*SLOT
CONFIG = DevelopmentConfig('http://192.0.2.1:8089', namespace='synthetic')


class CompactArchiveTests(TestCase):
    def setUp(self):
        profile = TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        self.profile = profile.name
        self.client = FakeClient()

    def setup_catalog(self, count):
        self.client.channels = [
            dict(source_id='source', id=str(i), station_id=f'station-{i}',
                 number=str(i+1), name=f'Channel {i}')
            for i in range(count)
        ]
        channels = public_channels(self.client.channels, self.client.namespace).items
        return ArchiveSource(self.profile, self.client.status['version'], channels, NOW, 2, True)

    def window(self, start, n, **changes):
        return [
            dict(Channel=dict(DeviceID='source', ChannelID=str(i), Station=f'station-{i}'),
                 Airings=[dict(ProgramID=f'show-{i}-{start}', Title=f'Show {i}', Time=start,
                               Duration=SLOT, **changes)])
            for i in range(n)
        ]

    def read(self, source, start=START, check=lambda: None):
        return fill_page(CONFIG, source, start, lambda _: self.client, check)

    def test_dense_cache_miss_admits_four_exact_slots_without_disk_or_other_routes(self):
        source = self.setup_catalog(7744)
        self.client.windows = [self.window(START+i*SLOT, 7744) for i in range(4)]
        with patch.object(GuideDiskCache, 'publish_block', side_effect=AssertionError):
            self.assertIsNone(read_page(CONFIG, source, START, lambda: None))
            events, horizon = self.read(source)
        self.assertEqual(horizon, (START, START+4*SLOT))
        self.assertEqual(len(events), 7744*4)
        self.assertEqual({event.start for event in events}, {START+i*SLOT for i in range(4)})
        self.assertEqual({c[0] for c in self.client.calls}, {'status','channels','guide'})
        self.assertEqual(self.client.calls, [('status',0,0),('channels',0,0)] +
                         [('guide',START+i*SLOT,SLOT) for i in range(4)] + [('status',0,0)])
        self.assertFalse(list(Path(self.profile).rglob('*.sqlite*')))

    def test_end_stops_exactly_at_configured_horizon(self):
        source = self.setup_catalog(4000)
        limit = browse_until(source.now, source.days)
        self.client.windows = [self.window(limit-SLOT, 1)]
        events, horizon = self.read(source, limit-SLOT)
        self.assertEqual(horizon, (limit-SLOT, limit))
        self.assertEqual(len(events), 1)
        self.assertIsNone(self.read(source, limit))
        self.assertEqual(len([c for c in self.client.calls if c[0]=='guide']), 1)

    def test_stationless_preview_and_memo_preserve_exact_read_only_airings(self):
        source = self.setup_catalog(3)
        raw = self.window(START, 3)
        del raw[0]['Channel']['Station']
        raw[1]['Channel']['Station'] = ''
        del self.client.channels[0]['station_id']
        source = replace(source, channels=public_channels(self.client.channels, self.client.namespace).items)
        for row in raw:
            row['Airings'][0]['Duration'] = 4*SLOT
        self.client.windows = [raw] * 4
        (events, _), memo = compact_preview(CONFIG, source, START, self.client, lambda: None, clock=lambda: 5)
        self.assertEqual({e.channel.channel_id for e in events}, {'0', '1', '2'})
        self.assertTrue(all(not e.action_qualified for e in events))
        self.assertEqual([event.action_qualified for event, _ in memo.slots[0].rows], [False, False, True])
        (replayed, _), _ = compact_preview(CONFIG, source, START, self.client, lambda: None,
                                           memo, clock=lambda: 10)
        self.assertEqual(len(replayed), len(events))
        self.assertTrue(all(a is b for a, b in zip(replayed, events)))
        self.assertFalse(self.client.windows)  # The memo hit made no further Guide reads.

    def test_changed_scope_or_build_or_short_failed_read_does_not_adopt(self):
        source = self.setup_catalog(4000)
        self.assertIsNone(self.read(replace(source, version='wrong')))
        self.assertEqual([c[0] for c in self.client.calls], ['status'])
        self.client.channels[-1] = dict(self.client.channels[-1], id='new')
        self.assertIsNone(self.read(source))
        self.assertNotIn('guide', [c[0] for c in self.client.calls])
        source = self.setup_catalog(4000)
        self.client.windows = [self.window(START, 1), MetadataError('response_too_large')]
        with self.assertRaises(MetadataError):
            self.read(source)
        self.assertEqual(len([c for c in self.client.calls if c[0]=='guide']), 2)

    def test_bookend_version_conflict_unresolved_rows_or_cancellation_rejects_preview(self):
        source = self.setup_catalog(4000)
        self.client.windows = [self.window(START+i*SLOT, 1) for i in range(4)]
        version = self.client.status
        with patch.object(self.client, 'verify_status',
                          side_effect=[version, dict(version,version='new')]):
            self.assertIsNone(self.read(source))
        self.client.windows = [self.window(START,1)]
        self.client.windows[0][0]['Channel']['ChannelID'] = 'unresolved'
        self.assertIsNone(self.read(source))
        first = self.window(START,1)
        first[0]['Airings'][0]['Duration'] = SLOT*2
        conflicting = self.window(START,1)
        conflicting[0]['Airings'][0].update(Duration=SLOT*2, Title='Conflict')
        self.client.windows = [first, conflicting]
        self.assertIsNone(self.read(source))
        with self.assertRaisesRegex(ValueError, 'cancelled'):
            self.read(source, check=lambda: (_ for _ in ()).throw(ValueError('cancelled')))

    def test_prior_ambiguities_outside_same_visible_scope_stay_quarantined(self):
        source = self.setup_catalog(4001)
        source = replace(source, channels=source.channels[:-1])
        self.client.channels += [dict(self.client.channels[-1], name='Conflict')]
        self.client.windows = [self.window(START+i*SLOT,4001) for i in range(4)]
        events, _ = self.read(source)
        self.assertEqual(len(events), 4000*4)
        self.assertNotIn('4000', {event.channel.channel_id for event in events})

    def test_small_lineup_keeps_existing_disk_fill(self):
        source = self.setup_catalog(500)
        with patch('channels_dvr.guide_cache_refresh.refresh_one') as refresh, patch(
                'channels_dvr.guide_archive_page.read_page', return_value=('cached','horizon')):
            self.assertEqual(self.read(source), ('cached','horizon'))
        self.assertGreater(refresh.call_count, 0)

    def test_candidate_reuse_expiry_connection_profile_and_scope(self):
        source = self.setup_catalog(4000)
        now = [20.0]
        current = lambda: now[0]

        def preview(start, left, starts, *, config=CONFIG, selected=source):
            self.client.calls.clear()
            self.client.windows = [self.window(x, 1) for x in starts]
            page, memo = compact_preview(config, selected, start, self.client, lambda: None,
                                         left, clock=current)
            self.assertEqual([c[1] for c in self.client.calls if c[0]=='guide'], starts)
            self.assertEqual(len([c for c in self.client.calls if c[0]=='status']), 2)
            self.assertEqual(page[1], (start,start+4*SLOT))
            self.assertEqual(len(page[0]), 4)
            return page, memo

        starts = [START+i*SLOT for i in range(4)]
        page, memo = preview(START,None,starts)
        now[0] += 59
        second, later = preview(START+SLOT,memo,[START+4*SLOT])
        self.assertIs(page[0][1],second[0][0])
        preview(START,later,[START])  # reverse direction replaces only departed slot
        now[0] += 2
        preview(START+SLOT,later,[START+i*SLOT for i in range(1,4)])
        jump = START+24*SLOT
        preview(jump,later,[jump+i*SLOT for i in range(4)])
        now[0] = 21.0
        preview(START,memo,starts,config=replace(CONFIG,origin='http://192.0.2.2:8089'))
        preview(START,memo,starts,selected=replace(source,profile=source.profile+'/other'))
        original = self.client.channels[-1]
        self.client.channels[-1] = dict(original, station_id='different-station')
        preview(START,memo,starts)
        unqualified = dict(original)
        unqualified.pop('station_id')
        self.client.channels[-1] = unqualified
        _, unknown = preview(START,memo,starts)
        self.client.channels[-1] = dict(unqualified,station_id='')
        preview(START,unknown,starts)
        self.client.channels[-1] = original
        change = dict(original, hidden=True)
        self.client.channels[-1] = change
        preview(START,memo,starts,selected=replace(source,channels=source.channels[:-1]))

    def test_overlapping_memo_rejects_a_contradictory_new_airing(self):
        source = self.setup_catalog(4000)
        carry = self.window(START+2*SLOT,1)
        carry[0]['Airings'][0]['Duration'] = 3*SLOT
        self.client.windows = [[], [], carry, carry]
        _, memo = compact_preview(CONFIG, source, START, self.client, lambda: None)
        conflict = self.window(START+2*SLOT,1)
        conflict[0]['Airings'][0].update(Duration=3*SLOT, Title='Contradiction')
        self.client.windows = [conflict]
        with self.assertRaises(CompactPreviewConflict):
            compact_preview(CONFIG,source,START+SLOT,self.client,lambda: None,memo)

    def test_worker_reuses_only_owner_admitted_completed_preview(self):
        source = self.setup_catalog(7744)
        remaining = []
        loader = MetadataLoader(lambda _: remaining.pop(0))
        self.addCleanup(loader.close)
        adopted = None

        owner = object()

        def submit(start, fresh_slots, *, failure=None, block=False, caller=owner):
            client = FakeClient()
            client.channels = self.client.channels
            entered, released = Signal(), Signal()
            self.addCleanup(released.set)
            def fetch(instant, duration):
                client.calls.append(('guide',instant,duration))
                self.assertIn(instant, fresh_slots)
                if block:
                    entered.set()
                    if not released.wait(5):
                        raise AssertionError("test gate stalled")
                if failure:
                    raise failure
                return self.window(instant, 7744)
            client.guide_window = fetch
            remaining.append(client)
            loader.request(CONFIG,start,index_owner=caller,index_ticket=object(),archive=source)
            return client, entered, released

        def await_result():
            deadline = monotonic()+5
            while monotonic()<deadline:
                result = loader.poll()
                if result is not None:
                    return result
                sleep(.005)
            self.fail("worker did not publish")

        def adopt(result):
            nonlocal adopted
            if adopted is None:
                self.assertTrue(loader.accept(result))
            else:
                token = loader.replace_display(result,RetirementBundle(result=adopted))
                self.assertIsNotNone(token)
                self.assertTrue(loader.commit_retirement(token))
                wait_retirement()
            adopted = result

        def wait_retirement():
            deadline = monotonic()+5
            while loader.retirement_busy and monotonic()<deadline:
                sleep(.005)
            self.assertFalse(loader.retirement_busy)

        def discard(result):
            token = loader.offer_retirement(RetirementBundle(result=result))
            self.assertIsNotNone(token)
            self.assertTrue(loader.commit_retirement(token))
            wait_retirement()

        initial = [START+i*SLOT for i in range(4)]
        miss, _, _ = submit(START,initial)
        discarded = await_result()
        self.assertIsNotNone(discarded.index_product)
        discard(discarded)
        cold, _, _ = submit(START,initial)
        first = await_result()
        self.assertEqual(len(first.index_source.events), 7744*4)
        self.assertIsNone(first.snapshot)
        adopt(first)
        failing, _, _ = submit(START+SLOT,[START+4*SLOT],failure=MetadataError('response_too_large'))
        failed = await_result()
        self.assertIsNone(failed.index_product)
        discard(failed)
        cancelled, entered, released = submit(START+SLOT,[START+4*SLOT],block=True)
        self.assertTrue(entered.wait(5))
        loader.cancel()
        released.set()
        warm, _, _ = submit(START+SLOT,[START+4*SLOT])
        second = await_result()
        self.assertEqual(len(second.index_source.events), 7744*4)
        self.assertIs(second.index_source.events[0],first.index_source.events[7744])
        adopt(second)
        reverse, _, _ = submit(START,[START])
        third = await_result()
        self.assertEqual(len(third.index_source.events), 7744*4)
        adopt(third)
        for client,count in ((miss,4),(cold,4),(failing,1),(cancelled,1),(warm,1),(reverse,1)):
            self.assertEqual(sum(c[0]=='guide' for c in client.calls),count)
            self.assertTrue(all(c[0] in ('status','channels','guide') for c in client.calls))
        different_owner, _, _ = submit(START, initial, caller=object())
        unrelated = await_result()
        self.assertEqual(len(unrelated.index_source.events),7744*4)
        self.assertEqual(sum(c[0]=='guide' for c in different_owner.calls),4)
        discard(unrelated)
        discard(adopted)

    def test_memo_keeps_one_page_art_budget_across_slots_and_rollover(self):
        source = self.setup_catalog(4000)
        self.client.windows = [self.window(START+i*SLOT,1,Image=f'/poster-{i}.jpg')
                               for i in range(4)]
        with patch('channels_dvr.guide_archive_page.MAX_REFERENCES',2):
            snapshot, memo = compact_preview(CONFIG,source,START,self.client,lambda: None)
            self.assertEqual(sum(bool(e.archive_art) for e in snapshot[0]),2)
            self.assertEqual(sum(bool(e.archive_art) for s in memo.slots for _, e in s.rows),2)
            self.client.windows = [self.window(START+4*SLOT,1,Image='/next.jpg')]
            snapshot, newer = compact_preview(CONFIG,source,START+SLOT,self.client,lambda: None,memo)
            self.assertEqual(sum(bool(e.archive_art) for e in snapshot[0]),2)
            self.assertEqual(sum(bool(e.archive_art) for s in newer.slots for _, e in s.rows),2)

    def test_worker_mixed_conflict_retains_display_but_next_attempt_is_entirely_fresh(self):
        source = self.setup_catalog(4000)
        first, second, third = [FakeClient() for _ in range(3)]
        for client in (first, second, third):
            client.channels = self.client.channels
        owner = object()
        starts = [START+i*SLOT for i in range(5)]
        old = self.window(starts[2],1)
        old[0]['Airings'][0]['Duration'] = 3*SLOT
        new = self.window(starts[2],1)
        new[0]['Airings'][0].update(Duration=3*SLOT, Title='Revised')
        first.windows = [[], [], old, old]
        second.windows = [new]
        third.windows = [[], new, new, new]
        clients = iter((first,second,third))
        loader = MetadataLoader(lambda _: next(clients))
        self.addCleanup(loader.close)

        def read(start):
            loader.request(CONFIG,start,index_owner=owner,index_ticket=object(),archive=source)
            deadline = monotonic()+5
            while monotonic()<deadline:
                result = loader.poll()
                if result is not None:
                    return result
                sleep(.005)
            self.fail("worker did not publish")

        adopted = read(START)
        self.assertTrue(loader.accept(adopted))
        self.assertEqual(adopted.index_source.events[0].title,'Show 0')
        conflict = read(START+SLOT)
        self.assertEqual(conflict.index_error,'cache_page_pending')
        self.assertIsNone(conflict.index_source)
        token = loader.offer_retirement(RetirementBundle(result=conflict))
        self.assertTrue(loader.commit_retirement(token))
        recovered = read(START+SLOT)
        self.assertEqual(recovered.index_source.events[0].title,'Revised')
        self.assertEqual(adopted.index_source.events[0].title,'Show 0')
        for client, expected in ((first,starts[:4]),(second,starts[4:]),(third,starts[1:])):
            self.assertEqual([c[1] for c in client.calls if c[0]=='guide'],expected)
        token = loader.replace_display(recovered,RetirementBundle(result=adopted))
        self.assertTrue(loader.commit_retirement(token))
        token = loader.offer_final_close(RetirementBundle(result=recovered))
        self.assertTrue(loader.commit_final_close(token))
