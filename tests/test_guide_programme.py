"""Synthetic contracts for the Guide programme pane and its write boundary."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from channels_dvr.guide_index import IndexInput, build_index
from channels_dvr.guide_programme_ui import info_label, show_other_times
from channels_dvr.guide_projection import ChannelProjection
from channels_dvr.guide_recording import recording_action
from channels_dvr.metadata_models import guide_window
from channels_dvr.models import AiringFacts, Channel, ChannelKey, Event, Job
from channels_dvr.normalization import DataState
from channels_dvr.recording_commands import RecordingError, RecordingPlan
from channels_dvr.recording_worker import RecordingResult, RecordingWorker
from channels_dvr.session import Presentation
from channels_dvr.ui_text import FALLBACK, text

NOW = 1_800_000_000
A = ChannelKey('synthetic', 'antenna', '01')
B = ChannelKey('synthetic', 'cable', '01')
EVENT = Event('programme', A, NOW + 3600, NOW + 5400, 'Synthetic programme')
JOB = Job('scheduled', 'Different display text', EVENT.start, EVENT.end, (A,), (EVENT.id,))


def publication(items=(), state=None, **kwargs):
    return replace(Presentation(items, state or (DataState.READY if items else DataState.EMPTY),
                                False, False, NOW, 0, '', '', bool(items)), **kwargs)


class GuideProgrammeTests(unittest.TestCase):
    def test_info_label_from_admitted_channels_facts(self):
        channel = Channel(A, '1', 'Station')
        for facts, label in (
            ({'Categories': ['Movie'], 'SeriesID': 'incidental'}, 'guide_movie_info'),
            ({'Categories': ['Series']}, 'guide_series_info'),
            ({'SeasonNumber': 0, 'EpisodeNumber': 2}, 'guide_series_info'),
            ({'SeriesID': 'series', 'EpisodeTitle': 'Second'}, 'guide_series_info'),
            ({'SeriesID': 'uncorroborated', 'ReleaseYear': 2000}, 'guide_other_info'),
            ({'Categories': 'Movie'}, 'guide_other_info'),
        ):
            with self.subTest(facts=facts):
                row = {'Channel': {'DeviceID': A.source_id, 'ChannelID': A.channel_id},
                       'Airings': [{'ProgramID': 'p', 'Title': 'Same Kodi title', 'Time': NOW,
                                    'Duration': 600, **facts}]}
                batch = guide_window([row], (channel,), A.namespace, NOW)
                self.assertEqual(info_label(batch.items[0]), label)

    def test_other_times_includes_other_sources_and_has_read_only_details(self):
        station = Channel(A, '1', 'First', source_name='Antenna lineup')
        alternative = Channel(B, '14', 'Second', source_name='Cable lineup')
        earlier = replace(EVENT, channel=B, start=NOW + 600, end=NOW + 1800)
        later = replace(EVENT, channel=B, start=NOW + 4000, end=NOW + 5800)
        same_title = replace(later, id='different-programme', start=NOW + 4100)
        horizon = (NOW, NOW + 7200)
        source = IndexInput((EVENT, later, earlier, same_title), (station, alternative),
                            A.namespace, 'fixture', horizon, NOW, 1, object(), object())
        product = build_index(source)
        guide = SimpleNamespace(channels=(station,), current_product=product, projection=ChannelProjection())
        anchor = object()
        chrome = SimpleNamespace(selection=anchor, selection_current=lambda value: value is anchor)
        w = SimpleNamespace(guide=guide, _live_session=object(), _chrome=chrome,
                            selected_indexed_event=lambda: EVENT, _owns_input=lambda: True,
                            utc_now=lambda: NOW + 3000, _current_data=lambda: publication(state=DataState.PARTIAL),
                            strings=FALLBACK, t=lambda key, **kwargs: text(FALLBACK, key, **kwargs),
                            time_display=SimpleNamespace(stamp=lambda n, **_: f'time:{n}'), path='fixture')
        dialog = Mock()
        dialog.select.return_value = 1
        get_dialog = patch('channels_dvr.guide_programme_ui.dialog_for', return_value=dialog)
        with get_dialog, patch('channels_dvr.guide_programme_ui.show_scope', return_value=True) as scope:
            show_other_times(w, object())
            labels = dialog.select.call_args.args[1]
            self.assertEqual(len(labels), 3)
            self.assertIn('Partial loaded Guide', labels[0])
            self.assertIn(f'time:{NOW} – time:{NOW + 7200}', labels[0])
            self.assertIn(f'time:{earlier.start}  ·  14 Second  ·  Cable lineup', labels[1])
            self.assertIn(f'time:{later.start}  ·  14 Second  ·  Cable lineup', labels[2])
            self.assertIn('14 Second', scope.call_args.args[2])
            self.assertIn(f'time:{earlier.start}', scope.call_args.args[2])
            self.assertIs(w.selected_indexed_event(), EVENT)

            scope.reset_mock()
            def replace_publication(*_):
                guide.current_product = object()
                return 1

            dialog.select.side_effect = replace_publication
            show_other_times(w, object())
            scope.assert_not_called()

    def test_known_series_title_and_year_are_insufficient_for_other_times(self):
        from channels_dvr.guide_other_times import other_times
        series = replace(EVENT, facts=AiringFacts(release_year=2020, kind='series'))
        movie = replace(EVENT, channel=B, facts=AiringFacts(release_year=2020, kind='movie'))
        unclassified = replace(movie, id='different', facts=AiringFacts(release_year=2020))
        self.assertEqual(other_times(series, (movie, unclassified), now=NOW).events, ())

    def test_record_action_requires_fresh_unique_scoped_job(self):
        title_only = replace(JOB, title=EVENT.title, event_ids=())
        unscoped = replace(JOB, candidates=())
        owned = RecordingResult('status', 'owned', 1, EVENT, True, owned_job_id=JOB.id,
                                owned_airing=(EVENT.id, EVENT.start))
        for rows, evidence, label, reason in (
            ((JOB,), None, 'guide_cancel_rec', None),
            ((title_only,), None, 'guide_record', 'guide_record_scope_unverified'),
            ((unscoped,), None, 'guide_record', 'guide_record_scope_unverified'),
            ((unscoped,), owned, 'guide_cancel_rec', None),
            ((unscoped,), replace(owned, event=replace(EVENT, channel=B)), 'guide_record',
             'guide_record_scope_unverified'),
            ((JOB, replace(JOB, id='second')), owned, 'guide_record', 'guide_record_ambiguous'),
            ((replace(JOB, candidates=(B,)),), owned, 'guide_record', None),
        ):
            with self.subTest(rows=rows, evidence=evidence):
                result = recording_action(EVENT, publication(rows), NOW, create_allowed=True, owned=evidence)
                self.assertEqual((result.label, result.reason), (label, reason))
        for jobs in (publication((JOB,), DataState.PARTIAL), publication((JOB,), stale=True), None):
            result = recording_action(EVENT, jobs, NOW, create_allowed=True, owned=owned)
            self.assertEqual(result.reason, 'guide_record_jobs_unavailable')
        self.assertFalse(recording_action(EVENT, publication(), NOW, create_allowed=False).enabled)
        self.assertFalse(recording_action(EVENT, publication(), EVENT.start, create_allowed=True).enabled)

    def test_worker_refuses_to_cancel_a_different_owned_job_even_with_valid_token(self):
        worker = RecordingWorker(SimpleNamespace(namespace=A.namespace), '/unused',
                                 write_allowed=lambda _: True, clock=lambda: NOW)
        worker._storage = Mock()
        worker._transport = Mock()
        worker._client = Mock()
        worker._plan = RecordingPlan.from_airing(
            {'ProgramID': EVENT.id, 'Title': EVENT.title, 'Time': EVENT.start,
             'Duration': 1800, 'Channel': A.channel_id}, now=NOW)
        worker._event = EVENT
        worker._command = Mock()
        worker._command.private_checkpoint.return_value = {'returned_id': JOB.id}
        for event, job_id in ((EVENT, 'different-job'), (replace(EVENT, channel=B), JOB.id),
                              (replace(EVENT, id='other-event'), JOB.id)):
            with self.subTest(event=event, job_id=job_id), self.assertRaises(RecordingError) as error:
                worker._execute('cancel', event, worker._token, True, job_id=job_id)
            self.assertEqual(error.exception.code, 'ownership_unverified')
        worker._command.cancel_owned.assert_not_called()


class GuideLibraryJumpTests(unittest.TestCase):
    def test_exact_copy_only_and_stale_proof_is_refused(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from channels_dvr.guide_programme_ui import open_library
        event=SimpleNamespace(facts=SimpleNamespace(kind='movie'))
        for drift, ident in ((False, 10), (True, 10), (False, 20)):
            with self.subTest(drift=drift, ident=ident):
                native=SimpleNamespace(ident=ident)
                anchor, proof=object(),(object(), 60, 'local_match_movie', 10)
                match=Mock(side_effect=[proof,object() if drift else proof])
                library=Mock()
                library.preview.return_value=(native,)
                w=SimpleNamespace(selected_indexed_event=lambda:event,_guide_input=SimpleNamespace(copy_proof=match),
                    _chrome=SimpleNamespace(selection=anchor,selection_current=lambda a:a is anchor, guide_region='pane'),
                    _owns_playback_foreground=lambda:True,_library_actions=library,t=lambda key:key)
                with patch('channels_dvr.guide_programme_ui.dialog_for') as dialog:
                    open_library(w,Mock())
                    self.assertEqual(not drift and ident != 10, dialog.return_value.ok.called)
                library.preview.assert_called_once_with(w,event,verified_kind='movie')
                self.assertEqual(not drift and ident == 10,library.show_exact_info.called)
                library.show.assert_not_called()


class GuideRecordingVisibilityTests(unittest.TestCase):
    def test_cancel_requires_right_permission_or_explicit_pass_review(self):
        from types import SimpleNamespace
        from channels_dvr.dvr_write_controls import PASS_REMOVE, RECORD_CANCEL
        from channels_dvr.guide_recording import RecordingAction
        from channels_dvr.ui_navigation import command_label
        exact = RecordingAction('guide_cancel_rec', True, 'job')
        uncertain = RecordingAction(enabled=True, reason='guide_record_scope_unverified')
        for kind, action, permissions, expected in (
            ('movie', exact, {PASS_REMOVE}, None),
            ('movie', exact, {RECORD_CANCEL}, 'guide_cancel_rec'),
            ('series', exact, {PASS_REMOVE}, None),
            ('series', uncertain, {PASS_REMOVE}, None),
            ('series', uncertain, {RECORD_CANCEL}, None),
            ('series', exact, {RECORD_CANCEL, PASS_REMOVE}, 'guide_recording_options'),
            ('series', exact, set(), None),
            ('series', RecordingAction(), {RECORD_CANCEL, PASS_REMOVE}, None),
        ):
            with self.subTest(kind=kind, action=action, permissions=permissions):
                w = SimpleNamespace(_closed=False, view='Guide',
                    _chrome=SimpleNamespace(guide_region='pane'),
                    selected_indexed_event=lambda: SimpleNamespace(facts=SimpleNamespace(kind=kind)),
                    _recording_ui=SimpleNamespace(pane_action=lambda _: action),
                    dvr_write_allowed=lambda key: key in permissions)
                self.assertEqual(command_label(w, 'guide.record'), expected)
                check = (kind == 'series' and PASS_REMOVE in permissions and action.enabled
                         and (action is uncertain or (action is exact and RECORD_CANCEL not in permissions)))
                self.assertEqual(command_label(w, 'guide.pass_check'), 'guide_pass_check' if check else None)
