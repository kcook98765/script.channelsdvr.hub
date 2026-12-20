"""Omega playback adapter under inert SDK doubles; no Kodi or stream I/O."""
from dataclasses import replace
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from channels_dvr.models import ChannelKey
from channels_dvr.playback_descriptors import LibraryRecording, PlaybackDescriptor, PlaybackSelection
from channels_dvr.playback_ui import PlaybackUI
from channels_dvr.ui_dispatch import UiDispatcher
from channels_dvr.ui_text import FALLBACK


ADAPTER = (Path(__file__).resolve().parents[1]
           / 'script.channelsdvr.hub/resources/lib/channels_dvr/playback_native.py')
LOCATOR = 'https://recording.invalid/Clip%20One?opaque=fixture'
RECORDING = PlaybackSelection('recording', LibraryRecording('fixture', 'dvr', 'file'), 1, 'Private title')


class PlaybackAdapterTests(unittest.TestCase):
    def setUp(self):
        self.item = Mock()
        self.list_item = Mock(return_value=self.item)
        self.play = Mock()
        self.observers = []
        fixture = self

        class Player:
            def __init__(self):
                self.play = fixture.play
                self.isPlaying = Mock(return_value=True)
                self.isPlayingVideo = Mock(return_value=True)
                self.isPlayingAudio = Mock(return_value=False)
                self.isExternalPlayer = Mock(return_value=False)
                self.getPlayingFile = Mock(return_value=LOCATOR)
                fixture.observers.append(self)

        spec = spec_from_file_location('channels_dvr._fake_playback_adapter', ADAPTER)
        adapter = module_from_spec(spec)
        with patch.dict(sys.modules, {'xbmc': SimpleNamespace(Player=Player),
                                      'xbmcgui': SimpleNamespace(ListItem=self.list_item)}):
            spec.loader.exec_module(adapter)
        self.Reading = adapter.RecordingReadback
        self.owner = Mock()
        self.native = adapter.NativePlayer(self.owner)
        self.descriptor = PlaybackDescriptor(RECORDING, LOCATOR, 'video/mp2t', 'fixture-attempt', 0.0,
                                             art=(('thumb', 'fixture-art'),))

    def start(self):
        self.assertTrue(self.native.handoff(self.descriptor, admit=lambda: True))
        return self.observers[-1]

    def test_fullscreen_requested_once_only_after_final_admission(self):
        def admit():
            self.play.assert_not_called()
            self.item.setPath.assert_called_with(LOCATOR)
            self.item.setContentLookup.assert_called_with(False)
            self.item.setProperty.assert_any_call('StartOffset', '0')
            self.item.setArt.assert_called_with({'thumb': 'fixture-art'})
            self.assertEqual(len(self.observers), 1)
            return True

        self.assertTrue(self.native.handoff(self.descriptor, admit=admit))
        self.assertFalse(self.native.handoff(self.descriptor, admit=admit))
        self.play.assert_called_once_with(LOCATOR, self.item, windowed=False)

    def test_resume_offset_must_match_an_explicit_recording_request(self):
        self.assertFalse(self.native.handoff(replace(self.descriptor, start_offset=16)))
        request = replace(RECORDING, resume=True)
        self.assertFalse(self.native.handoff(replace(self.descriptor, selection=request)))
        self.play.assert_not_called()
        self.assertTrue(self.native.handoff(replace(self.descriptor, selection=request, start_offset=16)))
        self.item.setProperty.assert_any_call('StartOffset', '16')

    def test_direct_file_uses_same_single_native_send_and_resume_offset(self):
        path = '/mnt/fixture-recordings/TV/Clip One.mpg'
        descriptor = replace(self.descriptor, selection=replace(RECORDING, resume=True),
                             url=path, mime='video/mpeg', transport='native_file', start_offset=16)
        self.play.side_effect = RuntimeError('unknown outcome')
        self.assertIsNone(self.native.handoff(descriptor, windowed=True))
        self.assertFalse(self.native.handoff(descriptor))
        self.play.assert_called_once_with(path, self.item, windowed=True)
        self.item.setPath.assert_called_once_with(path)
        self.item.setProperty.assert_any_call('StartOffset', '16')

    def test_live_inputstreams_refuse_incompatible_handoffs_before_kodi(self):
        live = PlaybackSelection('live', ChannelKey('fixture', 'source', 'station'), 1, 'Listing',
                                 live_format='hls', live_timeshift=True, live_hls_start_oldest=True)
        hls = replace(self.descriptor, selection=live, resolved_label='Fixture', source_pinned=True,
                      mime='application/vnd.apple.mpegurl')
        standard = replace(hls, selection=replace(live, live_hls_player='standard'))
        ts = replace(hls, selection=replace(live, live_format='ts'))
        for descriptor, kwargs in (
                (hls, {'timeshift': True, 'kodi_major': 21}), (hls, {'timeshift': True}),
                (hls, {}), (hls, {'kodi_major': '21'}),
                (replace(hls, source_pinned=False), {'kodi_major': 21}),
                (replace(hls, mime='video/mp2t'), {'kodi_major': 21}),
                (standard, {'kodi_major': 21}), (standard, {'timeshift': True}),
                (replace(standard, source_pinned=False), {}), (replace(standard, mime='video/mp2t'), {}),
                (replace(hls, selection=replace(live, live_hls_player='ffmpegdirect')), {}),
                (ts, {'timeshift': True}), (ts, {'kodi_major': 21}),
                (self.descriptor, {'timeshift': True}), (self.descriptor, {'kodi_major': 21})):
            with self.subTest(kwargs=kwargs, kind=descriptor.selection.kind, mime=descriptor.mime):
                admit = Mock()
                self.assertFalse(self.native.handoff(descriptor, admit=admit, **kwargs))
                admit.assert_not_called()
        self.list_item.assert_not_called()
        self.play.assert_not_called()

    def test_recording_ignores_hls_start_preference(self):
        selection = replace(RECORDING, live_hls_start_oldest=True)
        descriptor = replace(self.descriptor, selection=selection)
        self.assertTrue(self.native.handoff(descriptor))
        self.assertEqual([call.args for call in self.item.setProperty.call_args_list], [
            ('StartOffset', '0'), ('ChannelsDvrHub.PlaybackAttempt', 'fixture-attempt')])
        self.play.assert_called_once_with(LOCATOR, self.item, windowed=False)

    def test_recordings_root_is_used_only_for_explicit_direct_file_preference(self):
        root = '/mnt/fixture-recordings'
        for method, value, expected in (('', root, ''), ('streaming', root, ''),
                                        (None, root, ''), ('direct_file', '', ''),
                                        ('direct_file', root, root)):
            with self.subTest(method=method, value=value):
                settings = Mock(side_effect={'recording_playback_method': method,
                                             'recordings_root': value}.__getitem__)
                ui = PlaybackUI(SimpleNamespace(get_setting=settings))
                self.assertEqual(ui._recordings_root(), expected)
                self.assertEqual(any(call.args == ('recordings_root',) for call in settings.call_args_list),
                                 method == 'direct_file')

    def test_native_windowed_requires_literal_true(self):
        for flag in (True, False, 'true', 1):
            with self.subTest(flag=flag):
                native = type(self.native)(self.owner)
                self.play.reset_mock()
                self.assertTrue(native.handoff(self.descriptor, windowed=flag))
                self.play.assert_called_once_with(LOCATOR, self.item, windowed=flag is True)
                native.close()

    def test_denied_or_preparation_failure_never_creates_recording_readback(self):
        self.assertIsNone(self.native.recording_readback())
        self.assertFalse(self.native.handoff(self.descriptor, admit=lambda: False))
        self.play.assert_not_called()
        self.assertIsNone(self.native.recording_readback())
        self.item.setPath.side_effect = RuntimeError('item setup failed')
        admit = Mock(return_value=True)
        with self.assertRaises(RuntimeError):
            self.native.handoff(self.descriptor, admit=admit)
        admit.assert_not_called()
        self.play.assert_not_called()
        self.assertIsNone(self.native.recording_readback())
        for observer in self.observers:
            observer.isPlaying.assert_not_called()

    def test_uncertain_sdk_send_retains_only_passive_readback_and_is_not_repeated(self):
        self.play.side_effect = RuntimeError(LOCATOR)
        self.assertIsNone(self.native.handoff(self.descriptor, admit=lambda: True))
        self.assertIs(self.native.recording_readback(), self.Reading.EXACT_VIDEO)
        self.assertFalse(self.native.handoff(self.descriptor, admit=lambda: True))
        self.play.assert_called_once_with(LOCATOR, self.item, windowed=False)
        self.native.close()
        self.assertIsNone(self.native.recording_readback())

    def test_readback_sample_does_not_depend_on_callbacks_or_normalize_aliases(self):
        player = self.start()
        self.assertIs(self.native.recording_readback(), self.Reading.EXACT_VIDEO)
        player.getPlayingFile.assert_called()  # no AV callback was needed
        for different in (LOCATOR.split('?')[0], LOCATOR.replace('%20', ' '),
                          LOCATOR.replace('Clip', 'clip'), 'https://other.invalid/Clip%20One?opaque=fixture'):
            with self.subTest(different=different):
                player.getPlayingFile.return_value = different
                self.assertIs(self.native.recording_readback(), self.Reading.OTHER_ACTIVE)
        player.getPlayingFile.return_value = LOCATOR
        player.isPlayingVideo.return_value = False
        player.isPlayingAudio.return_value = True
        self.assertIs(self.native.recording_readback(), self.Reading.OTHER_ACTIVE)

    def test_positive_idle_requires_consistent_activity_and_does_not_read_locator(self):
        player = self.start()
        player.isPlaying.return_value = player.isPlayingVideo.return_value = False
        self.assertIs(self.native.recording_readback(), self.Reading.IDLE)
        player.getPlayingFile.assert_not_called()
        player.isPlaying.side_effect = [False, True]
        self.assertIs(self.native.recording_readback(), self.Reading.UNKNOWN)
        player.isPlaying.side_effect = None
        player.isPlayingAudio.return_value = True
        self.assertIs(self.native.recording_readback(), self.Reading.UNKNOWN)
        player.getPlayingFile.assert_not_called()

    def test_unavailable_or_changing_readback_reports_unknown(self):
        player = self.start()
        player.isExternalPlayer.return_value = True
        self.assertIs(self.native.recording_readback(), self.Reading.UNKNOWN)
        player.getPlayingFile.assert_not_called()
        player.isExternalPlayer.return_value = False
        player.getPlayingFile.return_value = ''
        self.assertIs(self.native.recording_readback(), self.Reading.UNKNOWN)
        player.getPlayingFile.side_effect = [LOCATOR, LOCATOR + '-changed']
        self.assertIs(self.native.recording_readback(), self.Reading.UNKNOWN)
        player.getPlayingFile.side_effect = [LOCATOR, None]
        self.assertIs(self.native.recording_readback(), self.Reading.UNKNOWN)
        player.getPlayingFile.side_effect = RuntimeError(LOCATOR)
        self.assertIs(self.native.recording_readback(), self.Reading.UNKNOWN)

    def test_recording_callbacks_remain_advisory_and_sdk_reads_are_owner_only(self):
        player = self.start()
        self.owner.side_effect = RuntimeError('not owner')
        player.onAVStarted()
        player.onAVStarted()
        player.onPlayBackStopped()
        with self.assertRaisesRegex(RuntimeError, 'not owner'):
            self.native.recording_readback()
        player.isPlaying.assert_not_called()

        self.owner.side_effect = None
        self.assertEqual(self.native.poll(), ('av_started_observed', 'stopped_observed'))
        self.assertEqual(player.getPlayingFile.call_count, 2)  # one bracketed sample per poll
        self.native.close()
        player.onAVStarted()
        self.assertIsNone(self.native.recording_readback())
        self.assertEqual(self.native.poll(), ())

    def test_unrelated_av_callback_does_not_publish_recording_start(self):
        player = self.start()
        player.getPlayingFile.return_value = LOCATOR + '-other'
        player.onAVStarted()
        self.assertEqual(self.native.poll(), ())
        self.assertIs(self.native.recording_readback(), self.Reading.OTHER_ACTIVE)

    def test_same_locator_replacement_retires_handoff_item(self):
        player = self.start()
        item = Mock()
        player.getPlayingItem = Mock(return_value=item)
        item.getProperty.return_value = self.descriptor.attempt
        player.onAVStarted()
        self.assertEqual(self.native.poll(), ('av_started_observed',))
        property_key, = item.getProperty.call_args.args
        self.item.setProperty.assert_any_call(property_key, self.descriptor.attempt)
        self.assertIs(self.native.recording_readback(), self.Reading.HANDOFF_ITEM)

        item.getProperty.return_value = ''
        player.onAVStarted()
        player.onPlayBackStopped()
        self.assertEqual(self.native.poll(), ('stopped_observed',))
        self.assertIs(self.native.recording_readback(), self.Reading.OTHER_ACTIVE)
        item.getProperty.return_value = self.descriptor.attempt
        player.onAVStarted()
        self.assertEqual(self.native.poll(), ())
        self.assertIs(self.native.recording_readback(), self.Reading.OTHER_ACTIVE)

    def test_changing_token_unavailable_item_and_matrix_have_no_live_attribution(self):
        live = PlaybackSelection('live', ChannelKey('fixture', 'source', 'station'), 1, 'Listing')
        descriptor = replace(self.descriptor, selection=live, resolved_label='Station')
        self.assertTrue(self.native.handoff(descriptor))
        player = self.observers[-1]
        player.onAVStarted()  # Matrix lacks getPlayingItem.
        self.assertEqual(self.native.poll(), ())

        item = Mock()
        player.getPlayingItem = Mock(return_value=item)
        for tokens in ([descriptor.attempt, 'other'], ['other', 'other'], RuntimeError('readback')):
            with self.subTest(tokens=tokens):
                item.getProperty.side_effect = tokens
                player.onAVStarted()
                self.assertEqual(self.native.poll(), ())
        item.getProperty.side_effect = None
        item.getProperty.return_value = descriptor.attempt
        player.onAVStarted()
        self.assertEqual(self.native.poll(), ('av_started',))

    def test_diagnostics_only_emit_closed_observation_not_locator_or_title(self):
        player = self.start()
        ui = PlaybackUI(SimpleNamespace(_dispatcher=UiDispatcher(), strings=FALLBACK))
        ui.state, ui.player = 'handoff', self.native
        diagnostic = ui.diagnostic_text()
        self.assertIn('handoff; recording_exact_video', diagnostic)
        self.assertNotIn(LOCATOR, diagnostic)
        self.assertNotIn(RECORDING.title, diagnostic)
        player.getPlayingFile.side_effect = RuntimeError(LOCATOR)
        diagnostic = ui.diagnostic_text()
        self.assertIn('recording_readback_unknown', diagnostic)
        self.assertNotIn(LOCATOR, diagnostic)
        self.assertEqual(ui.state, 'handoff')  # the read-only checkpoint does not change state

    def test_live_does_not_produce_a_recording_observation(self):
        live = PlaybackSelection('live', ChannelKey('fixture', 'source', 'station'), 1, 'Listing')
        descriptor = replace(self.descriptor, selection=live, resolved_label='Station')
        self.assertTrue(self.native.handoff(descriptor, admit=lambda: True))
        self.list_item.assert_called_once_with(label='Station', offscreen=True)
        self.play.assert_called_once_with(LOCATOR, self.item, windowed=False)
        self.item.setArt.assert_not_called()
        self.assertIsNone(self.native.recording_readback())
        self.observers[-1].isPlaying.assert_not_called()
