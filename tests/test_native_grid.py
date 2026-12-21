"""Exact-key Guide projection against serialized HTTP and disposable cache data."""
from dataclasses import replace
from http.client import HTTPResponse
from io import BytesIO
import json
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from channels_dvr import cache_lifecycle
from channels_dvr.guide import BY_SOURCE, GuideController
from channels_dvr.guide_archive_page import ArchiveSource, read_page
from channels_dvr.guide_delivery import GuideDelivery
from channels_dvr.guide_disk_cache import BLOCK, GuideDiskCache, cache_scope
from channels_dvr.guide_index import IndexInput, build_index
from channels_dvr.guide_limits import SLOT
from channels_dvr.guide_slot_fill import fill_next
from channels_dvr.live_loader import LoadResult
from channels_dvr.live_session import DevelopmentRepository, LiveDataSession
from channels_dvr.metadata_http import ChannelsMetadataClient, MetadataError
from channels_dvr.metadata_models import public_channels
from channels_dvr.metadata_repository import load_metadata
from channels_dvr.models import Event
from channels_dvr.normalization import DataState
from test_guide_slot_fill import CONFIG, START, VERSION
from test_metadata_repository import FakeClient, channel
from test_native_guide_omissions import guide_json, lineup


def controller(channels, events, horizon, delivery, *, viewport_keys=None, previous=None):
    repo = DevelopmentRepository(horizon[0], horizon)
    repo.channels, repo.events = channels, events
    source = IndexInput(events, channels, CONFIG.namespace, VERSION, horizon, horizon[0],
                        1, object(), object(), delivery=tuple(delivery), group_numbers=True,
                        native_roster=True, viewport_keys=viewport_keys)
    guide = GuideController(repo, deferred=True, group_numbers=True)
    if previous is not None:
        guide.selection, guide.viewport, guide.top = previous.selection, previous.viewport, previous.top
    assert guide.adopt_prepared(build_index(source), source, fallback=previous)
    return guide


class WireFixture:
    """Only supplies serialized messages to the real client response reader."""

    def __init__(self, channels, windows):
        self.channels = channels
        self.windows = list(windows)
        self.paths = []

    def open(self, request, *, timeout):
        target = urlsplit(request.full_url)
        assert request.get_method() == 'GET' and target.netloc == urlsplit(CONFIG.origin).netloc
        self.paths.append(target.path)
        if target.path == '/devices/ANY/guide':
            query = parse_qs(target.query)
            assert query == {'time': [str(START+SLOT*self.paths.count(target.path)-SLOT)],
                             'duration': [str(SLOT)], 'raw': ['false']}, query
            payload = self.windows.pop(0)
        else:
            payload = {'/status': {'version': VERSION}, '/api/v1/channels': self.channels,
                       '/dvr/jobs': [], '/dvr/files': {'items': [], 'total': 0},
                       '/dvr/recordings': []}[target.path]
        body = json.dumps(payload).encode()
        wire = b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: '
        wire += str(len(body)).encode() + b'\r\nConnection: close\r\n\r\n' + body
        response = HTTPResponse(type('ResponseBytes', (), {'makefile': lambda self, mode: BytesIO(wire)})())
        response.begin()
        return response


class NativeGridTests(unittest.TestCase):
    def test_serialized_549_lineup_uses_only_498_exact_keys_before_number_grouping(self):
        delivered, omitted, hidden = lineup()
        wire = WireFixture(delivered+omitted+hidden, [guide_json(delivered+hidden, START)])
        client = ChannelsMetadataClient(CONFIG.origin, namespace=CONFIG.namespace,
                                        expected_version=VERSION, opener=wire)
        snapshot = load_metadata(client, time_s=START, guide_windows=1)
        self.assertIs(snapshot.events.state, DataState.READY)
        g = controller(snapshot.channels.items, snapshot.events.items, snapshot.horizon, snapshot.guide_delivery)
        self.assertEqual((len(g.provider_channels), len(g.native.roster(START, START+SLOT)), len(g.channels)),
                         (549, 498, 471))
        self.assertEqual(wire.paths.count('/devices/ANY/guide'), 1)
        self.assertFalse(any(path.startswith('/devices/') and path != '/devices/ANY/guide' for path in wire.paths))
        channels = {channel.key.channel_id: channel.key for channel in g.channels if channel.key.source_id == 'primary'}
        self.assertTrue(g.focus_channel(channels['471']))
        self.assertEqual(g.gap_label(channels['471'], START), 'no_listing')
        self.assertIsNone(g.watch_channel())
        self.assertIsNone(g.timer_channel())
        omitted_key = next(c.key for c in g.repository.channels if c.number == '472')
        self.assertFalse(g.focus_channel(omitted_key))
        g.set_source_filter((CONFIG.namespace, 'primary'))
        self.assertTrue(g.focus_channel(omitted_key))
        self.assertIsNone(g.selected_event())

    def test_adjacent_source_variants_keep_canonical_identity_and_never_fill_an_omission(self):
        rows = [channel('a'), channel('b'), dict(channel('c'), id='007', number='8')]
        client = FakeClient()
        client.channels = rows
        first = guide_json(rows[:1], START)
        second = guide_json(rows[1:2], START)
        for reply, name in ((first, 'First source'), (second, 'Second source')):
            reply[0]['Airings'][0].update(Time=START, Duration=2*SLOT, Title=name, ProgramID='same-id')
        client.windows = [first, second, guide_json([rows[2]], START+2*SLOT), [dict(first[0], Airings=[])]]
        snapshot = load_metadata(client, time_s=START, guide_windows=4)
        g = controller(snapshot.channels.items, snapshot.events.items, snapshot.horizon, snapshot.guide_delivery)
        a, b, c = (item.key for item in snapshot.channels.items)
        cells = [cell for cell in g.cells() if cell.channel in (a, b) and cell.event_id]
        self.assertEqual([(cell.channel, cell.start, cell.end, cell.event_start) for cell in cells],
                         [(a, START, START+SLOT, START), (b, START+SLOT, START+2*SLOT, START)])
        self.assertFalse(any(cell.channel in (a, b) and cell.start <= START+2*SLOT < cell.end for cell in g.cells()))
        self.assertTrue(g.focus_cell(b, 'same-id', START+SLOT, START))
        self.assertEqual((g.selected_event().channel, g.selected_event().start, g.selection.anchor),
                         (b, START, START+SLOT))
        self.assertIsNone(g.timer_channel())
        self.assertIsNone(g.watch_channel())
        self.assertFalse(g.focus_cell(a, 'same-id', START+SLOT, START))
        g.set_group(BY_SOURCE)
        self.assertTrue(g.focus_event(snapshot.events.items[1]))
        self.assertEqual(g.selected_event().channel, b)
        self.assertTrue(g.event_action_allowed(g.selected_event()))
        self.assertIn(c, {channel.key for channel in g.channels})

    def test_saved_exact_omission_beats_legacy_and_uses_full_ledger_with_one_loaded_key(self):
        client = FakeClient()
        rows = [dict(channel('a'), id='001', number='1'), dict(channel('b'), id='002', number='2'),
                dict(channel('c'), id='003', number='3')]
        client.channels = rows
        channels = public_channels(rows, CONFIG.namespace).items
        a, b, c = (item.key for item in channels)
        keys = frozenset((a, b, c))
        scope = cache_scope(CONFIG, client.status, keys)
        with TemporaryDirectory() as profile:
            cache = GuideDiskCache(profile, 2, storage_mode='128')
            for idx, reply in enumerate((guide_json(rows[:1], START), guide_json(rows[1:2], START+SLOT))):
                reply[0]['Airings'][0]['Duration'] = 2*SLOT
                client.windows = [reply]
                fill_next(cache, CONFIG, (VERSION, keys), client, START+idx*10, 0, 'standard', 'visit', lambda: None)
            legacy_event = Event('old', c, START, START+BLOCK, 'Legacy listing')
            cache.publish_block(scope, START, (legacy_event,), START,
                                delivery=(GuideDelivery(START, START+BLOCK, frozenset((c,)), frozenset()),))
            archive = ArchiveSource(profile, VERSION, channels, START+10, 2, native_roster=True)
            delivery = []
            events, horizon = read_page(CONFIG, archive, START, lambda: None, delivery=delivery)
            g = controller(channels, events, horizon, delivery)
            cells = [cell for cell in g.cells() if cell.event_id]
            self.assertEqual([(cell.channel, cell.start, cell.end) for cell in cells],
                             [(a, START+15, START+SLOT), (b, START+SLOT+15, START+2*SLOT),
                              (c, START+2*SLOT, START+4*SLOT)])
            self.assertTrue(all(not event.action_qualified for event in events))
            delivery.clear()
            paged, horizon = read_page(CONFIG, replace(archive, viewport_keys=(a,)), START,
                                       lambda: None, delivery=delivery)
            g = controller(channels, paged, horizon, delivery, viewport_keys=frozenset((a,)))
            self.assertEqual(len(g.channels), 3)
            self.assertEqual({event.channel for event in paged}, {a})
            self.assertFalse(g._row_loaded(b))

    def test_viewport_rebind_keeps_only_channels_present_in_the_new_time_view(self):
        client = FakeClient()
        rows = [channel('a'), dict(channel('b'), id='002', number='2')]
        client.channels = rows
        channels = public_channels(rows, CONFIG.namespace).items
        a, b = (item.key for item in channels)
        horizon = START, START+8*SLOT
        delivery = (GuideDelivery(START, START+SLOT, frozenset((a,)), frozenset(), True, frozenset()),
                    GuideDelivery(START+4*SLOT, START+5*SLOT, frozenset((b,)), frozenset(), True, frozenset()))
        g = controller(channels, (), horizon, delivery)
        self.assertEqual(g.selection.channel, a)
        self.assertTrue(g.shift_slot(1, START, horizon[1]))
        self.assertEqual((g.selection.channel, g.selection.anchor), (b, START+SLOT))
        self.assertFalse(g.focus_cell(b, None, START+SLOT))
        self.assertTrue(g.focus_cell(b, None, START+4*SLOT))
        self.assertIsNone(g.selected_event())

    def test_live_failure_and_unseen_reply_keep_prior_data_but_withdraw_live_authority(self):
        client = FakeClient()
        session = LiveDataSession(CONFIG.namespace, VERSION, clock=lambda: START)
        initial = guide_json(client.channels, START)
        samples = (initial, MetadataError('response_timeout'), [], [dict(initial[0], Airings=[])])
        for generation, reply in enumerate(samples):
            client.windows = [reply]
            client.pages = [{'items': [], 'total': 0}]
            now = START+generation
            snapshot = replace(load_metadata(client, time_s=START, guide_windows=1), fetched_at=now)
            session.begin(generation, START, 1, index_ticket=object())
            self.assertTrue(session.apply(LoadResult(generation, START, 1, snapshot, None, 4)))
            if generation == 0:
                first = session.guide().items
                self.assertTrue(first and session.guide_origin is not None)
            elif generation < 3:
                self.assertIs(session.guide().items, first)
                self.assertTrue(session.guide().stale)
                self.assertIsNone(session.guide_origin)
            else:
                self.assertEqual(session.guide().items, ())
                self.assertIs(session.guide().state, DataState.EMPTY)

    def test_late_exact_row_enters_saved_roster_after_the_ordinary_recheck(self):
        client = FakeClient()
        rows = [channel('a'), dict(channel('b'), id='002', number='8')]
        client.channels = rows
        channels = public_channels(rows, CONFIG.namespace).items
        a, b = (item.key for item in channels)
        keys = frozenset((a, b))
        epoch = START+5*SLOT
        with TemporaryDirectory() as profile, patch(
                'channels_dvr.guide_fill_store.browse_until', return_value=START+6*SLOT):
            cache = GuideDiskCache(profile, 2, storage_mode='128')
            for i in range(6):
                client.windows = [guide_json(rows[:1], START+i*SLOT)]
                fill_next(cache, CONFIG, (VERSION, keys), client, START+i*10, 24*3600, 'standard', 'visit', lambda: None)
            archive = ArchiveSource(profile, VERSION, channels, START+50, 2, native_roster=True)
            delivery = []
            events, horizon = read_page(CONFIG, archive, epoch, lambda: None, delivery=delivery)
            self.assertEqual([c.key for c in controller(channels, events, horizon, delivery).channels], [a])
            now = START+SLOT*2+50
            # The oldest imminent omissions rotate first. Each recheck is one
            # all-source half-hour request under the same persisted cooldown.
            for i in range(4):
                client.windows = [guide_json(rows, START+(2+i)*SLOT)]
                result = fill_next(cache, CONFIG, (VERSION, keys), client, now+i*60, 24*3600,
                                   'standard', 'visit', lambda: None)
                self.assertEqual(result[0], START+(2+i)*SLOT)
            delivery.clear()
            archive = replace(archive, now=now+180)
            events, horizon = read_page(CONFIG, archive, epoch, lambda: None, delivery=delivery)
            self.assertEqual([c.key for c in controller(channels, events, horizon, delivery).channels], [a, b])
            cache_lifecycle.mark_reset(cache.path.parent, cache_lifecycle.RESET_GUIDE)
            with self.assertRaises(cache_lifecycle.CacheBlocked):
                read_page(CONFIG, archive, epoch, lambda: None, delivery=[])
            cache_lifecycle.resume_resets(cache.path.parent)
            self.assertIsNone(read_page(CONFIG, archive, epoch, lambda: None, delivery=[]))
