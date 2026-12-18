from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from channels_dvr.guide_archive_page import ArchiveSource, fill_page, read_page
from channels_dvr.guide_disk_cache import GuideDiskCache, browse_until
from channels_dvr.guide_limits import SLOT
from channels_dvr.live_loader import DevelopmentConfig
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
