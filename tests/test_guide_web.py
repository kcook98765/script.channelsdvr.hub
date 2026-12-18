"""Generated Guide projection tests with no Kodi, sockets or DVR dependency."""

from dataclasses import replace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from channels_dvr.channel_preferences import GROUP_FAVOURITES, GROUP_HIDDEN
from channels_dvr.guide import BY_SOURCE, GuideController
from channels_dvr.live_loader import DevelopmentConfig
from channels_dvr.models import Channel, ChannelKey, Event
from guide_parity_fixture import BLOCK, SLOT, SOURCE_A, SOURCE_B, START, VERSION, MetadataFixture, guide_rows


class WebGuideProjectionTests(unittest.TestCase):
    def setUp(self):
        from channels_dvr.metadata_repository import load_metadata

        self.config = DevelopmentConfig.from_address('192.0.2.10')
        self.client = MetadataFixture(self.config.namespace)
        self.snapshot = load_metadata(self.client, time_s=START, guide_windows=4)
        self.channels = self.snapshot.channels.items
        self.guide = self.controller(self.channels, self.snapshot.events.items,
                                     self.snapshot.horizon, self.snapshot.guide_delivery)

    def controller(self, channels, events, horizon, delivery=(), *, fallback=None):
        from channels_dvr.guide_index import IndexInput, build_index
        from channels_dvr.live_session import DevelopmentRepository

        begin = horizon[0]
        repo = DevelopmentRepository(begin, horizon)
        repo.channels, repo.events = channels, events
        guide = GuideController(repo, deferred=True, group_numbers=True)
        self.assertEqual(guide.gap_label(channels[0].key, begin), 'guide_gap_unknown')
        if fallback is not None:
            guide.selection, guide.viewport, guide.top = fallback.selection, fallback.viewport, fallback.top
        source = IndexInput(events, channels, self.config.namespace, VERSION, horizon, begin,
                            1, object(), object(), delivery=delivery, group_numbers=True)
        self.assertTrue(guide.adopt_prepared(build_index(source), source, fallback=fallback))
        return guide

    def key(self, source, number):
        return next(c.key for c in self.channels if c.key.source_id == source and c.number == number)

    def test_exact_numbers_and_complementary_airings_preserve_full_identity(self):
        g = self.guide
        self.assertEqual(self.client.requested_windows, [(START + s * SLOT, SLOT) for s in range(4)])
        self.assertEqual([c.number for c in g.channels], ['2.1', '2.2', '2.3', '2.4', '2.5', '2.10', '88.1'])
        self.assertEqual(g.provider_channels, self.channels)
        a = self.key(SOURCE_A, '2.1')
        b = self.key(SOURCE_B, '2.1')
        self.assertEqual(g.channels[0].key, a)
        self.assertEqual(g.members(a), (a, b))
        self.assertEqual(g.channel(b).key, b)
        self.assertIs(g._row_schedule(a), g.current_product.schedules[b])
        self.assertEqual((g.selection.channel, g.selected_event().title), (b, 'Fixture B only'))
        self.assertEqual(g.watch_channel().key, b)
        self.assertIsNone(g.timer_channel())
        self.assertFalse(g.event_action_allowed(g.selected_event()))

        # Independent three-hour wire overlay, clipped to Hub's loaded range.
        expected = {}
        for row in guide_rows(START, 6 * SLOT):
            channel = row['Channel']
            for airing in row['Airings']:
                if airing['Time'] < START + g.span:
                    expected.setdefault((channel['Number'], airing['Time']),
                                        (channel['DeviceID'], channel['ChannelID'], airing['Title']))
        actual = {(g.channel(cell.channel).number, cell.start):
                  (cell.channel.source_id, cell.channel.channel_id, cell.title)
                  for cell in g.cells(overscan=0) if cell.event_id is not None}
        self.assertEqual(actual, expected)

        g.vertical(1)
        self.assertEqual((g.selection.channel, g.selected_event().title),
                         (self.key(SOURCE_A, '2.2'), 'Fixture A complement'))
        g.horizontal(1)
        self.assertEqual((g.selection.channel, g.selected_event().title),
                         (self.key(SOURCE_B, '2.2'), 'Fixture B stationless complement'))
        self.assertIsNone(g.watch_channel())
        self.assertFalse(g.event_action_allowed(g.selected_event()))
        self.assertEqual(sum(c.selected for c in g.cells()), 1)
        g.horizontal(-1)
        self.assertEqual(g.selection.channel, self.key(SOURCE_A, '2.2'))

    def test_feed_order_tie_and_source_reveal_keep_exact_same_id_siblings_distinct(self):
        g = self.guide
        loser = next(e for e in self.snapshot.events.items if e.title == 'Fixture A conflicting')
        winner = next(e for e in self.snapshot.events.items if e.title == 'Fixture B wins')
        self.assertEqual((loser.id, loser.start), (winner.id, winner.start))
        self.assertTrue(g.focus_event(winner))
        self.assertIs(g.selected_event(), winner)
        self.assertFalse(g.focus_cell(loser.channel, loser.id, loser.start))
        self.assertIsNone(g.watch_channel())
        self.assertFalse(g.event_action_allowed(winner))
        self.assertFalse(g.event_action_allowed(loser, watch=True))
        bookmark = g.bookmark()
        self.assertTrue(g.focus_event(loser, reveal_source=True))
        self.assertEqual(g.group, BY_SOURCE)
        self.assertIs(g.selected_event(), loser)
        self.assertEqual(g.watch_channel().key, loser.channel)
        g.restore_bookmark(bookmark)
        self.assertEqual(g.bookmark(), bookmark)
        self.assertIs(g.selected_event(), winner)

    def test_empty_source_stays_in_lineup_without_receiving_a_siblings_schedule(self):
        from channels_dvr.metadata_repository import load_metadata

        fixture = MetadataFixture(self.config.namespace, empty_source=SOURCE_A)
        snapshot = load_metadata(fixture, time_s=START, guide_windows=4)
        g = self.controller(snapshot.channels.items, snapshot.events.items, snapshot.horizon,
                            snapshot.guide_delivery)
        self.assertEqual(g.selected_event().title, 'Fixture B only')
        self.assertTrue(all(event.channel.source_id == SOURCE_B for event in snapshot.events.items))
        g.set_source_filter((self.config.namespace, SOURCE_A))
        self.assertEqual({c.number for c in g.channels}, {'2.1', '2.2', '2.3', '2.4', '2.5', '2.10', '88.1'})
        self.assertTrue(all(cell.event_id is None for cell in g.cells(overscan=0)))
        self.assertEqual(g.gap_label(self.key(SOURCE_A, '2.1'), START), 'no_listing')
        self.assertEqual(g.gap_label(self.key(SOURCE_A, '88.1'), START), 'guide_gap_omitted')

    def test_suppressed_listing_differs_from_delivered_empty_and_omitted(self):
        from channels_dvr.metadata_repository import load_metadata

        class MissingProgramme(MetadataFixture):
            def guide_window(self, start, duration):
                rows = super().guide_window(start, duration)
                rows.append(dict(Channel=dict(DeviceID=SOURCE_A, ChannelID='A-88.1', Station=''),
                                 Airings=[dict(Title='Missing identity', Time=start, Duration=SLOT)]))
                return rows

        snapshot = load_metadata(MissingProgramme(self.config.namespace), time_s=START, guide_windows=4)
        g = self.controller(snapshot.channels.items, snapshot.events.items, snapshot.horizon,
                            snapshot.guide_delivery)
        self.assertTrue(g.focus_channel(self.key(SOURCE_A, '88.1')))
        self.assertIsNone(g.selected_event())
        self.assertEqual(g.gap_label(g.selection.channel, START), 'guide_gap_unusable')
        self.assertEqual(g.gap_label(self.key(SOURCE_A, '2.5'), START), 'no_listing')
        self.assertEqual(g.gap_label(g.selection.channel, START + 4 * SLOT), 'guide_gap_unknown')
        self.assertNotIn('Missing identity', {event.title for event in snapshot.events.items})

    def test_scope_and_coverage_changes_rebind_by_actual_eligible_key(self):
        g = self.guide
        a, b = self.key(SOURCE_A, '2.3'), self.key(SOURCE_B, '2.3')
        self.assertEqual(g.gap_label(self.key(SOURCE_A, '2.4'), START), 'guide_gap_partial')
        self.assertEqual(g.gap_label(self.key(SOURCE_A, '2.5'), START), 'no_listing')
        self.assertEqual(g.gap_label(self.key(SOURCE_A, '88.1'), START), 'guide_gap_omitted')
        self.assertEqual(g.gap_label(a, START - 1, START + 1), 'guide_gap_unknown')
        g.focus_channel(a)
        self.assertEqual(g.selection.channel, b)
        g.apply_channel_preferences((frozenset((a, b)), frozenset((b,))))
        self.assertIsNone(g.channel(b))
        self.assertEqual(g.members(a), (a,))
        self.assertEqual(g.selected_event().title, 'Fixture A conflicting')
        g.set_group(GROUP_FAVOURITES)
        self.assertEqual([c.key for c in g.channels], [a])
        g.set_group(GROUP_HIDDEN)
        self.assertEqual([c.key for c in g.channels], [b])
        g.set_group('All')
        g.set_source_filter((self.config.namespace, SOURCE_B))
        self.assertIsNone(g.channel(a))
        self.assertIsNone(g.channel(b))
        g.apply_channel_preferences((frozenset((a, b)), frozenset()))
        self.assertEqual(g.members(b), (b,))
        g.set_source_filter(None)
        self.assertEqual(g.members(a), (a, b))
        self.assertTrue(g.focus_channel(b))
        self.assertEqual(g.selection.channel, b)

    def test_replaced_catalog_reveals_its_remaining_exact_member(self):
        g = self.guide
        a, b = self.key(SOURCE_A, '2.3'), self.key(SOURCE_B, '2.3')
        g.focus_channel(a)
        self.assertEqual(g.selection.channel, b)
        channels = tuple(c for c in self.channels if c.key != b and c.number != '2.1')
        keys = {c.key for c in channels}
        events = tuple(e for e in self.snapshot.events.items if e.channel in keys)
        # The shared label cache can move before the Guide adopts a new DTO tuple.
        g.projection.update(channels)
        self.assertEqual(g.channel(b).key, b)
        updated = self.controller(channels, events, self.snapshot.horizon, fallback=g)
        self.assertEqual(updated.selection.channel, a)
        self.assertEqual(updated.selected_event().title, 'Fixture A conflicting')
        self.assertIsNone(updated.channel(b))

    def test_saved_conflict_winner_and_coverage_survive_reopen_and_legacy_data(self):
        from channels_dvr.guide_archive_page import ArchiveSource, read_page
        from channels_dvr.guide_cache_refresh import refresh_one
        from channels_dvr.guide_disk_cache import GuideDiskCache, sqlite3

        with TemporaryDirectory() as profile:
            archive = ArchiveSource(profile, VERSION, self.channels, START, days=3)
            self.assertIsNone(read_page(self.config, archive, START, lambda: None))
            cache = GuideDiskCache(profile, days=3)
            _, block = refresh_one(cache, self.config, self.client, START)
            self.assertEqual(block, START)
            self.assertEqual(self.client.requested_windows[-1], (START, BLOCK))
            self.assertIsNone(read_page(self.config, archive, START + SLOT, lambda: None))
            delivery = []
            events, horizon = read_page(self.config, archive, START, lambda: None, delivery=delivery)
            g = self.controller(self.channels, events, horizon, tuple(delivery))
            self.assertTrue(g.focus_channel(self.key(SOURCE_A, '2.3')))
            self.assertEqual(g.selected_event().title, 'Fixture B wins')
            self.assertFalse(g.selected_event().action_qualified)
            self.assertIsNone(g.watch_channel())
            self.assertEqual(g.gap_label(self.key(SOURCE_A, '2.5'), START), 'no_listing')
            self.assertEqual(g.gap_label(self.key(SOURCE_A, '88.1'), START), 'guide_gap_omitted')

            # Earlier saves have neither the encounter positions nor row receipts.
            with sqlite3.connect(str(cache.path)) as db:
                db.execute('UPDATE airings SET feed_position=NULL')
                db.execute('DELETE FROM guide_delivery')
            delivery = []
            events, horizon = read_page(self.config, archive, START, lambda: None, delivery=delivery)
            older = self.controller(self.channels, events, horizon, tuple(delivery))
            self.assertTrue(older.focus_channel(self.key(SOURCE_B, '2.3')))
            self.assertEqual(older.selected_event().title, 'Fixture A conflicting')
            self.assertEqual(older.gap_label(self.key(SOURCE_A, '2.5'), START), 'guide_gap_unknown')

    def test_compact_preview_reuses_order_and_delivery_for_accepted_slots(self):
        from channels_dvr.guide_archive_page import ArchiveSource, compact_preview

        archive = ArchiveSource('/unused-fixture', VERSION, self.channels, START, days=3)
        delivery = []
        _, memo = compact_preview(self.config, archive, START, self.client, lambda: None,
                                  clock=lambda: 1, delivery=delivery)
        self.client.requested_windows.clear()
        observed = []
        (events, horizon), _ = compact_preview(self.config, archive, START + SLOT, self.client,
                                              lambda: None, memo, clock=lambda: 2, delivery=observed)
        self.assertEqual(self.client.requested_windows, [(START + 4 * SLOT, SLOT)])
        self.assertIs(observed[0], delivery[1])
        g = self.controller(self.channels, events, horizon, tuple(observed))
        self.assertTrue(g.focus_channel(self.key(SOURCE_A, '2.3')))
        self.assertEqual(g.selected_event().title, 'Fixture B wins')
        self.assertFalse(g.selected_event().action_qualified)
        self.assertEqual(g.gap_label(self.key(SOURCE_A, '2.5'), horizon[0]), 'no_listing')

    def test_large_lineup_uses_prepared_products_and_bounded_timeline_work(self):
        count = 2500
        channels = tuple(Channel(ChannelKey(self.config.namespace, source, str(number)), str(number), 'Fixture')
                         for source in (SOURCE_A, SOURCE_B) for number in reversed(range(1, count + 1)))
        events = tuple(Event('programme', channel.key, START, START + SLOT, 'Fixture')
                       for channel in reversed(channels))
        with patch('channels_dvr.guide.number_schedule', side_effect=AssertionError('owner rebuilt the lineup')):
            g = self.controller(channels, events, (START, START + 4 * SLOT))
            self.assertEqual(len(g.channels), count)
            self.assertEqual(g.channels[-1].number, str(count))
            for _ in range(40):
                g.page(1)
                self.assertLessEqual(len(g.cells()), g.max_cells)
            self.assertTrue(g.focus_channel(channels[count].key))
            self.assertTrue(g.at_edge(1))
            self.assertEqual(g.selection.channel, channels[count].key)

    def test_local_hide_with_three_sources_rechecks_winner_with_a_bounded_fallback(self):
        a, b = self.key(SOURCE_A, '2.3'), self.key(SOURCE_B, '2.3')
        first = self.guide.channel(a)
        extra = replace(first, key=ChannelKey(a.namespace, 'HDHR-fixture-third', '3'))
        last = Event('other', extra.key, START, START + SLOT, 'Third source')
        channels = (*self.channels, extra)
        events = (*self.snapshot.events.items, last)
        g = self.controller(channels, events, self.snapshot.horizon)
        g.focus_channel(a)
        self.assertEqual(g.selected_event().title, 'Fixture B wins')
        hidden = (frozenset(), frozenset((b,)))
        g.apply_channel_preferences(hidden)
        self.assertEqual(g.members(a), (a, extra.key))
        self.assertEqual(g.selected_event().title, 'Fixture A conflicting')
        self.assertFalse(g.event_action_allowed(g.selected_event(), watch=True))

        g.apply_channel_preferences(None)
        with patch('channels_dvr.guide._FILTERED_NUMBER_BUDGET', 1):
            g.apply_channel_preferences(hidden)
        self.assertTrue(g.number_limit)
        self.assertEqual((g.members(a), g.members(extra.key)), ((a,), (extra.key,)))
        self.assertTrue(g.focus_channel(a))
        self.assertIsNone(g.watch_channel())
        self.assertFalse(g.event_action_allowed(g.selected_event()))
        g.set_group(BY_SOURCE)
        self.assertEqual(g.watch_channel().key, a)

    def test_single_source_same_start_conflict_uses_feed_order_and_stays_read_only(self):
        channel = next(c for c in self.channels if c.number == '2.10')
        first = Event('z-first', channel.key, START, START + SLOT, 'First title')
        last = replace(first, id='a-last', title='Other title')
        g = self.controller((channel,), (first, last), self.snapshot.horizon)
        self.assertIs(g.selected_event(), first)
        self.assertFalse(g.focus_cell(channel.key, last.id, last.start))
        self.assertIsNone(g.watch_channel())
        self.assertFalse(g.event_action_allowed(first))
