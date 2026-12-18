import json
import runpy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from channels_dvr import recording_files, recordings_setup
from channels_dvr.ui_text import FALLBACK


ENTRY = Path(__file__).resolve().parents[1] / 'script.channelsdvr.hub' / 'default.py'


class RecordingsSetupTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'mounted recordings'
        (self.root / 'TV').mkdir(parents=True)
        self.settings = {'recordings_root': '', 'recording_playback_method': 'streaming'}
        self.addon = Mock()
        self.addon.getLocalizedString.return_value = ''
        self.addon.getSettingString.side_effect = self.settings.__getitem__
        self.addon.setSettingString.side_effect = self.set_setting
        self.dialog = Mock()
        self.dialog.select.return_value = 0
        self.dialog.browseSingle.return_value = str(self.root) + '/'
        self.rpc = Mock(side_effect=AssertionError('Unexpected RPC'))
        self.cancelled = Event()
        self.settings_open = Mock(return_value=True)

    def set_setting(self, key, value):
        self.settings[key] = value
        return True

    def pick(self):
        recordings_setup.pick_recordings_root(self.addon, self.dialog, self.rpc, self.cancelled.is_set,
                                              self.settings_open)

    def assert_notice(self, key):
        self.dialog.ok.assert_called_once_with(FALLBACK['recordings_setup'], FALLBACK[key])

    def assert_source_request(self):
        self.rpc.assert_called_once()
        self.assertEqual(json.loads(self.rpc.call_args.args[0]), {
            'jsonrpc': '2.0', 'id': 1, 'method': 'Files.GetSources', 'params': {'media': 'video'},
        })

    def source_reply(self, *items):
        self.rpc.side_effect = None
        self.rpc.return_value = json.dumps({'result': {'sources': items}})

    def test_settings_action_entry_browses_local_directory_without_launching_hub(self):
        host = SimpleNamespace(Monitor=lambda: SimpleNamespace(abortRequested=self.cancelled.is_set),
                               executeJSONRPC=self.rpc, getCondVisibility=self.settings_open)
        self.addon.getAddonInfo.return_value = str(ENTRY.parent)
        modules = {'xbmc': host, 'xbmcgui': SimpleNamespace(Dialog=lambda: self.dialog),
                   'xbmcaddon': SimpleNamespace(Addon=lambda addon_id: self.addon), 'channels_dvr.kodi_ui': None}
        with patch.dict(sys.modules, modules), patch.object(sys, 'argv', [str(ENTRY), 'setup-recordings']), \
                patch.object(sys, 'path', sys.path.copy()):
            runpy.run_path(str(ENTRY), run_name='__main__')
        self.dialog.browseSingle.assert_called_once_with(0, FALLBACK['recordings_setup'], 'local', '', False, False, '')
        self.addon.setSettingString.assert_called_once_with('recordings_root', str(self.root))
        self.assertEqual(self.settings['recording_playback_method'], 'streaming')
        self.settings_open.assert_called_with('Window.IsActive(addonsettings)')
        self.assert_notice('recordings_setup_ready')
        self.rpc.assert_not_called()

    def test_picker_updates_legacy_root_without_adding_a_playback_method(self):
        self.settings = {'recordings_root': '/mnt/legacy-share/'}
        self.addon.getSettingString.side_effect = self.settings.__getitem__
        self.source_reply({'file': str(self.root)})
        self.dialog.select.side_effect = [1, 0]
        self.pick()
        self.assertEqual(self.settings, {'recordings_root': str(self.root)})

    def test_settings_close_during_probe_discards_a_readable_selection(self):
        def close_settings(*args):
            self.settings_open.return_value = False
            return True

        with patch.object(recordings_setup, 'probe_recordings_root', side_effect=close_settings):
            self.pick()
        self.addon.setSettingString.assert_not_called()
        self.dialog.ok.assert_not_called()

    def test_browse_back_restores_settings_and_keeps_legacy_values(self):
        self.settings.update(recordings_root=str(self.root) + '/', recording_playback_method='direct_file')
        self.dialog.browseSingle.side_effect = lambda *args: args[-1]
        self.pick()
        self.assertEqual(self.dialog.browseSingle.call_args.args[-1], str(self.root) + '/')
        self.assertEqual(self.settings, {'recordings_root': str(self.root) + '/',
                                         'recording_playback_method': 'direct_file'})
        self.addon.setSettingString.assert_not_called()
        self.dialog.ok.assert_not_called()
        self.rpc.assert_not_called()

    def test_stale_default_is_not_sent_to_browser_and_cancel_keeps_it(self):
        old = str(self.root / 'unmounted')
        self.settings['recordings_root'] = old
        self.dialog.browseSingle.return_value = ''
        self.pick()
        self.assertEqual(self.dialog.browseSingle.call_args.args[-1], '')
        self.assertEqual(self.settings['recordings_root'], old)
        self.addon.setSettingString.assert_not_called()
        self.dialog.ok.assert_not_called()

    def test_invalid_manual_default_and_browse_return_never_reach_probe_or_dialog_copy(self):
        secret = 'smb://example-user:example-password@invalid.test/recordings/'
        self.settings['recordings_root'] = secret
        self.dialog.browseSingle.return_value = secret
        with patch.object(recordings_setup, 'probe_recordings_root') as probe:
            self.pick()
        probe.assert_not_called()
        self.assertEqual(self.dialog.browseSingle.call_args.args[-1], '')
        self.assertNotIn(secret, repr(self.dialog.mock_calls))
        self.addon.setSettingString.assert_not_called()
        self.assert_notice('recordings_setup_bad_path')

    def test_videos_sources_filters_urls_and_arbitrary_labels_and_preserves_method(self):
        old = self.root / 'TV'
        self.settings.update(recordings_root=str(old) + '/', recording_playback_method='direct_file')
        self.source_reply(
            {'file': 'smb://example-user:example-password@invalid.test/recordings'},
            {'file': 'nfs://invalid.test/export'}, {'file': 'special://profile/recordings'},
            {'file': 'file:///mnt/recordings'}, {'file': 'multipath://%2fmnt%2fA/%2fmnt%2fB/'},
            {'file': 'C:/recordings'}, {'file': r'\\invalid.test\recordings'}, {'file': '//host/recordings'},
            {'file': '/mnt/a/../b'}, {'file': '/mnt/%2e%2e'}, {'file': '/'}, {'file': []}, None,
            {'file': str(old) + '/'}, {'file': str(old)},
            {'file': str(self.root) + '/', 'label': 'nfs://example-label-secret@invalid.test/'},
        )
        self.dialog.select.side_effect = [1, 1]
        self.pick()
        self.assert_source_request()
        self.dialog.select.assert_called_with(FALLBACK['recordings_setup_sources'],
                                              [str(old), str(self.root)], preselect=0)
        self.addon.setSettingString.assert_called_once_with('recordings_root', str(self.root))
        self.assertEqual(self.settings['recording_playback_method'], 'direct_file')
        self.assert_notice('recordings_setup_ready')
        self.dialog.browseSingle.assert_not_called()

    def test_no_supported_sources_has_help_and_does_not_touch_mounts_or_settings(self):
        self.source_reply({'file': 'nfs://invalid.test/export'})
        self.dialog.select.return_value = 1
        with patch.object(recordings_setup, 'probe_recordings_root') as probe:
            self.pick()
        probe.assert_not_called()
        self.assert_source_request()
        self.assert_notice('recordings_setup_no_sources')
        self.dialog.select.assert_called_once()
        self.addon.setSettingString.assert_not_called()

    def test_stale_video_source_is_not_saved(self):
        self.source_reply({'file': str(self.root / 'missing')})
        self.dialog.select.side_effect = [1, 0]
        self.pick()
        self.assert_source_request()
        self.assert_notice('recordings_setup_unreadable')
        self.addon.setSettingString.assert_not_called()

    def test_inaccessible_selected_folder_returns_help(self):
        with patch.object(recording_files.os, 'scandir', side_effect=PermissionError):
            self.pick()
        self.assert_notice('recordings_setup_unreadable')
        self.addon.setSettingString.assert_not_called()

    def test_unsupported_device_and_back_before_selection_do_not_set_or_query(self):
        with patch.object(recordings_setup.os, 'name', 'nt'):
            self.pick()
        self.assert_notice('recordings_setup_bad_path')
        self.dialog.select.assert_not_called()
        self.dialog.reset_mock()
        self.dialog.select.return_value = -1
        self.pick()
        self.rpc.assert_not_called()
        self.dialog.browseSingle.assert_not_called()
        self.dialog.ok.assert_not_called()
        self.addon.getSettingString.assert_not_called()
        self.addon.setSettingString.assert_not_called()

    def test_back_from_source_list_does_not_probe_or_set(self):
        self.source_reply({'file': str(self.root)})
        self.dialog.select.side_effect = [1, -1]
        with patch.object(recordings_setup, 'probe_recordings_root') as probe:
            self.pick()
        probe.assert_not_called()
        self.assert_source_request()
        self.addon.setSettingString.assert_not_called()
        self.dialog.ok.assert_not_called()

    def test_rpc_error_and_settings_write_failure_are_sanitized(self):
        self.dialog.select.return_value = 1
        self.rpc.side_effect = None
        self.rpc.return_value = json.dumps({'error': {'message': 'smb://test:secret@invalid.test/recordings'}})
        self.pick()
        self.assert_notice('recordings_setup_error')
        self.addon.setSettingString.assert_not_called()
        self.dialog.reset_mock()
        self.dialog.select.return_value = 0
        self.addon.setSettingString.side_effect = None
        self.addon.setSettingString.return_value = False
        self.pick()
        self.assert_notice('recordings_setup_error')
        self.assertEqual(self.settings['recordings_root'], '')

    def test_stalled_probe_times_out_and_cannot_save_late(self):
        entered, release = Event(), Event()

        def blocked(*args):
            entered.set()
            release.wait(2)
            return True

        with patch.object(recording_files, '_readable_directory', side_effect=blocked), \
                patch.object(recording_files, '_PROBE_SECONDS', .1):
            try:
                self.pick()
                self.assertTrue(entered.is_set())
                self.assert_notice('recordings_setup_unreadable')
            finally:
                release.set()
                self.assertTrue(recording_files._PROBE_SLOT.acquire(timeout=2))
                recording_files._PROBE_SLOT.release()
        self.addon.setSettingString.assert_not_called()
