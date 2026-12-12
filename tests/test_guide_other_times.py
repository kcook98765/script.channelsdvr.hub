"""Other Times is pure data matching, with no Kodi or DVR access."""
import unittest
from dataclasses import replace

from channels_dvr.guide_other_times import other_times
from channels_dvr.models import AiringFacts, ChannelKey, Event


def event(ident, start, *, title='The Crossing', source='origin', channel='42',
          namespace='dvr', year=None, subtitle='', season=None, number=None, end=None):
    return Event(ident, ChannelKey(namespace, source, channel), start, end, title,
                 episode_title=subtitle, facts=AiringFacts(release_year=year, season=season, episode=number))


class OtherTimesTests(unittest.TestCase):
    def test_same_id_across_sources_and_distinct_airing_on_same_channel(self):
        selected = event('MV123', 100)
        first = event('MV123', 100, source='another')  # Same time, another source.
        second = event('MV123', 260)  # Same channel, another airing.
        foreign = event('MV123', 210, namespace='other-dvr')
        wrong_title = event('MV123', 200, title='The Crossing Again')
        page = other_times(selected, [second, foreign, selected, wrong_title, first], now=150)
        self.assertEqual(page.events, (second, first))
        self.assertFalse(page.truncated)

    def test_movie_strict_title_and_year_fallback_vetoes_conflicting_year(self):
        selected = event('custom:1', 100, year=2019)
        fallback = event('lineup:1', 170, year=2019, title='THE  CROSSING')
        remake_fixed_id = event('custom:1', 180, year=2024)
        no_year = event('lineup:2', 195)
        episode = event('lineup:3', 200, year=2019, subtitle='Pilot', season=1, number=1)
        page = other_times(selected, (remake_fixed_id, fallback, no_year, episode), now=120)
        self.assertEqual(page.events, (fallback,))

    def test_episode_needs_same_number_and_corroboration_without_provider_id(self):
        selected = event('EP123', 100, season=2, number=3, subtitle='Harbor light')
        fallback = event('alt:1', 200, season=2, number=3, subtitle='HARBOR LIGHT')
        numbered_only = event('alt:2', 250, season=2, number=3)
        subtitle_only = event('alt:3', 260, subtitle='Harbor light')
        wrong_number_recycled_id = event('EP123', 300, season=2, number=4, subtitle='Harbor light')
        wrong_subtitle_recycled_id = event('EP123', 400, season=2, number=3, subtitle='Island light')
        self.assertEqual(other_times(selected, (
            wrong_subtitle_recycled_id, wrong_number_recycled_id, numbered_only, subtitle_only, fallback),
            now=150).events, (fallback,))

    def test_live_and_earliest_future_precede_recent_past(self):
        selected = event('ID', 100)
        live = event('ID', 50, end=110)
        nearest = event('ID', 110)
        far = event('ID', 140)
        recent = event('ID', 95, end=100)
        old = event('ID', 30)
        page = other_times(selected, [old, far, live, recent, nearest], now=100)
        self.assertEqual(page.events, (live, nearest, far, recent, old))

    def test_generator_order_bounded_page_and_duplicate_identity(self):
        selected = event('ID', 0)
        first = event('ID', 10)
        second = event('ID', 20)
        third = event('ID', 30)
        dup = replace(first, description='alternate summary')
        page = other_times(selected, (x for x in [third, second, first, dup]), now=0, limit=2)
        self.assertEqual(page.events, (first, second))
        self.assertTrue(page.truncated)
        page = other_times(selected, [first, dup, second, second], now=0, limit=2)
        self.assertEqual(page.events, (first, second))
        self.assertFalse(page.truncated)

    def test_same_airing_with_different_end_is_still_a_single_result(self):
        selected = event('ID', 0)
        first = event('ID', 10)
        self.assertEqual(other_times(selected, [first, replace(first, end=40)], now=30).events, (first,))

    def test_bad_arguments_and_title_only_does_not_match(self):
        selected = event('ID', 0)
        with self.assertRaises(ValueError):
            other_times(selected, [], now=0, limit=True)
        with self.assertRaises(ValueError):
            other_times(selected, [], now=0, limit=49)
        result = other_times(selected, [event('ALT', 10)], now=0)
        self.assertEqual(result.events, ())


if __name__ == '__main__':
    unittest.main()
