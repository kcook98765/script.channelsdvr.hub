import json
from types import SimpleNamespace
import unittest

from channels_dvr.guide_library_match import IdleLibraryMatch, _query, lookup, MOVIES, SHOWS, EPISODES
from channels_dvr.models import ChannelKey, Event


COLLECTIONS = {SHOWS: ('tvshows', 'tvshowid'), MOVIES: ('movies', 'movieid'),
               EPISODES: ('episodes', 'episodeid')}


def item(title, start=1, subtitle=''):
    return Event(str(start), ChannelKey('test', 'source', 'one'), start, start+60, title,
                 episode_title=subtitle)


class Rpc:
    def __init__(self, entries=None, *, bad=None):
        self.entries = entries or {}
        self.calls = []
        self.bad = bad

    def __call__(self, source):
        req = json.loads(source)
        method, params = req['method'], req['params']
        self.calls.append(req)
        collection, field = COLLECTIONS[method]
        if method == self.bad:
            return json.dumps({'id': req['id'], 'error': {'message': 'private'}})
        values = self.entries.get((method, params['filter']['value']), ())
        return json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': {
            collection: [{'title': title, field: n} for n, title in enumerate(values[:2], 1)],
            'limits': {'start': 0, 'end': min(len(values), 2), 'total': len(values)}}})


class LibraryLookupTests(unittest.TestCase):
    def test_single_movie_no_title_and_cross_type_collisions(self):
        self.assertEqual(lookup(Rpc({(MOVIES, 'Harbor'): ['Harbor']}), 'Harbor', ''),
                         'local_match_movie')
        self.assertEqual(lookup(Rpc(), 'Unseen', ''), 'local_match_none')
        self.assertEqual(lookup(Rpc({(MOVIES, 'Harbor'): ['Harbor'], (SHOWS, 'Harbor'): ['Harbor']}),
                                'Harbor', ''), 'local_match_ambiguous')
        self.assertEqual(lookup(Rpc({(MOVIES, 'Harbor'): ['Harbor']*99}), 'Harbor', ''),
                         'local_match_ambiguous')

    def test_episode_lookup_is_scoped_and_distinct_from_show_title(self):
        rpc = Rpc({(SHOWS, 'Harbor'): ['Harbor'], (EPISODES, 'Pilot'): ['Pilot']})
        self.assertEqual(lookup(rpc, 'Harbor', 'Pilot'), 'local_match_episode')
        self.assertEqual([r['method'] for r in rpc.calls], [SHOWS, MOVIES, EPISODES])
        for req in rpc.calls:
            params = req['params']
            self.assertEqual(params['properties'], ['title'])
            self.assertEqual(params['limits'], {'start': 0, 'end': 2})
            self.assertEqual(params['filter']['field'], 'title')
            self.assertEqual(params['filter']['operator'], 'is')
            self.assertEqual(set(params), {'properties', 'limits', 'filter'} |
                             ({'tvshowid'} if req['method'] == EPISODES else set()))
        self.assertEqual(rpc.calls[-1]['params']['tvshowid'], 1)
        self.assertEqual(lookup(rpc, 'Harbor', 'Missing episode'), 'local_match_show')
        self.assertEqual(lookup(rpc, 'Harbor', 'Harbor'), 'local_match_show')
        self.assertEqual(lookup(Rpc({(SHOWS, 'Harbor'): ['Harbor'], (EPISODES, 'Pilot'): ['Pilot']*2}),
                                'Harbor', 'Pilot'), 'local_match_ambiguous')

    def test_unsupported_methods_malformed_or_inexact_results_fail_closed(self):
        for method in ('VideoLibrary.RemoveMovie', 'VideoLibrary.GetMovieDetails'):
            with self.assertRaises(KeyError):
                _query(lambda _: self.fail('RPC called'), method, 'Title')
        self.assertEqual(lookup(Rpc(bad=MOVIES), 'Harbor', ''), 'local_match_unavailable')
        self.assertEqual(lookup(Rpc({(MOVIES, 'Harbor'): ['Other']}), 'Harbor', ''),
                         'local_match_unavailable')
        self.assertEqual(lookup(lambda _: 'x'*32769, 'Title', ''), 'local_match_unavailable')
        self.assertEqual(lookup(lambda _: '[]', 'Title', ''), 'local_match_unavailable')


class IdleLookupTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.jobs = []
        self.rpc = Rpc({(MOVIES, 'Harbor'): ['Harbor']})
        self.ui = IdleLibraryMatch(self.rpc, clock=lambda: self.now, start=self.jobs.append)

    def wait(self):
        self.now += .25

    def test_waits_then_reuses_cache_only_after_new_focus_dwell(self):
        event = item('Harbor')
        self.assertFalse(self.ui.poll(event))
        self.now += .19
        self.assertFalse(self.ui.poll(event))
        self.assertFalse(self.jobs)
        self.now += .02
        self.assertFalse(self.ui.poll(event))
        self.assertEqual(len(self.jobs), 1)
        self.jobs.pop()()
        self.assertEqual(self.ui.poll(event), 'local_match_movie')
        self.assertFalse(self.ui.poll(item('Harbor', 2)))
        self.wait()
        self.assertEqual(self.ui.poll(item('Harbor', 2)), 'local_match_movie')
        self.assertEqual(len(self.rpc.calls), 2)
        self.now += 70
        self.ui.poll(None)
        self.ui.poll(event)
        self.wait()
        self.ui.poll(event)
        self.assertEqual(len(self.jobs), 1)

    def test_focus_loss_cancels_worker_and_prevents_more_reads(self):
        event = item('Harbor')
        self.ui.poll(event)
        self.wait()
        self.ui.poll(event)
        stop = SimpleNamespace(count=0)
        def query(source):
            stop.count += 1
            self.ui.invalidate()
            return self.rpc(source)
        self.ui._rpc = query
        self.jobs.pop()()
        self.assertEqual(stop.count, 1)
        self.assertFalse(self.ui.poll(event))
        self.assertFalse(self.ui.poll(None))
        self.assertFalse(self.ui.poll(item('a\x00b')))
        self.assertFalse(self.ui.poll(item('a'*161)))
        self.assertFalse(self.jobs)

    def test_one_in_flight_never_displays_old_focus_result(self):
        a, b = item('Harbor'), item('Elsewhere', 2)
        self.ui.poll(a)
        self.wait()
        self.ui.poll(a)
        self.ui.poll(b)
        self.wait()
        self.assertFalse(self.ui.poll(b))
        self.assertEqual(len(self.jobs), 1)
        self.jobs.pop()()
        self.assertFalse(self.rpc.calls)
        self.ui.poll(b)
        self.jobs.pop()()
        self.assertEqual(self.ui.poll(b), 'local_match_none')
        self.ui.close()
        self.assertFalse(self.ui.poll(b))
