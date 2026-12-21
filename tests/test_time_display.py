"""Presentation tests leave event epochs, timezone and profile state untouched."""
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock, skipIf
import xml.etree.ElementTree as ET
try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:
    ZoneInfo = None

from channels_dvr.pass_browser import PreviewMatch, prepare_snapshot
from channels_dvr.time_display import TimeDisplay


def epoch(day=3, hour=12, minute=25, second=59):
    return int(datetime(2024, 11, day, hour, minute, second, tzinfo=timezone.utc).timestamp())


def display(mode='regional', offset='when-needed', clock='%I%I:%M:%S %p'):
    settings = {'hub_time_format': mode, 'hub_time_offset': offset}
    region = {'dateshort': '%d.%m.%Y', 'time': clock, 'meridiem': 'vorm./nachm.'}
    return TimeDisplay.from_kodi(SimpleNamespace(getRegion=region.get), SimpleNamespace(getSettingString=settings.get))


class TimeDisplayTests(TestCase):
    def test_kodi_formats_are_captured_and_minutes_default(self):
        profile = display()
        self.assertEqual(profile.stamp(epoch(hour=9), timezone.utc), '03.11.24 09:25 vorm.')
        self.assertEqual(profile.stamp(epoch(), timezone.utc, seconds=True), '03.11.24 12:25:59 nachm.')
        with self.assertRaises(FrozenInstanceError):
            profile.mode = '24h'

    def test_explicit_clock_keeps_kodi_date_and_handles_midnight_noon(self):
        self.assertEqual(display('12h').stamp(epoch(hour=0), timezone.utc), '03.11.24 12:25 AM')
        self.assertEqual(display('12h', 'always').stamp(epoch(hour=12), timezone.utc), '03.11.24 12:25 PM +0000')
        self.assertEqual(display('24h').stamp(epoch(hour=19), timezone.utc), '03.11.24 19:25')

    def test_guide_axis_and_timestamps_respect_default_and_explicit_offset(self):
        from channels_dvr.guide_screen import time_axis

        settings = Path(__file__).resolve().parents[1] / 'script.channelsdvr.hub/resources/settings.xml'
        self.assertEqual(ET.parse(settings).findtext(".//setting[@id='hub_time_offset']/default"), 'when-needed')
        start = epoch(minute=0, second=0)
        default = TimeDisplay.from_kodi(None)
        always = display('24h', 'always')
        self.assertEqual([caption for _, caption in time_axis(start, 3600, timezone.utc)], ['12:00', '12:30'])
        self.assertEqual([caption for _, caption in time_axis(start, 3600, timezone.utc, time_display=always)],
                         ['12:00 +0000', '12:30 +0000'])
        self.assertTrue(default.stamp(start, timezone.utc).endswith('12:00'))
        self.assertTrue(always.stamp(start, timezone.utc).endswith('12:00 +0000'))

    def test_bad_provider_vals_and_missing_sdk_are_safe(self):
        self.assertEqual(display('bogus', 'bogus', '[COLOR red]%_H:%M%Q').clock(epoch(), timezone.utc), '12:25')
        self.assertEqual(TimeDisplay.from_kodi(None).clock(epoch(), timezone.utc), '12:25')
        self.assertEqual(display().stamp(253402300799, timezone.utc), '31.12.99 11:59 nachm.')

    @skipIf(ZoneInfo is None, "requires stdlib IANA timezone support")
    def test_same_hour_dst_both_folds_keep_offsets_even_if_normally_hidden(self):
        try:
            zone = ZoneInfo('America/New_York')
        except ZoneInfoNotFoundError:
            self.skipTest('IANA time zone data not installed')
        first, second, next_ = epoch(hour=5, minute=30), epoch(hour=6, minute=30), epoch(hour=7, minute=30)
        profile = display('12h')
        self.assertEqual(profile.clock(first, zone), '1:30 AM -0400')
        self.assertEqual(profile.clock(second, zone), '1:30 AM -0500')
        self.assertEqual(profile.clock(next_, zone), '2:30 AM')
        self.assertIn('-0400', profile.range(first, second, zone))
        self.assertIn('-0500', profile.range(first, second, zone))

    def test_system_tz_uses_both_roundtrip_candidates(self):
        wall = datetime(2024, 11, 3, 1, 30, tzinfo=timezone.utc)
        a, b = 10.0, 20.0
        with mock.patch('channels_dvr.time_display.mktime', side_effect=(a, b)), \
                mock.patch('channels_dvr.time_display.localtime', return_value=wall.timetuple()):
            from channels_dvr.time_display import _ambiguous
            self.assertTrue(_ambiguous(a, wall, None))

    def test_worker_preview_preformats_without_changing_rows_or_durations(self):
        n = epoch(hour=19)
        row = PreviewMatch(0, 'id', 'Harbor', None, None, None, n, n + 3600, 3600, (), None, None)
        formatter = display('12h')
        snap = prepare_snapshot((row,), n - 5, stamp=lambda value: formatter.stamp(value, timezone.utc))
        self.assertEqual(snap.matches, (row,))
        self.assertIn('7:25 PM', snap.labels[0])
        self.assertIn('8:25 PM', snap.details[0])
        self.assertIn('3600', snap.details[0])
