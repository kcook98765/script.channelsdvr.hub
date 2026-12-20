from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from channels_dvr.guide_library_actions import LibraryActions, LibraryCopy, candidates, current_copy
from channels_dvr.ui_text import FALLBACK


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
            if method == 'GetMovies':
                scope = p['filter']
                def matches(row, clause):
                    got = row.get(clause['field'], '').casefold()
                    value = clause['value'].casefold()
                    return value in got if clause['operator'] == 'contains' else value == got
                rows = [row for row in rows if all(matches(row, clause)
                                                  for clause in scope.get('and', [scope]))]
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
        self.assertEqual((copies, status), ((), 'local_match_unavailable'))

    def test_matching_show_never_plays_homonym_movie_or_arbitrary_episode(self):
        show = {'tvshowid': 1, 'title': 'Same'}
        movie = {'movieid': 2, 'title': 'Same'}
        row = {'title': 'Pilot', 'episodeid': 2, 'tvshowid': 1, 'season': 1, 'episode': 2}
        rpc = fake(shows=[show], movies=[movie], episodes=[row])
        self.assertEqual(candidates(rpc, 'Same', ''), ((), 'library_copy_show_only'))
        movie_rpc = fake(movies=[movie])
        self.assertEqual(candidates(movie_rpc, 'Same', 'Pilot'), ((), 'library_copy_none'))
        self.assertEqual(candidates(movie_rpc, 'Same', 'Pilot', verified_kind='movie')[0], (LibraryCopy('Same', 2),))
        self.assertFalse(candidates(movie_rpc, 'Same', 'Pilot', verified_kind='episode')[0])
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
        self.assertEqual(candidates(fake(movies=[row]), 'Same!', ''), ((), 'library_copy_none'))

    def test_alias_requires_reconfirmation_by_movie_id(self):
        row = {'title': 'Bahía', 'originaltitle': 'Moon Harbor', 'movieid': 2, 'year': 2025}
        copies, _ = candidates(fake(movies=[row]), 'Moon Harbor', 'Caption', 2025, verified_kind='movie')
        self.assertEqual(copies, (LibraryCopy('Bahía', 2, 2025, original_title='Moon Harbor'),))
        calls = []

        def rpc(raw):
            calls.append(json.loads(raw))
            return fake(detail=row)(raw)

        self.assertIs(current_copy(rpc, copies[0]), True)
        self.assertEqual([(c['method'], c['params']) for c in calls], [
            ('VideoLibrary.GetMovieDetails', {'movieid': 2, 'properties': ['title', 'year', 'originaltitle']})
        ])
        with self.assertRaises(ValueError):
            current_copy(fake(detail=dict(row, originaltitle='Another Harbor')), copies[0])

    def test_fallback_playback_requires_choice_and_fresh_evidence(self):
        row = {'title': 'Bahía', 'originaltitle': 'Moon Harbor', 'movieid': 2, 'year': 2025}
        copies, _ = candidates(fake(movies=[row]), 'Moon Harbor', '', 2025)
        for decision, original_title, methods in (
            (-1, 'Moon Harbor', []),
            (1, 'Another Harbor', ['VideoLibrary.GetMovieDetails']),
            (1, 'Moon Harbor', ['VideoLibrary.GetMovieDetails', 'Player.Open']),
        ):
            with self.subTest(decision=decision, original_title=original_title):
                calls = []

                def rpc(raw):
                    request = json.loads(raw)
                    calls.append(request)
                    if request['method'] == 'Player.Open':
                        return json.dumps({'id': 1, 'result': 'OK'})
                    return fake(detail=dict(row, originaltitle=original_title))(raw)

                window = SimpleNamespace(_dispatcher=SimpleNamespace(assert_owner=Mock()),
                                         _owns_playback_foreground=lambda: True,
                                         strings=FALLBACK, t=lambda key: FALLBACK[key])
                dialog = Mock()
                dialog.select.return_value = decision
                with patch('channels_dvr.guide_library_actions.dialog_for', return_value=dialog), \
                      patch('channels_dvr.guide_library_actions.modal_input'):
                    result = LibraryActions(rpc).show(window, object(), copies, lambda: True)
                self.assertEqual([call['method'] for call in calls], methods)
                if 'Player.Open' in methods:
                    self.assertIs(result, True)
                    self.assertEqual(calls[-1]['params'], {'item': {'movieid': 2}})


    def test_explicit_native_info_uses_fresh_episode_metadata_or_falls_back(self):
        copy = LibraryCopy('Pilot', 2, show_id=4, show='Series', season=1, episode=3)
        row = {'episodeid': 2, 'title': 'Pilot', 'tvshowid': 4, 'showtitle': 'Series',
               'season': 1, 'episode': 3, 'plot': 'Local plot', 'file': '/fixture/local.mkv'}
        for choice, detail, opened, current_after_read, calls_info, fallback in (
            (-1, row, True, True, False, False),
            (0, row, True, True, True, False),
            (0, row, False, True, True, True),
            (0, dict(row, episodeid=True), True, True, False, False),
            (0, dict(row, file='plugin://unsafe'), True, True, False, True),
            (0, row, True, False, False, False),
        ):
            with self.subTest(choice=choice, detail=detail, opened=opened):
                calls = []

                def rpc(raw):
                    calls.append(json.loads(raw))
                    return fake(detail=detail)(raw)

                window = SimpleNamespace(_dispatcher=SimpleNamespace(assert_owner=Mock()),
                                         strings=FALLBACK, t=lambda key: FALLBACK[key])
                gui = Mock()
                gui.Dialog.return_value.select.return_value = choice
                gui.Dialog.return_value.info.return_value = opened
                LibraryActions(rpc).show(window, gui, (copy,), lambda: not calls or current_after_read, native=True)
                self.assertEqual(gui.Dialog.return_value.select.call_args.args[1],
                                 ['Kodi video info', FALLBACK['library_copy_play']])
                self.assertEqual([item['method'] for item in calls],
                                 [] if choice < 0 else ['VideoLibrary.GetEpisodeDetails'])
                self.assertEqual(gui.Dialog.return_value.info.called, calls_info)
                self.assertEqual(gui.Dialog.return_value.textviewer.called, fallback)
                if calls_info:
                    tag = gui.ListItem.return_value.getVideoInfoTag.return_value
                    tag.setDbId.assert_called_once_with(2)
                    tag.setMediaType.assert_called_once_with('episode')
                    tag.setTvShowTitle.assert_called_once_with('Series')
                    tag.setEpisode.assert_called_once_with(3)
                    gui.Dialog.return_value.info.assert_called_once_with(gui.ListItem.return_value)
                if fallback:
                    self.assertEqual(gui.Dialog.return_value.textviewer.call_args.args[1], 'Local plot')


class DetailsLinkTests(unittest.TestCase):
    def test_match_only_link_and_back_returns_to_details(self):
        from channels_dvr.event_details_ui import show_event_details
        from channels_dvr.models import ChannelKey, Event
        event = Event('a', ChannelKey('server', 'source', 'one'), 100, 200, 'Same')
        for possible in ((), (LibraryCopy('Same', 3, 1970),)):
            library = SimpleNamespace(preview=Mock(return_value=possible), show=Mock(return_value=False))
            window = SimpleNamespace(_dispatcher=SimpleNamespace(assert_owner=Mock()), selected_indexed_event=Mock(return_value=event),
                                     strings=FALLBACK, _library_actions=library, _chrome=Mock(),
                                     _closed=False, _owns_input=lambda: True, view='Guide', path='fixture')
            with patch('channels_dvr.event_details_ui.selected_text', return_value='Details'), \
                  patch('channels_dvr.event_details_ui.show_scope',
                        side_effect=['library', True] if possible else [True]) as scope:
                show_event_details(window, event, Mock(), gui=object())
                self.assertEqual('library_label' in scope.call_args.kwargs, bool(possible))
                self.assertEqual(scope.call_count, 2 if possible else 1)
                self.assertEqual(library.show.call_count, int(bool(possible)))

    def test_tv_listing_type_is_enforced_for_grid_info_and_pane(self):
        from channels_dvr.event_details_ui import show_event_details
        from channels_dvr.models import AiringFacts, ChannelKey, Event
        event = Event('a', ChannelKey('test', 'source', 'one'), 100, 200,
                      'Same', episode_title='Pilot', facts=AiringFacts(kind='series'))
        calls = []
        fixture = fake(movies=[{'movieid': 2, 'title': 'Same'}])

        def rpc(raw):
            calls.append(json.loads(raw)['method'])
            return fixture(raw)

        library = LibraryActions(rpc)
        window = SimpleNamespace(_dispatcher=SimpleNamespace(assert_owner=Mock()),
            selected_indexed_event=Mock(return_value=event), strings=FALLBACK,
            _library_actions=library, _chrome=Mock(), _closed=False,
            _owns_input=lambda: True, view='Guide', path='fixture')
        for native in (False, True):
            with patch('channels_dvr.event_details_ui.selected_text', return_value='Details'), \
                  patch('channels_dvr.event_details_ui.show_scope', return_value=True) as scope, \
                  patch('channels_dvr.guide_library_actions.modal_input'):
                show_event_details(window, event, Mock(), gui=object(), native=native)
                self.assertNotIn('library_label', scope.call_args.kwargs)
        self.assertEqual(calls, ['VideoLibrary.GetTVShows'] * 2)


class NativeGuideInfoTests(unittest.TestCase):
    def test_hub_yields_and_only_restores_on_plain_back(self):
        from channels_dvr.native_video_info import show
        for outcome in ('back', 'unavailable', 'play', 'browse', 'modal', 'covered_before_info',
                        'media_before_info', 'background'):
            with self.subTest(outcome=outcome):
                state = {'window': 13000, 'playing': False, 'modal': 9999}
                w = Mock(view='Guide', _closed=False, _route=object(), _guide_input=None)
                w._dispatcher = SimpleNamespace(assert_owner=lambda: None)
                w._owns_playback_foreground.return_value = outcome != 'background'
                w._chrome.focus.return_value = 313
                native_close = Mock(side_effect=lambda w: state.update(
                    window=10000, modal=10100 if outcome == 'covered_before_info' else 9999,
                    playing=outcome == 'media_before_info'))
                gui = SimpleNamespace(getCurrentWindowId=lambda: state['window'],
                                      getCurrentWindowDialogId=lambda: state['modal'],
                                      WindowXML=SimpleNamespace(close=native_close))
                monitor = Mock()
                monitor.abortRequested.return_value = False
                host = SimpleNamespace(Monitor=lambda: monitor,
                                       getCondVisibility=lambda _: state['playing'],
                                       getInfoLabel=lambda _: 'synthetic media')

                def info(_):
                    self.assertEqual(state['window'], 10000)
                    if outcome == 'play':
                        state['playing'] = True
                    if outcome == 'browse':
                        state['window'] = 10025
                    if outcome == 'modal':
                        state['modal'] = 10100
                        return False
                    return outcome != 'unavailable'

                dialog = SimpleNamespace(info=Mock(side_effect=info))
                self.assertEqual(show(w, host, gui, dialog, object()), outcome not in ('background', 'unavailable'))
                self.assertEqual(native_close.called, outcome != 'background')
                self.assertEqual(dialog.info.called, outcome not in (
                    'background', 'covered_before_info', 'media_before_info'))
                if outcome in ('back', 'unavailable'):
                    self.assertEqual(w._native_focus_return, (w._route, 313))
                    w.show.assert_called_once_with()
                else:
                    w.show.assert_not_called()
                if outcome in ('play', 'browse', 'modal', 'covered_before_info', 'media_before_info'):
                    w.shutdown.assert_called_once_with(close_native=False)
                else:
                    w.shutdown.assert_not_called()

    def test_native_series_revalidates_same_id_and_rejects_ambiguity(self):
        from channels_dvr.guide_episode_link import current_series
        row = {'tvshowid': 4, 'title': 'Series', 'plot': 'Test plot'}
        for ids, detail, expected in [([4], row, row), ([5], row, None),
                                      ([4, 5], row, None), ([4], dict(row, title='Changed'), None),
                                      ([4], dict(row, tvshowid=True), None)]:
            def rpc(raw):
                req = json.loads(raw)
                if req['method'] == 'VideoLibrary.GetTVShows':
                    result = {'tvshows': [{'tvshowid': i, 'title': 'Series'} for i in ids],
                              'limits': {'start': 0, 'end': len(ids), 'total': len(ids)}}
                else:
                    self.assertEqual(req['method'], 'VideoLibrary.GetTVShowDetails')
                    result = {'tvshowdetails': detail}
                return json.dumps({'id': 1, 'result': result})
            with self.subTest(ids=ids, detail=detail):
                self.assertEqual(current_series(rpc, 'Series', 4), expected)
