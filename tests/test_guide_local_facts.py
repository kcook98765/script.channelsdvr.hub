import json
from types import SimpleNamespace
import unittest

from channels_dvr.guide_local_facts import LocalFacts, read_local_facts


class RPC:
    def __init__(self, **rows):
        self.rows = rows
        self.requests = []

    def __call__(self, request):
        request = json.loads(request)
        self.requests.append(request)
        method = request['method']
        key = method.split('Get')[1].lower()
        return json.dumps({'id': request['id'], 'jsonrpc': '2.0',
                           'result': {key: self.rows.get(key)}})


class GuideLocalFactsTest(unittest.TestCase):
    def test_movie_facts_and_bounded_fields(self):
        rpc = RPC(moviedetails={'movieid': 7, 'title': 'Film', 'genre': ['Drama', 'Drama', 'Comedy'],
                                'votes': '1042', 'rating': 8.6, 'mpaa': 'PG'})
        self.assertEqual(LocalFacts(('Drama', 'Comedy'), 8.6, 1042, 'PG'),
                         read_local_facts(rpc, kind='movie', dbid=7, title='Film'))
        self.assertEqual([{'jsonrpc': '2.0', 'id': 1, 'method': 'VideoLibrary.GetMovieDetails',
                           'params': {'movieid': 7, 'properties': ['title', 'genre', 'rating', 'votes', 'mpaa', 'ratings']}}],
                         rpc.requests)

    def test_stored_critic_percentage_is_not_default_average_or_audience_score(self):
        row = dict(movieid=7, title='Film', rating=8.2, votes='200', mpaa='PG')
        rpc = RPC(moviedetails=row)
        query = dict(kind='movie', dbid=7, title='Film')
        row['ratings'] = {
            'tomatometerallcritics': {'rating': 9.1, 'votes': 47},
            'tomatometeravgcritics': {'rating': 7.4, 'votes': 47},
            'tomatometerallaudience': {'rating': 8.3, 'votes': 250},
        }
        self.assertEqual(read_local_facts(rpc, **query), LocalFacts((), 8.2, 200, 'PG', 91))
        self.assertEqual(len(rpc.requests), 1)
        del row['ratings']['tomatometerallcritics']
        self.assertEqual(read_local_facts(rpc, **query).tomatometer, None)
        for value in (None, '9.0', False, -1, 11, float('nan'), float('inf'), 10**1000):
            row['ratings']['tomatometerallcritics'] = {'rating': value}
            self.assertIsNone(read_local_facts(rpc, **query).tomatometer)
        row['ratings']['tomatometerallcritics'] = {'rating': 0, 'votes': 0}
        self.assertIsNone(read_local_facts(rpc, **query).tomatometer)
        row['ratings']['tomatometerallcritics']['votes'] = 8
        self.assertEqual(read_local_facts(rpc, **query).tomatometer, 0)

    def test_legacy_kodi_retries_only_invalid_optional_property(self):
        base = RPC(moviedetails=dict(movieid=7, title='Film', rating=8.2, votes='200'))
        calls = []
        def rpc(raw):
            request = json.loads(raw)
            calls.append(request)
            if 'ratings' in request['params']['properties']:
                return json.dumps({'id': 1, 'error': {'code': -32602}})
            return base(raw)
        self.assertEqual(read_local_facts(rpc, kind='movie', dbid=7, title='Film').rating, 8.2)
        self.assertEqual(len(calls), 2)
        calls.clear()
        self.assertIsNone(read_local_facts(rpc, kind='movie', dbid=7, title='Film',
                                            active=lambda: not calls))
        self.assertEqual(len(calls), 1)

    def test_preview_prefers_valid_critic_score_without_erasing_certification(self):
        from channels_dvr.guide_screen import _preview_ratings
        from channels_dvr.ui_text import FALLBACK

        w = SimpleNamespace(strings=FALLBACK, t=lambda key, **kwargs: FALLBACK[key].format(**kwargs))
        event = SimpleNamespace(content_rating='PG', quality_rating=None)
        self.assertEqual(_preview_ratings(w, event, LocalFacts(rating=8.2, tomatometer=91)),
                         'PG  ·  Rotten Tomatoes: 91%')
        self.assertEqual(_preview_ratings(w, event, LocalFacts(rating=8.2)), 'PG  ·  Kodi: 8.2/10')
        self.assertEqual(_preview_ratings(w, event, None), 'PG')
        self.assertEqual(_preview_ratings(w, event, LocalFacts(tomatometer=0)),
                         'PG  ·  Rotten Tomatoes: 0%')

    def test_show_facts(self):
        rpc = RPC(tvshowdetails={'tvshowid': 4, 'title': 'Show', 'rating': 8.1,
                                 'genre': ['Documentary'], 'votes': '9'})
        self.assertEqual(LocalFacts(('Documentary',), 8.1, 9),
                         read_local_facts(rpc, kind='show', dbid=4, title='Show'))

    def test_episode_exact_rating_and_verified_show_genre_only(self):
        rpc = RPC(episodedetails={'episodeid': 3, 'tvshowid': 4, 'showtitle': 'Show', 'title': 'Pilot',
                                   'genre': ['Wrong'], 'rating': 8, 'votes': '6'},
                  tvshowdetails={'tvshowid': 4, 'title': 'Show', 'genre': ['Drama'], 'rating': 4, 'mpaa': 'R'})
        lookup = dict(kind='episode', dbid=3, title='Pilot', show_id=4, show_title='Show')
        self.assertEqual(LocalFacts(('Drama',), 8, 6), read_local_facts(rpc, **lookup))
        self.assertNotIn('mpaa', rpc.requests[0]['params']['properties'])
        self.assertEqual(['title', 'genre'], rpc.requests[1]['params']['properties'])
        rpc.rows['tvshowdetails']['tvshowid'] = 5
        self.assertEqual(LocalFacts((), 8, 6), read_local_facts(rpc, **lookup))
        rpc.rows['episodedetails']['tvshowid'] = 5
        self.assertIsNone(read_local_facts(rpc, **lookup))
        self.assertEqual('VideoLibrary.GetEpisodeDetails', rpc.requests[-1]['method'])

    def test_missing_and_invalid_facts_do_not_count_as_guide_replacements(self):
        mutable = {'movieid': 7, 'title': 'Film', 'genre': ['[B]Drama', 7, 'a\x7fb', ''],
                   'mpaa': '[COLOR red]R', 'votes': '1,000'}
        rpc = RPC(moviedetails=mutable)
        for rating in (None, False, '9.0', -1, 11, float('inf'), float('nan'), 0, 10**1000):
            with self.subTest(rating=rating):
                mutable['rating'] = rating
                self.assertEqual(LocalFacts(), read_local_facts(rpc, kind='movie', dbid=7, title='Film'))
        mutable.update(rating=0, votes='1', genre=['Drama'])
        self.assertEqual(LocalFacts(('Drama',), 0, 1),
                         read_local_facts(rpc, kind='movie', dbid=7, title='Film'))

    def test_stale_titles_missing_envelope_and_invalid_ids_fail_closed(self):
        rpc = RPC(moviedetails={'movieid': 7, 'title': 'Film'})
        for invalid in (False, 0, -1, 2147483648, '7'):
            self.assertIsNone(read_local_facts(rpc, kind='movie', dbid=invalid, title='Film'))
        self.assertEqual([], rpc.requests)
        self.assertIsNone(read_local_facts(rpc, kind='movie', dbid=7, title='Different film'))
        self.assertIsNone(read_local_facts(rpc, kind='movie', dbid=8, title='Film'))
        self.assertIsNone(read_local_facts(lambda _: 'not-json', kind='movie', dbid=7, title='Film'))

    def test_selection_change_blocks_secondary_rpc_or_publication(self):
        rpc = RPC(episodedetails={'episodeid': 3, 'tvshowid': 4, 'showtitle': 'Show', 'title': 'Pilot'},
                  tvshowdetails={'tvshowid': 4, 'title': 'Show', 'genre': ['Drama']})
        query = dict(kind='episode', dbid=3, title='Pilot', show_id=4, show_title='Show')
        self.assertIsNone(read_local_facts(rpc, **query, active=lambda: not rpc.requests))
        self.assertEqual(1, len(rpc.requests))
        rpc.requests.clear()
        self.assertIsNone(read_local_facts(rpc, **query, active=lambda: len(rpc.requests) < 2))
        self.assertEqual(2, len(rpc.requests))


if __name__ == '__main__':
    unittest.main()
