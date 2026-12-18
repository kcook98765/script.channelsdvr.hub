"""Run Guide commands through the Matrix modal and real transports on inert fixtures."""
from dataclasses import replace
from email.message import Message
from io import BytesIO
import json
from time import monotonic, sleep, time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from channels_dvr.dvr_write_controls import (
    GUIDE_RECORD_CANCEL, GUIDE_RECORD_CREATE, MANUAL_RECORD_CREATE, RECORD_CANCEL, RECORD_CREATE,
    WRITE_KEYS, gui_policy,
)
from channels_dvr.guide import GuideController
from channels_dvr.live_session import DevelopmentRepository
from channels_dvr.metadata_http import ChannelsMetadataClient
from channels_dvr.metadata_models import guide_window, public_channels, scheduled_jobs
from channels_dvr.normalization import DataState
from channels_dvr.recording_http import ChannelsRecordingClient
from channels_dvr.recording_worker import RecordingWorker
from channels_dvr.session import Presentation
from channels_dvr.ui_navigation import command_label, execute_command
from channels_dvr.ui_text import FALLBACK
import test_kodi_compat


class FixtureDVR:
    def __init__(self, now):
        self.version = '2026.08.07.0346'
        self.channels = [dict(id='station-a', source_id='fixture-source', number='7', name='Fixture station',
                              source_name='Fixture source')]
        self.airing = dict(ProgramID='EP-fixture', Title='Fixture episode', Time=now + 3600,
                           Duration=1800, Channels=['7'], Categories=['Series'])
        self.guide = [dict(Channel=dict(ChannelID='station-a', DeviceID='fixture-source', Station='fixture'),
                           Airings=[self.airing])]
        self.rows = {}
        self.calls = []
        self.fail_path = None
        self.before_request = lambda method, path: None

    def public_jobs(self):
        return [dict(id=key, start_time=row['Time'], end_time=row['Time'] + row['Duration'],
                     item=dict(program_id=row['Airing']['ProgramID'], title=row['Name']))
                for key, row in self.rows.items()]

    def open(self, request, *, timeout):
        parts = urlsplit(request.full_url)
        assert parts.netloc == 'fixture.invalid'
        method, path = request.get_method(), parts.path
        self.calls.append((method, path))
        self.before_request(method, path)
        if path == self.fail_path:
            raise OSError('fixture read unavailable')
        if method == 'POST' and path == '/dvr/jobs/new':
            value = json.loads(request.data)
            value['ID'] = 'fixture-owned'
            self.rows[value['ID']] = value
        elif method == 'DELETE' and path == '/dvr/jobs/fixture-owned':
            self.rows.pop('fixture-owned')
            value = None
        elif method == 'GET':
            value = {'/status': lambda: {'version': self.version}, '/api/v1/channels': lambda: self.channels,
                     '/devices/ANY/guide': lambda: self.guide, '/api/v1/jobs': self.public_jobs,
                     '/dvr/jobs': lambda: list(self.rows.values()),
                     '/dvr/jobs/fixture-owned': lambda: self.rows['fixture-owned']}[path]()
        else:
            raise AssertionError((method, path))
        response = BytesIO(json.dumps(value).encode())
        response.status = 200
        response.headers = Message()
        response.headers['Content-Type'] = 'application/json'
        return response

    @property
    def writes(self):
        return [call for call in self.calls if call[0] != 'GET']


class GuideRecordingFixture(unittest.TestCase):
    matrix = True

    def setUp(self):
        self.modal = test_kodi_compat.MatrixConfirmationTests()
        self.modal.setUp()
        self.w = w = self.modal.owner
        if not self.matrix:
            w._matrix_confirmation = False
            self.modal.gui.DLG_YESNO_NO_BTN = 10
        self.now = int(time())
        self.dvr = FixtureDVR(self.now)
        self.config = SimpleNamespace(namespace='fixture', origin='http://fixture.invalid',
                                      expected_version=self.dvr.version)
        channels = public_channels(self.dvr.channels, self.config.namespace).items
        self.event, = guide_window(self.dvr.guide, channels, self.config.namespace, self.now + 3600).items
        self.selected = self.event
        self.publish_jobs()
        w.view, w.strings = 'Guide', FALLBACK
        w.t = lambda key, **kwargs: FALLBACK[key].format(**kwargs)
        w._closed, w.transient_demo_mode, w._development_blocked = False, False, None
        w._saved_config = lambda: self.config
        w._development_config = self.config
        w._live_session = SimpleNamespace(jobs=lambda: self.jobs, loading=False, _generation=1)
        self.enabled = {RECORD_CREATE, RECORD_CANCEL, 'development_metadata_enabled'}
        w.get_setting = lambda key: key in self.enabled
        w._dvr_write_policy = gui_policy(self.modal.gui, matrix_timer=True)
        w.dvr_write_allowed = self.allowed
        w._route = SimpleNamespace(parent=None)
        w._guide_runtime = SimpleNamespace(_mode=None, revision=1)
        w._playback_ui = SimpleNamespace(cancel=lambda: None)
        w.demo_allowed = lambda: False
        w._owns_input = w._owns_playback_foreground
        w.utc_now = lambda: self.now
        w._current_data = lambda: self.jobs
        w.selected_indexed_event = lambda: self.selected
        w.repository = DevelopmentRepository(self.now, (self.now, self.now + 7200))
        w.repository.events, w.repository.channels = (self.event,), channels
        w.guide = GuideController(w.repository)
        w._chrome = SimpleNamespace(layout=object(), selection=object(), guide_region='pane',
                                    selection_current=lambda anchor: anchor is w._chrome.selection,
                                    focus=lambda: None, restore=lambda _: None)
        w.render = Mock()
        sdk = patch.dict('sys.modules', {'xbmcgui': self.modal.gui, 'xbmcvfs': SimpleNamespace(),
                                         'channels_dvr.matrix_confirmation_ui': self.modal.adapter})
        sdk.start()
        self.addCleanup(sdk.stop)
        from channels_dvr import recording_ui
        gui = patch.object(recording_ui, 'xbmcgui', self.modal.gui)
        gui.start()
        self.addCleanup(gui.stop)
        self.ui = w._recording_ui = recording_ui.RecordingUI(w)
        self.journal = Mock(load=Mock(return_value=None))
        self.worker = self.ui.worker = RecordingWorker(
            self.config, '/unused-fixture', clock=w.utc_now, journal_factory=lambda _: self.journal,
            write_allowed=w._dvr_write_policy.allows,
            metadata_factory=lambda cfg: self.client(ChannelsMetadataClient, cfg),
            recording_factory=lambda cfg: self.client(ChannelsRecordingClient, cfg))
        self.addCleanup(self.close_worker)
        self.allowed(GUIDE_RECORD_CREATE)

    def client(self, cls, cfg):
        return cls(cfg.origin, namespace=cfg.namespace, expected_version=cfg.expected_version, opener=self.dvr)

    def close_worker(self):
        self.ui.close()
        if self.worker._thread is not None:
            self.worker._thread.join(timeout=2)
            self.assertFalse(self.worker._thread.is_alive())

    def allowed(self, key):
        self.w._dvr_write_policy.refresh(self.w.get_setting, self.w._matrix_confirmation)
        return self.w._dvr_write_policy.allows(key)

    def publish_jobs(self):
        jobs = scheduled_jobs(self.dvr.public_jobs(), self.config.namespace).items
        self.jobs = Presentation(jobs, DataState.READY if jobs else DataState.EMPTY, False, False,
                                 self.now, 0, '', '', True)

    def settle(self):
        deadline = monotonic() + 2
        while self.worker._busy and monotonic() < deadline:
            sleep(0.001)
        self.assertFalse(self.worker._busy)


class MatrixGuideRecordingTests(GuideRecordingFixture):
    def run_pane(self, scenario):
        self.modal.now += 1
        self.modal.on_modal.side_effect = scenario
        execute_command(self.w, self.modal.gui, 'guide.record')
        self.settle()
        self.ui.poll()
        self.settle()
        self.ui.poll()
        self.modal.native.yesno.assert_not_called()

    def yes(self, dialog):
        self.modal.arm(dialog)
        self.modal.select(dialog)

    def test_episode_create_and_exact_guide_cancel_read_back_with_other_routes_denied(self):
        self.assertEqual(self.event.facts.kind, 'series')
        self.assertTrue(self.allowed(MANUAL_RECORD_CREATE))
        self.assertTrue(self.allowed(GUIDE_RECORD_CANCEL))
        self.assertFalse(any(self.allowed(key) for key in WRITE_KEYS))
        self.assertIsNone(command_label(self.w, 'recording.schedule'))
        self.assertEqual(command_label(self.w, 'guide.record'), 'guide_record')
        self.run_pane(self.yes)
        self.assertEqual(self.dvr.writes, [('POST', '/dvr/jobs/new')])
        self.assertEqual(self.dvr.rows['fixture-owned']['Airing'], self.dvr.airing)
        self.assertEqual(self.ui._owned_result.owned_job_id, 'fixture-owned')
        self.assertEqual(self.ui._owned_result.state, 'owned')
        self.assertIn('Fixture source', self.modal.dialog._labels[1])
        self.modal.native.select.assert_not_called()
        self.publish_jobs()
        self.enabled.remove(RECORD_CANCEL)
        self.assertIsNone(command_label(self.w, 'guide.record'))
        self.assertTrue(self.allowed(GUIDE_RECORD_CREATE))
        self.enabled.add(RECORD_CANCEL)
        self.w.view = 'DVR'
        self.w._dvr = SimpleNamespace(child=False, passes=False)
        self.w._dvr_selected = 'fixture-owned'
        self.assertIsNone(command_label(self.w, 'dvr.cancel_recording'))
        self.ui.request_scheduled_cancel()
        self.assertFalse(self.worker._busy)
        self.w.view = 'Guide'
        self.assertEqual(command_label(self.w, 'guide.record'), 'guide_cancel_rec')
        self.run_pane(self.yes)
        self.assertEqual(self.dvr.writes, [('POST', '/dvr/jobs/new'), ('DELETE', '/dvr/jobs/fixture-owned')])
        post_delete = self.dvr.calls[self.dvr.calls.index(self.dvr.writes[-1]) + 1:]
        self.assertEqual(post_delete, [('GET', '/dvr/jobs'), ('GET', '/api/v1/jobs')])
        self.assertEqual(self.dvr.rows, {})
        self.modal.native.ok.assert_called_with(FALLBACK['recording'], FALLBACK['cancelled_saved'])

    def test_default_no_back_and_repeated_parent_input_deny(self):
        def repeated(dialog):
            self.modal.arm(dialog)
            self.w._dispatcher.note_raw_activation()
            self.modal.select(dialog)

        def repeated_right(dialog):
            self.modal.arm(dialog)
            self.modal.action(dialog, self.modal.adapter.RIGHT)
            self.modal.select(dialog)

        for scenario in (self.modal.select, lambda d: self.modal.action(d, self.modal.gui.ACTION_NAV_BACK),
                         repeated, repeated_right):
            with self.subTest(scenario=scenario):
                self.run_pane(scenario)
                self.assertEqual(self.dvr.writes, [])
        self.run_pane(self.yes)
        self.assertEqual(self.dvr.writes, [('POST', '/dvr/jobs/new')])

    def test_changed_selection_anchor_and_setting_deny(self):
        def wrong_target(dialog):
            self.selected = replace(self.event, title='Different target')
            self.yes(dialog)

        self.run_pane(wrong_target)
        self.selected = self.event

        def changed_source(dialog):
            repository = SimpleNamespace(
                events=self.w.repository.events, channels=self.w.repository.channels)
            self.w.repository = self.w.guide.repository = repository
            self.yes(dialog)

        self.run_pane(changed_source)

        def revoke(dialog):
            self.enabled.remove(RECORD_CREATE)
            self.assertFalse(self.allowed(GUIDE_RECORD_CREATE))
            self.enabled.add(RECORD_CREATE)
            self.yes(dialog)

        self.run_pane(revoke)
        self.assertEqual(self.dvr.writes, [])

    def test_missing_scheduler_provider_and_same_number_source_deny_before_review(self):
        for path in ('/dvr/jobs', '/devices/ANY/guide'):
            self.dvr.fail_path = path
            self.run_pane(self.yes)
        self.dvr.fail_path = None
        self.dvr.channels.append(dict(self.dvr.channels[0], source_id='alternate', hidden=True))
        self.run_pane(self.yes)
        self.modal.on_modal.assert_not_called()
        self.assertEqual(self.dvr.writes, [])

    def test_changed_provider_build_and_raw_plan_deny_commit(self):
        def identity(dialog):
            self.dvr.version = '2026.10.24.0621'
            self.yes(dialog)

        self.run_pane(identity)
        self.dvr.version = self.config.expected_version

        def raw_plan(dialog):
            self.dvr.airing['OpaqueSelector'] = 'unchanged normalized event, changed write payload'
            self.yes(dialog)

        self.run_pane(raw_plan)
        self.assertEqual(self.dvr.writes, [])

    def test_revoked_input_after_commit_read_prevents_post(self):
        def after_review(dialog):
            def during_commit(method, path):
                if (method, path) == ('GET', '/api/v1/jobs'):
                    self.w._dispatcher.note_raw_activation()
            self.dvr.before_request = during_commit
            self.yes(dialog)

        self.run_pane(after_review)
        self.assertEqual(self.dvr.writes, [])

    def test_foreign_ineligible_and_replaced_job_never_delete(self):
        self.run_pane(self.yes)
        owned = self.dvr.rows['fixture-owned']
        current = lambda: True
        self.assertTrue(self.worker.submit('status', event=self.event, job_id='fixture-owned', guide_current=current))
        self.settle()
        status = self.worker.poll()
        self.assertTrue(status.can_cancel)
        self.assertTrue(self.worker.submit('cancel', event=self.event, job_id='foreign', token=status.token,
                                           confirmed=True, guide_current=current))
        self.settle()
        self.assertEqual(self.worker.poll().error, 'confirmation_required')
        self.dvr.rows = {'foreign': dict(owned, ID='foreign')}
        self.publish_jobs()
        self.assertIsNone(command_label(self.w, 'guide.record'))
        self.run_pane(self.yes)
        self.dvr.rows = {'fixture-owned': owned}
        self.publish_jobs()
        self.run_pane(self.modal.select)

        def becomes_active(dialog):
            owned['Recording'] = True
            self.yes(dialog)

        self.run_pane(becomes_active)
        self.assertEqual(self.dvr.writes, [('POST', '/dvr/jobs/new')])
        self.assertIn('fixture-owned', self.dvr.rows)

    def test_worker_refuses_unscoped_or_unfresh_writes_and_wrong_target(self):
        current = lambda: True
        self.assertFalse(self.worker.submit('prepare', event=self.event, guide_current=lambda: False))
        self.assertTrue(self.worker.submit('prepare', event=self.event, guide_current=current))
        self.settle()
        prepared = self.worker.poll()
        self.assertEqual(prepared.state, 'prepared')
        self.assertTrue(self.worker.submit('schedule', event=replace(self.event), token=prepared.token,
                                           confirmed=True, guide_current=current))
        self.settle()
        self.assertEqual(self.worker.poll().error, 'confirmation_required')
        self.assertTrue(self.worker.submit('schedule', event=self.event, token=prepared.token,
                                           confirmed=True, guide_current=current))
        self.settle()
        self.assertEqual(self.worker.poll().error, 'confirmation_required')
        self.assertFalse(self.worker.submit('cancel', token=prepared.token, confirmed=True))
        self.assertFalse(self.worker.submit('schedule', token=prepared.token, confirmed=True))
        self.assertFalse(self.worker.submit('prepare', event=self.event))
        self.assertEqual(self.dvr.writes, [])
