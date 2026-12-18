"""Stock Guide dialogs and serial writes against a synthetic HTTP transport."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from channels_dvr.dvr_write_controls import PASS_CREATE
from channels_dvr.metadata_models import GuideChannelLookup, guide_window
from channels_dvr.models import Job
from channels_dvr.normalization import DataState
from channels_dvr.operation_storage import DB_NAME
from channels_dvr.pass_preview import PreviewError, selected_series
from channels_dvr.recording_commands import RecordingError
from channels_dvr.recording_journal import PrivateJournal
from channels_dvr.recording_worker import selected_plan
from channels_dvr.ui_navigation import GUIDE_CONTEXT, GUIDE_MORE, command_label, execute_command
from channels_dvr.ui_text import FALLBACK
from test_matrix_guide_recording import GuideRecordingFixture


POST = ('POST', '/dvr/jobs/new')
DELETE = ('DELETE', '/dvr/jobs/fixture-owned')
GUIDE = ('GET', '/devices/ANY/guide')


class StockGuideRecordingTests(GuideRecordingFixture):
    matrix = False

    def setUp(self):
        super().setUp()
        self.dialog = self.modal.native
        self.dialog.select.return_value = 0  # Record this episode.
        self.dialog.yesno.return_value = True
        scope = patch('channels_dvr.event_details_ui.show_scope', return_value=True)
        self.scope = scope.start()
        self.addCleanup(scope.stop)

    def run_command(self, code='guide.record'):
        self.assertTrue(execute_command(self.w, self.modal.gui, code))
        self.settle()
        self.ui.poll()
        self.settle()
        self.ui.poll()

    def ordinary_airing(self):
        self.dvr.airing['Categories'] = ['Movie']
        self.event, = guide_window(self.dvr.guide, self.w.repository.channels,
                                   self.config.namespace, self.event.start).items
        self.selected = self.event
        self.w.repository.events = (self.event,)

    def test_native_episode_scope_default_no_then_fresh_create_and_owned_cancel(self):
        self.dialog.yesno.return_value = False
        self.run_command()
        self.assertEqual(self.dvr.calls.count(GUIDE), 1)
        self.assertEqual(self.dvr.writes, [])
        self.journal.save.assert_not_called()

        confirmation_returned = []

        def confirm(*args, **kwargs):
            self.assertEqual(kwargs['defaultbutton'], 10)
            self.assertEqual(self.scope.call_args.args[1], FALLBACK['recording_scope_title'])
            for label in ('Fixture episode', '7 Fixture station', 'Fixture source'):
                self.assertIn(label, self.scope.call_args.args[2])
            confirmation_returned.append(len(self.dvr.calls))
            return True

        self.dialog.yesno.side_effect = confirm
        self.run_command()
        self.assertEqual(self.dvr.writes, [POST])
        calls = self.dvr.calls[confirmation_returned[0]:self.dvr.calls.index(POST)]
        self.assertLess(calls.index(('GET', '/status')), calls.index(('GET', '/api/v1/channels')))
        self.assertIn(GUIDE, calls)
        self.assertEqual(self.dvr.rows['fixture-owned']['Airing'], self.dvr.airing)
        self.assertEqual(self.ui._owned_result.state, 'owned')

        self.publish_jobs()
        self.assertEqual(command_label(self.w, 'guide.record'), 'guide_recording_options')
        self.dialog.yesno.side_effect = None
        self.dialog.yesno.return_value = True
        self.run_command()
        self.assertEqual(self.dvr.writes, [POST, DELETE])
        self.assertEqual(self.dvr.calls[self.dvr.calls.index(DELETE) + 1:],
                         [('GET', '/dvr/jobs'), ('GET', '/api/v1/jobs')])

    def test_ordinary_pane_rejects_changed_or_unavailable_guide_after_yes(self):
        self.ordinary_airing()
        original = dict(self.dvr.airing)
        cases = ({'Title': 'Replaced feature'}, {'Duration': 1200}, {'OpaqueField': 'changed raw payload'},
                 {'Time': self.event.start + 60}, None)
        for update in cases:
            with self.subTest(update=update):
                def change(*args, **kwargs):
                    if update is None:
                        self.dvr.fail_path = GUIDE[1]
                    else:
                        self.dvr.airing.update(update)
                    return True

                self.dialog.yesno.side_effect = change
                previous = self.dvr.calls.count(GUIDE)
                self.run_command()
                self.assertEqual(self.dvr.calls.count(GUIDE) - previous, 2)
                self.assertEqual(self.dvr.writes, [])
                self.journal.save.assert_not_called()
                self.dvr.fail_path = None
                self.dvr.airing.clear()
                self.dvr.airing.update(original)

    def test_changed_source_lineup_and_identity_after_yes(self):
        lineup = self.dvr.channels[0]
        guide_channel = self.dvr.guide[0]['Channel']
        cases = ((lineup, {'station_id': 'new-station'}), (lineup, {'source_name': 'New lineup'}),
                 (lineup, {'source_id': 'new-source'}), (lineup, {'number': '8'}), (lineup, {'hidden': True}),
                 (guide_channel, {'Station': 'new-guide-station'}), (None, None))
        for row, update in cases:
            with self.subTest(update=update):
                original = dict(row) if row is not None else None

                def change(*args, **kwargs):
                    if row is None:
                        self.dvr.version = '2026.10.24.0621'  # also admitted by the floor
                    else:
                        row.update(update)
                    return True

                self.dialog.yesno.side_effect = change
                self.run_command()
                self.assertEqual(self.dvr.writes, [])
                self.journal.save.assert_not_called()
                if row is not None:
                    row.clear()
                    row.update(original)
                self.dvr.version = self.config.expected_version

    def test_screen_lineup_mismatch_and_hidden_same_number_deny_before_yes(self):
        self.dvr.channels[0]['name'] = 'Unreviewed station name'
        self.run_command()
        self.scope.assert_not_called()
        self.dialog.yesno.assert_not_called()
        self.dvr.channels[0]['name'] = 'Fixture station'
        self.dvr.channels.append(dict(self.dvr.channels[0], source_id='other', hidden=True))
        self.run_command()
        self.dialog.yesno.assert_not_called()
        self.assertEqual(self.dvr.writes, [])

    def test_legacy_command_dispatch_has_same_guard(self):
        self.ordinary_airing()
        self.w._chrome.guide_region = 'grid'
        self.assertEqual(command_label(self.w, 'recording.schedule'), 'schedule_short')
        self.assertNotIn('recording.schedule', GUIDE_CONTEXT + GUIDE_MORE)

        def move(*args, **kwargs):
            self.dvr.airing['Title'] = 'Replaced feature'
            return True

        self.dialog.yesno.side_effect = move
        self.run_command('recording.schedule')
        self.assertEqual(self.dvr.calls.count(GUIDE), 2)
        self.assertEqual(self.dvr.writes, [])
        self.journal.save.assert_not_called()
        self.dvr.airing['Title'] = self.event.title
        self.dialog.yesno.side_effect = None
        self.dialog.select.return_value = -1  # Dismiss the legacy success menu.
        self.run_command('recording.schedule')
        self.assertEqual(self.dvr.writes, [POST])

    def test_stationless_series_cannot_seed_pass_or_record_even_if_fresh_guide_qualifies(self):
        self.enabled.add(PASS_CREATE)
        self.dvr.airing['SeriesID'] = 'SH-fixture'
        lookup = GuideChannelLookup.from_channels(self.w.repository.channels, self.config.namespace)
        start = self.event.start
        arguments = self.dvr.channels, self.dvr.guide, self.config.namespace
        self.assertEqual(selected_series(*arguments, self.event), 'SH-fixture')
        selected_plan(*arguments, self.event, self.now, strict_source=True)
        job = Job('instance', self.event.title, start, self.event.end, (self.event.channel,), (self.event.id,))
        self.jobs = replace(self.jobs, items=(job,), state=DataState.READY)
        for omitted in (False, True):
            with self.subTest(omitted=omitted):
                fresh = self.dvr.guide[0]
                fields = dict(fresh['Channel'], Station='')
                if omitted:
                    del fields['Station']
                raw = [dict(fresh, Channel=fields)]
                self.selected, = lookup.display_window(raw, start).items
                self.assertFalse(self.selected.action_qualified)
                self.assertEqual(self.selected.facts.kind, 'series')
                self.assertIsNone(command_label(self.w, 'guide.record'))
                self.assertIsNone(command_label(self.w, 'guide.pass_check'))
                self.assertIsNone(command_label(self.w, 'recording.schedule'))
                self.assertIsNone(self.ui.preview._selection())
                self.assertFalse(self.ui.pane_action(self.selected).enabled)
                self.assertFalse(execute_command(self.w, self.modal.gui, 'guide.record'))
                self.assertFalse(execute_command(self.w, self.modal.gui, 'recording.schedule'))
                self.ui.request_pane()
                self.ui.request(schedule=True)
                for payload, event in ((raw, self.event), (self.dvr.guide, self.selected)):
                    with self.assertRaises(PreviewError):
                        selected_series(self.dvr.channels, payload, self.config.namespace, event)
                    with self.assertRaises(RecordingError):
                        selected_plan(self.dvr.channels, payload, self.config.namespace, event, self.now)
                self.assertTrue(self.worker.submit('prepare', event=self.selected))
                self.settle()
                self.assertEqual(self.worker.poll().error, 'invalid_airing')
        self.assertEqual(self.dvr.calls, [])
        self.journal.save.assert_not_called()
        self.dialog.yesno.assert_not_called()

    def test_failed_confirmation_token_cannot_be_reused(self):
        def run(operation, **kwargs):
            self.assertTrue(self.worker.submit(operation, **kwargs))
            self.settle()
            return self.worker.poll()

        prepared = run('prepare', event=self.event)
        self.assertEqual(prepared.state, 'prepared')
        self.assertEqual(run('schedule', event=replace(self.event), token=prepared.token,
                             confirmed=True).error, 'confirmation_required')
        self.assertEqual(run('schedule', event=self.event, token=prepared.token,
                             confirmed=True).error, 'confirmation_required')
        self.assertEqual(self.dvr.writes, [])

    def test_failed_post_is_attempted_once_and_never_replayed(self):
        self.dvr.fail_path = POST[1]
        self.run_command()
        self.assertEqual(self.dvr.writes, [POST])
        self.dvr.fail_path = None
        self.run_command()
        self.assertEqual(self.dvr.writes, [POST])

    def test_build_change_during_job_baseline_denies_dispatch(self):
        def before_request(method, path):
            if (method, path) == ('GET', '/api/v1/jobs'):
                self.dvr.version = '2026.10.24.0621'

        def confirm(*args, **kwargs):
            self.dvr.before_request = before_request
            return True

        self.dialog.yesno.side_effect = confirm
        self.run_command()
        self.assertIn(('GET', '/api/v1/jobs'), self.dvr.calls)
        self.assertEqual(self.dvr.writes, [])

    def test_unknown_profile_store_is_untouched(self):
        with TemporaryDirectory() as profile:
            root = Path(profile)
            database = root / DB_NAME
            original = b'unknown fixture storage format'
            database.write_bytes(original)
            self.worker._profile = profile
            self.worker._journal_factory = PrivateJournal
            self.run_command()
            self.dialog.yesno.assert_not_called()
            self.assertEqual(self.dvr.calls, [])
            self.assertEqual(list(root.iterdir()), [database])
            self.assertEqual(database.read_bytes(), original)

    def test_cancel_revalidates_replaced_active_and_rule_owned_job_after_yes(self):
        self.run_command()
        saved = self.dvr.rows['fixture-owned']
        for scenario in ('replacement', 'active', 'rule'):
            with self.subTest(scenario=scenario):
                self.dvr.rows = {'fixture-owned': dict(saved)}
                self.publish_jobs()

                def change(*args, **kwargs):
                    self.assertEqual(kwargs['defaultbutton'], 10)
                    if scenario == 'replacement':
                        self.dvr.rows = {'foreign': dict(saved, ID='foreign')}
                    elif scenario == 'active':
                        self.dvr.rows['fixture-owned']['Recording'] = True
                    else:
                        self.dvr.rows['fixture-owned']['RuleID'] = 'fixture-rule'
                    return True

                self.dialog.yesno.reset_mock()
                self.dialog.yesno.side_effect = change
                self.run_command()
                self.dialog.yesno.assert_called_once()
                self.assertEqual(self.dvr.writes, [POST])
                # Restore the fixture's original row and re-publish current ownership.
                self.dvr.rows = {'fixture-owned': dict(saved)}
                self.assertTrue(self.worker.submit('status', event=self.event))
                self.settle()
                self.ui._owned_result = self.worker.poll()
                self.assertTrue(self.ui._owned_result.can_cancel)
