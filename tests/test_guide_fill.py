"""Boundaries between partial Guide evidence and a cold display preview."""
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from channels_dvr.guide_cache_refresh import refresh_one
from channels_dvr.guide_disk_cache import GuideDiskCache, cache_scope
from channels_dvr.guide_limits import DAY_SECONDS
from channels_dvr.listing_read_result import _cold_preview_events, _read_details
from channels_dvr.live_loader import DevelopmentConfig, _Cancelled, _GuardedClient
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_repository import load_metadata
from channels_dvr.normalization import DataState
from guide_fill_fixture import (DELIVERED_FIRST, QUARANTINED, WITH_LISTINGS_FIRST,
                                FillFixture, SLOT, START, VALID_FIRST, VISIBLE)
from test_metadata_repository import FakeClient, guide


class GuideFillTests(unittest.TestCase):
    def test_post_31_shape_continues_and_stays_partial(self):
        client = FillFixture('synthetic')
        result = load_metadata(client, time_s=START, guide_windows=4)
        counts = dict(result.events.counts)
        self.assertEqual(result.events.state, DataState.PARTIAL)
        self.assertEqual(len(result.channels.items), VISIBLE)
        self.assertEqual(counts['window_1_rows'], DELIVERED_FIRST + QUARANTINED + 4)
        self.assertEqual(counts['window_1_visible_with_rows'], DELIVERED_FIRST)
        self.assertEqual(counts['window_1_invalid_rows'], 4)
        self.assertEqual(counts['window_1_events'], VALID_FIRST)
        self.assertEqual(counts['visible_with_accepted_airings'], WITH_LISTINGS_FIRST)
        self.assertEqual(counts['display_only_events'], 617)
        self.assertEqual(counts['filtered'], 2498)
        self.assertEqual((counts['delivered_windows'], counts['completed_windows']), (4, 3))
        self.assertEqual(client.requested_windows, [(START + i * SLOT, SLOT) for i in range(4)])
        preview = _cold_preview_events(result)
        self.assertEqual(len(preview), VALID_FIRST + 6)
        self.assertFalse(any(event.action_qualified for event in preview))
        details = _read_details(result, client, None)
        self.assertIn('window_1_result=row_rejected', details)
        self.assertIn('window_4_result=ready', details)
        for value in ('HDHR-fixture', 'Fixture listing', 'synthetic', str(START)):
            self.assertNotIn(value, details)

    def test_transport_and_envelope_failures_stop_without_preview(self):
        for broken, code in (({}, 'envelope_rejected'),
                             (MetadataError('malformed_json'), 'envelope_rejected'),
                             (MetadataError('response_timeout'), 'read_failed'),
                             (MetadataError('network_error'), 'read_failed'),
                             (MetadataError('response_too_large'), 'response_oversized')):
            with self.subTest(code=code):
                client = FakeClient()
                client.windows = [[guide(), None], broken]
                result = load_metadata(client, time_s=START, guide_windows=4)
                counts = dict(result.events.counts)
                self.assertEqual(counts['delivered_windows'], 1)
                self.assertEqual(_cold_preview_events(result), ())
                self.assertIn(f'window_2_result={code}', _read_details(result, client, None))
                self.assertEqual(result.events.state, DataState.PARTIAL)
                self.assertEqual(sum(call[0] == 'guide' for call in client.calls), 2)

    def test_empty_unknown_and_conflicting_rows_provide_no_preview_identity(self):
        client = FakeClient()
        client.windows = [[], [], [], []]
        result = load_metadata(client, time_s=START, guide_windows=4)
        self.assertEqual(result.events.state, DataState.EMPTY)
        self.assertEqual(_cold_preview_events(result), ())
        self.assertEqual(dict(result.events.counts)['completed_windows'], 4)

        client = FakeClient()
        client.windows = [[guide('unknown', start=START)], [], [], []]
        result = load_metadata(client, time_s=START, guide_windows=4)
        self.assertEqual(result.events.state, DataState.PARTIAL)
        self.assertEqual(_cold_preview_events(result), ())

        client = FakeClient()
        client.windows = [[guide(start=START), None],
                          [guide(start=START, title='Contradiction')], [],
                          [guide('unknown', start=START+3*SLOT)]]
        result = load_metadata(client, time_s=START, guide_windows=4)
        self.assertEqual(len(result.events.items), 1)
        self.assertEqual(_cold_preview_events(result), ())
        self.assertIn('window_2_result=conflict', _read_details(result, client, None))

    def test_row_damage_with_slow_read_stops_scheduling_new_windows(self):
        client = FakeClient()
        client.windows = [[guide(start=START), None]]
        with patch('channels_dvr.metadata_repository.time.monotonic', side_effect=[0, 5, 5]):
            result = load_metadata(client, time_s=START, guide_windows=4)
        self.assertEqual(result.events.state, DataState.PARTIAL)
        self.assertIn('guide_time_limit', result.events.warnings)
        preview = _cold_preview_events(result)
        self.assertEqual(len(preview), 1)
        self.assertFalse(preview[0].action_qualified)
        details = _read_details(result, client, None)
        self.assertIn('window_1_row_shape=1', details)
        self.assertIn('window_1_invalid_row_identity_unknown=1', details)
        self.assertTrue(all(f'window_{slot}_result=time_budget' in details for slot in (2, 3, 4)))
        self.assertEqual(sum(call[0] == 'guide' for call in client.calls), 1)

    def test_known_channel_with_malformed_row_is_excluded_from_preview(self):
        client = FakeClient()
        client.windows = [[guide(start=START),
                           {'Channel': guide()['Channel'], 'Airings': {}}], [], [], []]
        result = load_metadata(client, time_s=START, guide_windows=4)
        self.assertEqual(len(result.events.items), 1)
        self.assertEqual(_cold_preview_events(result), ())

    def test_superseded_read_stops_before_normalization_and_independent_feeds(self):
        client = FakeClient()
        client.windows = [[guide(start=START), None]]

        def check():
            if any(call[0] == 'guide' for call in client.calls):
                raise _Cancelled()

        with patch('channels_dvr.metadata_models.GuideChannelLookup.display_window') as normalize:
            with self.assertRaises(_Cancelled):
                load_metadata(_GuardedClient(client, check), time_s=START, guide_windows=4)
            normalize.assert_not_called()
        self.assertEqual([call[0] for call in client.calls], ['status', 'channels', 'guide'])

    def test_rejected_warm_refresh_preserves_existing_saved_block(self):
        config = DevelopmentConfig.from_address('192.0.2.10')
        client = FillFixture(config.namespace)
        client.incomplete = False
        positive = load_metadata(client, time_s=START, guide_windows=4)
        status = client.verify_status()
        scope = cache_scope(config, status, (channel.key for channel in positive.channels.items))
        with TemporaryDirectory() as profile:
            cache = GuideDiskCache(profile)
            cache.publish_block(scope, START, positive.events.items, START - 2*DAY_SECONDS - 1,
                                delivery=positive.guide_delivery)
            saved = cache.path.read_bytes()
            client.incomplete = True
            with self.assertRaisesRegex(ValueError, 'guide range incomplete'):
                refresh_one(cache, config, client, START, preferred=START)
            self.assertEqual(cache.path.read_bytes(), saved)
            self.assertEqual(cache.coverage(scope, START), (START,))
