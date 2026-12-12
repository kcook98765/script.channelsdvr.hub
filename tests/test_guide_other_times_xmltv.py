from datetime import datetime, timezone
import unittest

from channels_dvr.guide_other_times_xmltv import parse_other_times_xmltv
from channels_dvr.models import AiringFacts, ChannelKey, Event


def epoch(hour, minute=0):
    return int(datetime(2026, 12, 12, hour, minute, tzinfo=timezone.utc).timestamp())


def row(channel='one', start='20261212103000 +0000', stop='20261212113000 +0000',
        title='Town', extras=''):
    return (f'<programme channel="{channel}" start="{start}" stop="{stop}">'
            f'<title>{title}</title>{extras}</programme>')


def document(*rows):
    return ('<?xml version="1.0" encoding="UTF-8"?><tv>' + ''.join(rows) + '</tv>').encode()


def provider(value):
    return f'<episode-num system="dd_progid">{value}</episode-num>'


class OtherTimesXmltvTest(unittest.TestCase):
    def selected(self, identifier='MV000000010001', *, subtitle='', year=2020,
                 season=None, episode=None):
        return Event(identifier, ChannelKey('dvr', 'source', 'channel'), epoch(10, 30), epoch(11),
                     'TOWN', episode_title=subtitle,
                     facts=AiringFacts(release_year=year, season=season, episode=episode))

    def parse(self, xml, selected=None, **kwargs):
        return parse_other_times_xmltv(xml, selected or self.selected(), now=epoch(10), **kwargs)

    def test_verified_provider_and_channel_are_separate(self):
        extras = provider('MV00000001.0001')
        result = self.parse(document(row('one', extras=extras), row('two', extras=extras),
                                     '<channel id="two"><display-name>[COLOR] PBS</display-name>'
                                     '<icon src="https://example.invalid"/></channel>'),
                            selected_xmltv_channel_id='one')
        self.assertEqual([(epoch(10, 30), 'COLOR PBS')],
                         [(item.start, item.channel_label) for item in result.airings])
        self.assertFalse(hasattr(result.airings[0], 'channel_id'))

    def test_conflicting_provider_year_or_number_are_rejected(self):
        items = [provider('MV00000001.0001') + '<date>2021</date>',
                 provider('MV00000002.0001') + '<date>2020</date><category>Movie</category>',
                 provider('MV00000001.0001') + '<episode-num system="xmltv_ns">0.1.</episode-num>',
                 provider('MV00000001.0001') + provider('MV00000002.0001')]
        for extras in items:
            with self.subTest(extras=extras):
                self.assertFalse(self.parse(document(row(extras=extras))).airings)

    def test_title_is_not_enough_and_movie_fallback_requires_year(self):
        selected = self.selected('opaque')
        extras = ['<date>2020</date>', '<category>Movie</category>',
                  '<date>2021</date><category>Movie</category>', '<date>2020</date><category>Movie</category>']
        self.assertEqual([0, 0, 0, 1], [
            len(self.parse(document(row(extras=value)), selected).airings) for value in extras
        ])

    def test_numbered_episode_needs_corroboration_and_vetoes_conflicts(self):
        selected = self.selected('opaque', subtitle='Last stop', season=2, episode=3)
        numbers = '<episode-num system="xmltv_ns">1.2.</episode-num>'
        good = numbers + '<sub-title>Last stop</sub-title>'
        for value in (numbers, good.replace('1.2.', '1.3.'), good.replace('Last stop', 'Other')):
            self.assertFalse(self.parse(document(row(extras=value)), selected).airings)
        self.assertTrue(self.parse(document(row(extras=good)), selected).airings)

    def test_timezone_bounds_and_provenance(self):
        extras = provider('MV00000001.0001')
        xml = document(row(start='20261212023000 -0800', stop='20261212033000 -0800', extras=extras),
                       row(start='20261212093000', stop='20261212103000 +0000', extras=extras),
                       row(start='20261212093000 +1260', stop='20261212103000 +0000', extras=extras),
                       row(start='20261212113000 UTC', stop='20261212103000 Z', extras=extras))
        result = self.parse(xml, requested_range=(epoch(8), epoch(17)))
        self.assertEqual((epoch(10, 30), epoch(11, 30)), result.observed_range)
        self.assertEqual((epoch(8), epoch(17)), result.requested_range)
        self.assertEqual(4, result.scanned_programmes)

    def test_programme_count_results_and_duplicate_bounds(self):
        extras = provider('MV00000001.0001')
        rows = [row('past', start='20261212060000 +0000', stop='20261212070000 +0000', extras=extras),
                row('future', extras=extras), row('future', extras=extras), row('also', extras=extras)]
        result = self.parse(document(*rows), max_programmes=3, limit=1)
        self.assertEqual([epoch(10, 30)], [item.start for item in result.airings])
        self.assertTrue(result.programme_cap_reached)
        self.assertTrue(result.results_truncated)
        self.assertFalse(self.parse(document(*rows[:3]), max_programmes=3).programme_cap_reached)
        self.assertFalse(self.parse(document(rows[1], rows[2]), limit=1).results_truncated)

    def test_channels_external_doctype_is_removed_before_parser(self):
        data = document(row(extras=provider('MV00000001.0001')))
        standard = b'<!DOCTYPE tv SYSTEM "xmltv.dtd">'
        data = data.replace(b'<tv>', b'\n' + standard + b'\r\n<tv>', 1)
        self.assertEqual(1, len(self.parse(data).airings))
        for other in (
            standard.replace(b'xmltv.dtd', b'http://example.invalid/xmltv.dtd'),
            standard.replace(b'xmltv.dtd', b'file:///nonexistent.dtd'),
            standard[:-1] + b' [<!ENTITY test "forbidden">]>',
            standard + standard,
        ):
            with self.subTest(other=other), self.assertRaises(ValueError):
                self.parse(data.replace(standard, other))
        with self.assertRaises(ValueError):
            self.parse(b'<tv><x>' + standard + b'</x></tv>')
        with self.assertRaises(ValueError):
            self.parse(data.replace(b'<title>Town</title>', b'<title>&unresolved;</title>'))

    def test_unsafe_or_malformed_documents_rejected(self):
        for value in (b'<!DOCTYPE tv><tv/>',
                      b'<!DOCTYPE tv [<!ENTITY test SYSTEM "file:///tmp/never">]><tv/>',
                      b'<not-tv/>', b'<tv>', '<tv/>'.encode('utf-16'), b'<tv>\xff</tv>',
                      ('<tv>' + '<x>' * 20 + '</x>' * 20 + '</tv>').encode()):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.parse(value)
        with self.assertRaises(ValueError):
            self.parse(document(), max_bytes=2)

    def test_all_loaded_sources_and_dedup_with_no_mapping(self):
        extras = provider('MV00000001.0001')
        result = self.parse(document(row('one', extras=extras), row('two', extras=extras)))
        self.assertEqual(2, len(result.airings))
        result = self.parse(document(row('one', extras=extras),
                                     row('one', stop='20261212123000 +0000', extras=extras)))
        self.assertFalse(result.airings)


if __name__ == '__main__':
    unittest.main()
