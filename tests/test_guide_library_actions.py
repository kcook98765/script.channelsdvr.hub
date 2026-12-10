from dataclasses import replace
import json
import unittest

from channels_dvr.guide_library_actions import LibraryCopy, candidates, current_copy


def fake(shows=(), movies=(), episodes=(), detail=None):
    def rpc(raw):
        req = json.loads(raw)
        p = req['params']
        method = req['method'].rsplit('.', 1)[1]
        if method.endswith('Details'):
            field = 'episodedetails' if method == 'GetEpisodeDetails' else 'moviedetails'
            output = {field: detail}
        else:
            key, rows = {'GetTVShows': ('tvshows', shows), 'GetMovies': ('movies', movies),
                         'GetEpisodes': ('episodes', episodes)}[method]
            assert 'file' not in p['properties']
            cap = p['limits']['end']
            output = {key: list(rows[:cap]), 'limits': {'start': 0, 'end': min(cap, len(rows)), 'total': len(rows)}}
        return json.dumps({'id': 1, 'result': output})
    return rpc


class CopyTests(unittest.TestCase):
    def test_movies_keep_multiple_editions_as_user_choices(self):
        rows = [{'movieid': n, 'title': 'Same', 'year': year} for n, year in [(2, 1970), (3, 2025)]]
        copies, _ = candidates(fake(movies=rows), 'Same', '')
        self.assertEqual(copies, (LibraryCopy('Same', 2, 1970), LibraryCopy('Same', 3, 2025)))
        copies, status = candidates(fake(movies=[dict(row, movieid=i) for i, row in enumerate(rows*4, 1)]), 'Same', '')
        self.assertEqual((copies, status), ((), 'library_copy_too_many'))

    def test_matching_show_never_plays_homonym_movie_or_arbitrary_episode(self):
        show = {'tvshowid': 1, 'title': 'Same'}
        movie = {'movieid': 2, 'title': 'Same'}
        row = {'title': 'Pilot', 'episodeid': 2, 'tvshowid': 1, 'season': 1, 'episode': 2}
        rpc = fake(shows=[show], movies=[movie], episodes=[row])
        self.assertEqual(candidates(rpc, 'Same', ''), ((), 'library_copy_show_only'))
        self.assertEqual(candidates(fake(movies=[movie]), 'Same', 'Pilot'), ((), 'library_copy_none'))
        copies, _ = candidates(rpc, 'Same', 'Pilot')
        self.assertEqual(copies, (LibraryCopy('Pilot', 2, show_id=1, show='Same', season=1, episode=2),))
        with self.assertRaises(ValueError):
            candidates(fake(shows=[show], episodes=[dict(row, tvshowid=7)]), 'Same', 'Pilot')

    def test_altered_library_item_and_inexact_title_cannot_play(self):
        movie = LibraryCopy('Same', 2, 1970)
        row = {'title': 'Same', 'movieid': 2, 'year': 1970, 'plot': 'Example'}
        self.assertIs(current_copy(fake(detail=row), movie), True)
        self.assertEqual(current_copy(fake(detail=row), movie, plot=True), 'Example')
        for changed in (replace(movie, ident=1), replace(movie, year=2025), replace(movie, title='Other')):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                current_copy(fake(detail=row), changed)
        with self.assertRaises(ValueError):
            candidates(fake(movies=[row]), 'Same!', '')


class DetailsLinkTests(unittest.TestCase):
    def test_match_only_link_and_back_returns_to_details(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from channels_dvr.event_details_ui import show_event_details
        from channels_dvr.models import ChannelKey, Event
        from channels_dvr.ui_text import FALLBACK
        event = Event('a', ChannelKey('server', 'source', 'one'), 100, 200, 'Same')
        for possible in ((), (LibraryCopy('Same', 3, 1970),)):
            library = SimpleNamespace(preview=Mock(return_value=possible), show=Mock(return_value=False))
            window = SimpleNamespace(_dispatcher=SimpleNamespace(assert_owner=Mock()), selected_indexed_event=Mock(return_value=event),
                                     strings=FALLBACK, _library_actions=library, _chrome=Mock(),
                                     _closed=False, _owns_input=lambda: True, view='Guide', path='fixture')
            with (patch('channels_dvr.event_details_ui.selected_text', return_value='Details'),
                  patch('channels_dvr.event_details_ui.show_scope',
                        side_effect=['library', True] if possible else [True]) as scope):
                show_event_details(window, event, Mock(), gui=object())
                self.assertEqual('library_label' in scope.call_args.kwargs, bool(possible))
                self.assertEqual(scope.call_count, 2 if possible else 1)
                self.assertEqual(library.show.call_count, int(bool(possible)))
