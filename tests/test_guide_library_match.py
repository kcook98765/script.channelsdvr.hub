import json
from types import SimpleNamespace
import unittest

from channels_dvr.guide_library_match import IdleLibraryMatch, _query, lookup, MOVIES, SHOWS, EPISODES
from channels_dvr.models import AiringFacts, ChannelKey, Event


COLLECTIONS = {SHOWS: ('tvshows', 'tvshowid'), MOVIES: ('movies', 'movieid'),
               EPISODES: ('episodes', 'episodeid')}


def item(title, start=1, subtitle='', year=None):
    return Event(str(start), ChannelKey('test', 'source', 'one'), start, start+60, title,
                 episode_title=subtitle, facts=AiringFacts(release_year=year))


class Rpc:
    def __init__(self, entries=None, *, bad=None, aliases=True, unfiltered=False):
        self.entries = entries or {}
        self.calls = []
        self.bad, self.aliases, self.unfiltered = bad, aliases, unfiltered

    def __call__(self, source):
        req = json.loads(source)
        method, params = req['method'], req['params']
        self.calls.append(req)
        collection, field = COLLECTIONS[method]
        if method == self.bad:
            return json.dumps({'id': req['id'], 'error': {'message': 'private'}})
        search = params['filter']
        clauses = search.get('and', [search])
        if any(c['field'] == 'originaltitle' for c in clauses) and not self.aliases:
            return json.dumps({'id': req['id'], 'error': {'code': -32602}})
        rows = []
        for n, source in enumerate(self.entries.get(method, ()), 1):
            row = dict(source) if isinstance(source, dict) else {'title': source}
            def matches(clause):
                text = row.get(clause['field'], '').casefold()
                value = clause['value'].casefold()
                return value in text if clause['operator'] == 'contains' else value == text
            if self.unfiltered or all(matches(c) for c in clauses):
                rows.append({field: n, **{k: v for k, v in row.items() if k in params['properties']}})
        cap = params['limits']['end']
        return json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': {
            collection: rows[:cap],
            'limits': {'start': 0, 'end': min(len(rows), cap), 'total': len(rows)}}})


class LibraryLookupTests(unittest.TestCase):
    def test_host_prefix_and_guide_subtitle_are_possible_series_only(self):
        guide_title = "Steven Raichlen's Planet Barbecue"
        for subtitle in ('Planet Barbecue', 'Obsessed with Brisket'):
            rpc = Rpc({SHOWS: ['Planet Barbecue'], EPISODES: [subtitle]})
            matches = []
            self.assertEqual(lookup(rpc, guide_title, subtitle, verified_kind='episode',
                                    facts_sink=lambda **row: matches.append(row)), 'local_match_possible_show')
            self.assertEqual(matches, [])
            self.assertTrue(all(req['method'] == SHOWS for req in rpc.calls))
        self.assertEqual(lookup(Rpc({SHOWS: ['Planet Barbecue']*2}), guide_title,
                                'Planet Barbecue', verified_kind='episode'), 'local_match_none')
        self.assertEqual(lookup(Rpc({SHOWS: ['Holiday Special']}), guide_title,
                                'Holiday Special', verified_kind='episode'), 'local_match_none')

    def test_season_and_episode_are_exact_or_stay_series_only(self):
        from channels_dvr.guide_library_actions import candidates
        inner = Rpc({SHOWS:['Harbor']})
        calls = []
        def rpc(raw):
            q=json.loads(raw)
            if q['method'] != EPISODES:
                return inner(raw)
            calls.append(q['params'])
            return json.dumps({'id':1,'result':{'limits':{'start':0,'end':1,'total':1},
                                'episodes':[dict(episodeid=10,title='An Early Start',
                                                 tvshowid=1,season=2,episode=7)]}})
        self.assertEqual(lookup(rpc,'Harbor','An Early-Start',verified_kind='episode',season=2,episode=7),
                         'local_match_episode')
        self.assertEqual(lookup(rpc,'Harbor','Wrong Episode',verified_kind='episode',season=2,episode=7),
                         'local_match_show')
        self.assertEqual(lookup(rpc,'Harbor','',verified_kind='episode',season=2,episode=6),
                         'local_match_show')
        copies, _ = candidates(rpc, 'Harbor', '', verified_kind='episode', season=2, episode=7)
        self.assertEqual([x.ident for x in copies], [10])
        self.assertTrue(all(req['tvshowid']==1 and req['season']==2 and req['limits']['end']==48 for req in calls))
        self.assertTrue(all('file' not in req['properties'] for req in calls))

    def test_single_movie_no_title_and_cross_type_collisions(self):
        self.assertEqual(lookup(Rpc({MOVIES: ['Harbor']}), 'Harbor', ''),
                         'local_match_movie')
        self.assertEqual(lookup(Rpc(), 'Unseen', ''), 'local_match_none')
        self.assertEqual(lookup(Rpc({MOVIES: ['Harbor'], SHOWS: ['Harbor']}),
                                'Harbor', ''), 'local_match_ambiguous')
        self.assertEqual(lookup(Rpc({MOVIES: ['Harbor']*2}), 'Harbor', ''),
                         'local_match_ambiguous')

    def test_episode_lookup_is_scoped_and_distinct_from_show_title(self):
        rpc = Rpc({SHOWS: ['Harbor'], EPISODES: ['Pilot']})
        self.assertEqual(lookup(rpc, 'Harbor', 'Pilot'), 'local_match_episode')
        self.assertEqual([r['method'] for r in rpc.calls], [SHOWS, MOVIES, MOVIES, EPISODES])
        for req in (rpc.calls[0], rpc.calls[-1]):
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
        self.assertEqual(lookup(Rpc({SHOWS: ['Harbor'], EPISODES: ['Pilot']*2}),
                                'Harbor', 'Pilot'), 'local_match_ambiguous')

    def test_unsupported_methods_malformed_or_inexact_results_fail_closed(self):
        for method in ('VideoLibrary.RemoveMovie', 'VideoLibrary.GetMovieDetails'):
            with self.assertRaises(KeyError):
                _query(lambda _: self.fail('RPC called'), method, 'Title')
        self.assertEqual(lookup(Rpc(bad=MOVIES), 'Harbor', ''), 'local_match_unavailable')
        self.assertEqual(lookup(Rpc({SHOWS: ['Other']}, unfiltered=True), 'Harbor', ''),
                         'local_match_unavailable')
        self.assertEqual(lookup(lambda _: 'x'*32769, 'Title', ''), 'local_match_unavailable')
        self.assertEqual(lookup(lambda _: '[]', 'Title', ''), 'local_match_unavailable')

    def test_direct_copy_rechecks_movie_show_collisions_without_changing_details_candidates(self):
        from channels_dvr.guide_library_actions import candidates

        rpc = Rpc({SHOWS: ['Harbor'], EPISODES: [{'title': 'Pilot', 'tvshowid': 1}], MOVIES: ['Harbor']})
        self.assertEqual(candidates(rpc, 'Harbor', 'Pilot', verified_kind='episode')[0], ())
        self.assertEqual(candidates(rpc, 'Harbor', 'Pilot', verified_kind='movie')[0], ())
        self.assertEqual(len(candidates(rpc, 'Harbor', 'Pilot')[0]), 1)

    def test_movie_variants_share_the_same_evidence_in_guide_and_details(self):
        from channels_dvr.guide_library_actions import candidates

        for title, year, movies, expected in (
            ('Crimson Harbor (2025)', None, [{'title': 'Crimson Harbor', 'year': 2025}], 1),
            ('Crimson Harbor', None, [{'title': 'Crimson Harbor [2025]'}], 1),
            ('Zuq (2025)', None, [{'title': 'Zuq', 'year': 2025}], 1),
            ('Harbor: Frost', 2025, [{'title': 'Harbor – Frost', 'year': 2025}], 1),
            ('Harbor: Frost', 2025, [{'title': 'Harbor - Frostbite', 'year': 2025}], 0),
            ('Harbor: Frost', 2025, [{'title': 'Harbor Frost', 'year': 2025}], 0),
            ('Harbor: Frost', 2025, [{'title': 'Harbor - Frost', 'year': 1970}], 0),
            ('Harbor (2025)', None, [{'title': 'Harbor (2025)', 'year': 1970}], 0),
            ('Harbor', 2025, [{'title': 'Bahía', 'originaltitle': 'Harbor', 'year': 2025}], 1),
            ('Harbor', 2025, [{'title': 'Bahía', 'originaltitle': 'Harbor', 'year': 1970}], 0),
            ('Harbor', 2025, [{'title': 'Harbor', 'originaltitle': 'Harbor (1970)', 'year': 2025}], 0),
            ('Harbor', None, [{'title': 'Harbor', 'originaltitle': 'Harbor'}], 1),
        ):
            with self.subTest(title=title, year=year, movies=movies):
                rpc = Rpc({MOVIES: movies})
                self.assertEqual(lookup(rpc, title, 'Broadcaster caption', release_year=year, verified_kind='movie'),
                                 'local_match_movie' if expected else 'local_match_none')
                copies, _ = candidates(rpc, title, 'Broadcaster caption', year, verified_kind='movie')
                self.assertEqual(len(copies), expected)
                for request in rpc.calls:
                    if request['method'] == MOVIES:
                        params = request['params']
                        self.assertEqual(params['limits'], {'start': 0, 'end': 6})
                        self.assertNotIn('file', params['properties'])

    def test_typographic_variants_match_in_guide_and_explicit_movie_info(self):
        from channels_dvr.guide_library_actions import candidates

        cases = (
            ('Planes, Trains and Automobiles (1987)', 'Planes, Trains & Automobiles'),
            ('Planes, Trains & Automobiles', 'Planes, Trains, and Automobiles'),
            ('Planes, Trains, & Automobiles', 'Planes, Trains and Automobiles'),
            ('Rock and Roll', 'Rock ＆ Roll'),
            ("Ocean's Eleven", 'Ocean’s Eleven'),
            ('“A Quiet Place”', '"A Quiet Place"'),
            ('Spider‑Man', 'Spider-Man'),
            ('Harbor Frost', 'Harbor\u00a0  Frost'),
        )
        for guide, library in cases:
            with self.subTest(guide=guide, library=library):
                movie = {'title': library, 'year': 1987}
                for a, b in ((guide, movie), (library, {'title': guide, 'year': 1987})):
                    rpc = Rpc({MOVIES: [b]})
                    self.assertEqual(lookup(rpc, a, '', release_year=1987, verified_kind='movie'),
                                     'local_match_movie')
                    self.assertEqual([c.title for c in candidates(
                        rpc, a, '', 1987, verified_kind='movie')[0]], [b['title']])
                    self.assertLessEqual(len(rpc.calls), 8)
                    for request in rpc.calls:
                        q = request['params']['filter']
                        if 'and' in q:
                            self.assertLessEqual(len(q['and']), 3)
                            self.assertTrue(all(x['value'].isalnum() for x in q['and']))

    def test_normalization_does_not_guess_when_identity_is_unclear(self):
        for guide, library in (
            ('Research & Development', 'Research and Development II'),
            ('Research & Development', 'Development and Research'),
            ('Best vs. Worst', 'Best and Worst'),
            ('Love + Mercy', 'Love and Mercy'),
            ('R&D Workshop', 'R and D Workshop'),
            ('Harbor and Frost', 'Harbor Frost'),
            ('Harbor: Frost', 'Harbor Frost'),
            ('The Harbor', 'Harbor'),
            ('Creme Brulee', 'Crème Brûlée'),
            ('Rock and Roll', 'Rock & Roll: Live'),
        ):
            with self.subTest(guide=guide, library=library):
                rpc = Rpc({MOVIES: [{'title': library, 'year': 2025}]})
                self.assertEqual(lookup(rpc, guide, '', release_year=2025, verified_kind='movie'),
                                 'local_match_none')
        guide = 'Rock and Roll'
        variant = {'title': 'Rock & Roll', 'year': 1990}
        direct = {'title': guide, 'year': 1990}
        self.assertEqual(lookup(Rpc({MOVIES: [variant, direct]}), guide, '', release_year=1990,
                                verified_kind='movie'), 'local_match_ambiguous')
        self.assertEqual(lookup(Rpc({MOVIES: [variant]}), guide, '', release_year=1970,
                                verified_kind='movie'), 'local_match_none')
        self.assertEqual(lookup(Rpc({MOVIES: [variant, {'title': guide}]}), guide, '',
                                release_year=1990, verified_kind='movie'), 'local_match_ambiguous')
        self.assertEqual(lookup(Rpc({MOVIES: [variant], SHOWS: [guide]}), guide, '',
                                release_year=1990, verified_kind='movie'), 'local_match_ambiguous')
        self.assertEqual(lookup(Rpc({MOVIES: [variant], SHOWS: ['Rock & Roll']}), guide, '',
                                release_year=1990, verified_kind='movie'), 'local_match_ambiguous')
        self.assertEqual(lookup(Rpc({MOVIES: [variant]*7}), guide, '', release_year=1990,
                                verified_kind='movie'), 'local_match_unavailable')

    def test_tv_variant_suggests_series_without_claiming_an_episode(self):
        titles = {SHOWS: ['Living & Learning']}
        evidence = []
        self.assertEqual(lookup(Rpc(titles), 'Living and Learning', 'Sunday', verified_kind='episode',
                                season=2, episode=7, facts_sink=lambda **x: evidence.append(x)),
                         'local_match_possible_show')
        self.assertEqual(evidence, [])
        self.assertEqual(lookup(Rpc({SHOWS: titles[SHOWS]*2}), 'Living and Learning', 'Sunday',
                                verified_kind='episode'), 'local_match_none')

    def test_missing_and_conflicting_year_evidence_stays_unverified(self):
        self.assertEqual(lookup(Rpc({MOVIES: ['Harbor']}), 'Harbor', '', release_year=2025),
                         'local_match_unavailable')
        self.assertEqual(lookup(Rpc({MOVIES: ['Harbor (2025)']}), 'Harbor (2025)', '',
                                release_year=1970), 'local_match_unavailable')
        movies = [{'title': 'Harbor', 'year': 1970}, {'title': 'Harbor (2025)', 'year': 2025}]
        self.assertEqual(lookup(Rpc({MOVIES: movies}), 'Harbor', ''), 'local_match_ambiguous')
        self.assertEqual(lookup(Rpc({MOVIES: movies}), 'Harbor', '', release_year=2025), 'local_match_movie')
        self.assertEqual(lookup(Rpc({MOVIES: movies + ['Harbor']}), 'Harbor', '', release_year=2025),
                         'local_match_ambiguous')

    def test_native_alias_rejection_and_bounded_candidate_pages(self):
        from channels_dvr.guide_library_actions import candidates

        rpc = Rpc({MOVIES: [{'title': 'Harbor', 'year': 2025}]}, aliases=False)
        self.assertEqual(lookup(rpc, 'Harbor (2025)', ''), 'local_match_movie')
        for count in (6, 7):
            rpc = Rpc({MOVIES: ['Harbor Apartment']*count})
            self.assertEqual(lookup(rpc, 'Harbor', ''), 'local_match_unavailable')
            self.assertEqual(candidates(rpc, 'Harbor', ''), ((), 'local_match_unavailable'))
        rpc = Rpc({MOVIES: ['Harbor_Dawn', 'HarborX%Dawn']})
        self.assertEqual(lookup(rpc, 'Harbor_%Dawn', ''), 'local_match_none')
        self.assertTrue(all(req['params']['filter']['value'] == 'Harbor'
                            for req in rpc.calls if req['method'] == MOVIES))

    def test_show_collision_on_movie_variant_is_not_a_movie_or_episode(self):
        from channels_dvr.guide_library_actions import candidates

        rpc = Rpc({SHOWS: ['Harbor - Frost'], MOVIES: ['Harbor: Frost (2025)']})
        self.assertEqual(lookup(rpc, 'Harbor: Frost', 'Caption', verified_kind='movie'), 'local_match_ambiguous')
        self.assertEqual(candidates(rpc, 'Harbor: Frost', 'Caption', verified_kind='movie'), ((), 'local_match_unavailable'))
        self.assertFalse(any(req['method'] == EPISODES for req in rpc.calls))


class IdleLookupTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.jobs = []
        self.rpc = Rpc({MOVIES: [{'title': 'Harbor', 'year': 2025}]})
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
        # One bounded optional movie details read, then no extra lookup on revisit.
        self.assertEqual(len(self.rpc.calls), 4)
        self.assertEqual(self.rpc.calls[-1]['method'], 'VideoLibrary.GetMovieDetails')
        self.now += 70
        self.ui.poll(None)
        self.ui.poll(event)
        self.wait()
        self.ui.poll(event)
        self.assertEqual(len(self.jobs), 1)

    def test_release_year_is_part_of_the_idle_cache_key(self):
        for year, expected in ((2025, 'local_match_movie'), (1970, 'local_match_none')):
            event = item('Harbor', year=year)
            self.assertFalse(self.ui.poll(event, quiet_elapsed=True))
            self.jobs.pop()()
            self.assertEqual(self.ui.poll(event), expected)

    def test_kind_is_in_all_focus_proofs_and_rejects_stale_movie_facts_for_tv(self):
        from dataclasses import replace
        from unittest.mock import patch
        movie = replace(item('Harbor'), facts=AiringFacts(kind='movie'))
        tv = replace(movie, facts=AiringFacts(kind='series'))
        local = object()
        with patch('channels_dvr.guide_local_facts.read_local_facts', return_value=local):
            self.assertFalse(self.ui.poll(movie, quiet_elapsed=True))
            self.jobs.pop()()
        self.assertEqual(self.ui.poll(movie), 'local_match_movie')
        self.assertIsNotNone(self.ui.copy_proof(movie))
        self.assertIs(self.ui.facts_for(movie), local)
        self.assertIsNone(self.ui.copy_proof(tv))
        self.assertIsNone(self.ui.facts_for(tv))
        self.assertFalse(self.ui.poll(tv, quiet_elapsed=True))
        self.jobs.pop()()
        self.assertEqual(self.ui.poll(tv), 'local_match_none')
        series = replace(item('A Series'), facts=AiringFacts(kind='series'))
        self.rpc.entries[SHOWS] = ['A Series']
        self.assertFalse(self.ui.poll(series, quiet_elapsed=True))
        self.jobs.pop()()
        self.assertEqual(self.ui.poll(series), 'local_match_show')
        self.assertIsNotNone(self.ui.series_proof(series))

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


class GuideMediaTypeRegressionTests(unittest.TestCase):
    def test_previews_never_label_an_episode_as_a_movie(self):
        from test_guide_library_actions import fake
        rpc = fake(movies=[{'movieid': 2, 'title': 'Same'}])
        facts = []
        self.assertEqual(lookup(rpc, 'Same', 'Pilot', verified_kind='episode',
                                facts_sink=lambda **row: facts.append(row)), 'local_match_none')
        self.assertEqual(lookup(rpc, 'Same', '', verified_kind='episode'), 'local_match_none')
        self.assertEqual(lookup(rpc, 'Same', 'Pilot'), 'local_match_none')
        self.assertFalse(facts)
        self.assertEqual(lookup(rpc, 'Same', 'Caption', verified_kind='movie'), 'local_match_movie')
