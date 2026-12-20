"""Sanitized regressions shaped by captured Channels Guide responses."""
import unittest

from channels_dvr.normalization import DataState
from channels_dvr.guide_delivery import GuideDelivery
from channels_dvr.metadata_models import GuideChannelLookup, GuideWindowCoverage, public_channels

NOW = 1_797_627_600
SLOT = 1800
NS = 'format-audit'

def catalog(source, cid, **facts):
    return dict(source_id=source, id=cid, number='2.1', name='Synthetic', **facts)

def row(source, cid, airings, **facts):
    return dict(Channel=dict(DeviceID=source, ChannelID=cid, Number='2.1', **facts), Airings=airings)

def airing(pid, start=NOW, **facts):
    return dict(ProgramID=pid, Title='Synthetic listing', Time=start, Duration=SLOT, **facts)

class GuideFormatAuditTests(unittest.TestCase):
    def test_exact_sources_sparse_metadata_and_omission_are_independent(self):
        lineup = public_channels([
            catalog('one', '2.1', station_id='station-a'),
            catalog('two', '2.1'), catalog('two', '2.2'),
            catalog('three', '2.1'), catalog('four', '2.1', hidden=True),
        ], NS, include_hidden=True)
        lookup = GuideChannelLookup.from_channels(lineup.items, NS)
        visible = {c.key for c in lineup.items if 'Hidden' not in c.groups}
        payload = [
            row('one', '2.1', [airing('same-id'), airing('next-slot', NOW + SLOT)], Station='station-a'),
            row('two', '2.1', [airing('same-id', Summary='Optional synopsis')]),
            row('two', '2.2', []),
            row('four', '2.1', [airing('hidden-id')]),
        ]
        coverage = GuideWindowCoverage()
        result = lookup.display_window(payload, NOW, SLOT, coverage=coverage)
        delivery = GuideDelivery.from_rows(NOW, SLOT, coverage, visible)
        self.assertEqual(result.state, DataState.READY)
        self.assertEqual(dict(result.counts)['invalid_rows'], 0)
        self.assertEqual(dict(result.counts)['invalid_airings'], 0)
        self.assertEqual({(e.channel.source_id, e.id, e.action_qualified)
                          for e in result.items if e.channel in visible},
                         {('one', 'same-id', True), ('two', 'same-id', False)})
        self.assertEqual({(k.source_id, k.channel_id) for k in delivery.delivered},
                         {('one', '2.1'), ('two', '2.1'), ('two', '2.2')})
        self.assertEqual({(k.source_id, k.channel_id) for k in visible - delivery.delivered},
                         {('three', '2.1')})
        self.assertFalse(delivery.suppressed)

    def test_bad_identity_and_timing_cannot_become_confirmed_coverage(self):
        lineup = public_channels([catalog('one', '2.1', station_id='s'),
                                   catalog('two', '2.1', station_id='s')], NS)
        lookup = GuideChannelLookup.from_channels(lineup.items, NS)
        coverage = GuideWindowCoverage()
        result = lookup.display_window([
            row('one', '2.1', [airing('healthy')]),
            row('two', '2.1', [airing(''), dict(airing('bad-time'), Time=str(NOW))]),
        ], NOW, SLOT, coverage=coverage)
        self.assertEqual(result.state, DataState.PARTIAL)
        self.assertEqual([e.id for e in result.items], ['healthy'])
        self.assertEqual(dict(result.counts)['invalid_airings'], 2)
        self.assertEqual({k.source_id for k in coverage.suppressed}, {'two'})
