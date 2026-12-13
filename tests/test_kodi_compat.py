"""Exercise the compatibility branches with explicit SDK doubles."""
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from channels_dvr.browser import Row, recording_row
from channels_dvr.dvr_write_controls import MANUAL_RECORD_CREATE, RECORD_CREATE, WRITE_KEYS, gui_policy
from channels_dvr.guide_episode_link import open_series_info
from channels_dvr.guide_library_actions import LibraryCopy, _native_info
from channels_dvr.kodi_compat import confirm_discard, matrix_confirmation_available, set_video_metadata
from channels_dvr.library_list_ui import item
from channels_dvr.manual_timer import resolve_local_start
from channels_dvr.models import AiringFacts, Recording
from channels_dvr.python_compat import dataclass, field
from channels_dvr.ui_dispatch import UiDispatcher
from channels_dvr.ui_modal import BoundDialog, ModalGui, guarded_confirmation
from channels_dvr.ui_text import FALLBACK, text


class KodiBindingsTests(TestCase):
    def test_matrix_recording_retains_metadata_and_browsing_folders_stay_pathless(self):
        recording = Recording('r', 'Pilot', 'Show', 0, 2, False, 100, 180,
                              watched=True, watched_known=True, namespace='fixture', provenance='dvr',
                              facts=AiringFacts(release_year=2024, genres=('Drama',), description='Summary'))
        leaf = recording_row(recording)
        factory = Mock()
        legacy = SimpleNamespace(setProperty=Mock(), setInfo=Mock(), setPath=Mock(),
                                 getVideoInfoTag=Mock(return_value=object()))
        folder = Row('folder', 'Show', 'Browse', (leaf,))
        gui = SimpleNamespace(ListItem=factory)
        w = SimpleNamespace(t=lambda key, **kw: text(FALLBACK, key, **kw), strings=FALLBACK)
        factory.return_value = legacy

        item(gui, w, folder, None, False, series_owner=recording)
        self.assertNotIn('path', factory.call_args.kwargs)
        legacy.setProperty.assert_any_call('HubFolder', '1')
        legacy.setProperty.assert_any_call('IsPlayable', 'false')
        legacy.getVideoInfoTag.assert_not_called()
        legacy.setInfo.assert_not_called()
        legacy.setPath.assert_not_called()
        legacy.setProperty.reset_mock()

        item(gui, w, leaf, recording, True)
        self.assertNotIn('path', factory.call_args.kwargs)
        legacy.setProperty.assert_any_call('HubFolder', '0')
        legacy.setProperty.assert_any_call('IsPlayable', 'false')
        legacy.setInfo.assert_called_once_with('video', {
            'mediatype': 'episode', 'title': 'Pilot', 'tvshowtitle': 'Show', 'season': 0,
            'episode': 2, 'year': 2024, 'genre': ['Drama'], 'plot': 'Summary', 'playcount': 1})
        legacy.setPath.assert_not_called()

    def test_partial_binding_chooses_legacy_before_first_write(self):
        set_title = Mock()
        legacy = SimpleNamespace(getVideoInfoTag=lambda: SimpleNamespace(setTitle=set_title), setInfo=Mock())
        labels = {'title': 'Fixture', 'mediatype': 'movie'}
        set_video_metadata(legacy, labels)
        set_title.assert_not_called()
        legacy.setInfo.assert_called_once_with('video', labels)

    def test_failure_in_new_setter_does_not_retry_with_legacy_metadata(self):
        tag = SimpleNamespace(setTitle=Mock(side_effect=RuntimeError('unavailable')))
        native = SimpleNamespace(getVideoInfoTag=lambda: tag, setInfo=Mock())
        with self.assertRaises(RuntimeError):
            set_video_metadata(native, {'title': 'Fixture'})
        native.setInfo.assert_not_called()

    def test_legacy_native_info_keeps_the_verified_library_locator(self):
        native = SimpleNamespace(setInfo=Mock())
        dialog = SimpleNamespace(info=Mock(return_value=True))
        gui = SimpleNamespace(ListItem=Mock(return_value=native), Dialog=lambda: dialog)
        copy = LibraryCopy('Pilot', 31, show_id=9, show='Show', season=0, episode=3)
        w = SimpleNamespace()
        for bad_path in ('plugin://example.invalid/', 'http://example.invalid/video', '/tmp/video|header=value'):
            self.assertFalse(_native_info(w, gui, copy, {'file': bad_path}, 'Plot'))
        gui.ListItem.assert_not_called()
        path = 'nfs://example.invalid/library/pilot.mkv'
        self.assertTrue(_native_info(w, gui, copy, {'file': path}, 'Plot'))
        gui.ListItem.assert_called_once_with(label='Pilot', path=path, offscreen=True)
        native.setInfo.assert_called_once_with('video', {
            'dbid': 31, 'mediatype': 'episode', 'title': 'Pilot', 'plot': 'Plot',
            'filenameandpath': path, 'tvshowtitle': 'Show', 'season': 0, 'episode': 3})
        dialog.info.assert_called_once_with(native)

    def test_legacy_series_info_is_a_folder_and_a_stale_proof_never_opens_it(self):
        detail = {'title': 'Show', 'plot': 'Summary', 'year': 2024, 'genre': ['Drama'], 'mpaa': 'TV-PG'}
        proof = ('source', 'event', 100, 9)
        host = object()
        library = SimpleNamespace(host=host, rpc=Mock(), _read=Mock(return_value=detail))
        w = SimpleNamespace(_guide_input=SimpleNamespace(series_proof=Mock(return_value=proof)),
                            selected_indexed_event=Mock(return_value=object()), _chrome=Mock(),
                            _owns_playback_foreground=lambda: True, strings=FALLBACK, _library_actions=library)
        native = SimpleNamespace(setIsFolder=Mock(), setInfo=Mock(), setProperty=Mock())
        gui = SimpleNamespace(ListItem=Mock(return_value=native), Dialog=Mock())
        with patch('channels_dvr.guide_episode_link.native_video_info', return_value=True) as show:
            self.assertTrue(open_series_info(w, gui))
            gui.ListItem.assert_called_once_with(label='Show', path='videodb://tvshows/titles/9/', offscreen=True)
            native.setIsFolder.assert_called_once_with(True)
            native.setProperty.assert_not_called()
            native.setInfo.assert_called_once_with('video', {
                'dbid': 9, 'mediatype': 'tvshow', 'title': 'Show', 'tvshowtitle': 'Show',
                'plot': 'Summary', 'year': 2024, 'genre': ['Drama'], 'mpaa': 'TV-PG'})
            show.assert_called_once_with(w, host, gui, gui.Dialog.return_value, native)
            gui.ListItem.reset_mock()
            show.reset_mock()
            w._guide_input.series_proof.side_effect = (proof, (*proof[:3], 10))
            self.assertTrue(open_series_info(w, gui))
            gui.ListItem.assert_not_called()
            show.assert_not_called()

    def test_missing_default_no_never_grants_permission_or_calls_yesno(self):
        read = Mock(return_value=True)
        matrix = gui_policy(SimpleNamespace())
        self.assertFalse(matrix.refresh(read))
        self.assertFalse(any(matrix.allows(key) for key in WRITE_KEYS))
        read.assert_not_called()
        modern = gui_policy(SimpleNamespace(DLG_YESNO_NO_BTN=10))
        self.assertTrue(modern.refresh(read))
        self.assertTrue(all(modern.allows(key) for key in WRITE_KEYS))
        dialog = Mock()
        self.assertIs(BoundDialog(SimpleNamespace(), dialog).yesno('Title', 'Body', defaultbutton=None), False)
        dialog.yesno.assert_not_called()

    def test_local_draft_discard_requires_the_nondefault_choice_on_matrix(self):
        dialog = Mock()
        for choice in (0, -1, True, None, 1):
            dialog.select.reset_mock(return_value=True)
            dialog.select.return_value = choice
            self.assertEqual(confirm_discard(dialog, None, 'Discard?', 'Body', 'No', 'Yes'), type(choice) is int and choice == 1)
            dialog.select.assert_called_once_with('Discard?', ['No', 'Yes'], preselect=0)
        dialog.yesno.assert_not_called()


class LegacyPythonTests(TestCase):
    def test_keyword_only_fields_keep_positional_and_frozen_contracts(self):
        @dataclass(frozen=True, slots=True)
        class Value:
            head: str
            hidden: str = field(default='hidden', kw_only=True, repr=False)
            tail: int = 0

        value = Value('head', 7, hidden='test')
        self.assertEqual((value.head, value.hidden, value.tail), ('head', 'test', 7))
        self.assertNotIn('hidden', repr(value))
        self.assertEqual(replace(value, tail=9).hidden, 'test')
        with self.assertRaises(TypeError):
            Value('head', 7, 'not allowed')
        with self.assertRaises(TypeError):
            Value('head', 7, tail=8)
        with self.assertRaises(FrozenInstanceError):
            value.tail = 8

    def test_utc_is_available_without_iana_data_and_fixed_offset_stays_ineligible(self):
        wall = datetime(2025, 1, 1, 12)
        with patch('channels_dvr.manual_timer.ZoneInfo', None):
            self.assertEqual(resolve_local_start(wall, timezone.utc), 1735732800)
            with self.assertRaisesRegex(ValueError, 'invalid_local_start'):
                resolve_local_start(wall, timezone(timedelta(hours=1)))


class MatrixConfirmationTests(TestCase):
    def setUp(self):
        self.now = 10.0
        self.top = None
        self.on_modal = Mock()
        self.native = Mock()
        fixture = self

        class Dialog:
            def __init__(self, *args):
                fixture.dialog = self
                self.focus = self.requested_focus = 100
                self.controls = {key: Mock() for key in (100, 101, 200, 201, 203)}
                self.properties = {}
                self.close = Mock()

            def doModal(self):
                fixture.top = self
                try:
                    self.onInit()
                    fixture.on_modal(self)
                finally:
                    fixture.top = None

            def getControl(self, ident):
                return self.controls[ident]

            def setProperty(self, name, value):
                self.properties[name] = value

            def getProperty(self, name):
                return self.properties.get(name, '')

            def setFocusId(self, ident):
                self.requested_focus = ident  # Native focus acknowledgment is asynchronous.

            def getFocusId(self):
                return self.focus

            def observe_focus(self):
                self.focus = self.requested_focus
                self.onFocus(self.focus)

        self.gui = SimpleNamespace(WindowXMLDialog=Dialog, Dialog=lambda: self.native,
            getCurrentWindowDialogId=lambda: 13001 if self.top else 9999,
            Window=lambda ident: self.top,
            ACTION_NAV_BACK=92, ACTION_PREVIOUS_MENU=10, ACTION_SELECT_ITEM=7)
        self.host = SimpleNamespace(getInfoLabel=Mock(return_value='19.5 (19.5.0) Git:20221224-f8fdeb6b1b'),
                                    getSkinDir=Mock(return_value='skin.estuary'))
        path = Path(__file__).parents[1] / 'script.channelsdvr.hub'
        spec = spec_from_file_location('channels_dvr._matrix_confirmation_fixture',
                                       path / 'resources/lib/channels_dvr/matrix_confirmation_ui.py')
        self.adapter = module_from_spec(spec)
        with patch.dict(sys.modules, {'xbmcgui': self.gui}):
            spec.loader.exec_module(self.adapter)
        self.adapter.monotonic = lambda: self.now
        self.dispatcher = UiDispatcher(clock=lambda: self.now)
        self.owner = SimpleNamespace(_dispatcher=self.dispatcher, _matrix_confirmation=True, path=str(path),
            _owns_playback_foreground=lambda: self.top is None,
            t=lambda key: text(FALLBACK, key))

    def confirm(self, scenario):
        self.on_modal.side_effect = scenario
        with patch.dict(sys.modules, {'channels_dvr.matrix_confirmation_ui': self.adapter}):
            gui = ModalGui(self.owner, self.gui)
            answer = guarded_confirmation(gui, gui.Dialog())('Review', 'Reason\n\nFull scope')
        self.native.yesno.assert_not_called()
        self.dialog.close.assert_called_once()
        self.dialog.controls[201].setText.assert_called_once_with('Reason\n\nFull scope')
        return answer

    @staticmethod
    def action(dialog, ident):
        dialog.onAction(SimpleNamespace(getId=lambda: ident))

    def arm(self, dialog):
        self.now += 1
        self.action(dialog, self.adapter.RIGHT)
        dialog.observe_focus()
        self.assertEqual(dialog.getFocusId(), self.adapter.YES)

    def select(self, dialog):
        dialog.onClick(dialog.getFocusId())
        self.action(dialog, self.gui.ACTION_SELECT_ITEM)

    def test_positive_detection_and_timer_only_policy(self):
        self.assertTrue(matrix_confirmation_available(self.host, self.gui))
        self.host.getInfoLabel.assert_called_once_with('System.BuildVersion')
        policy = gui_policy(self.gui, matrix_timer=True)
        self.assertFalse(policy.allows(MANUAL_RECORD_CREATE))
        read = Mock(return_value=True)
        self.assertTrue(policy.refresh(read))
        read.assert_called_once_with(RECORD_CREATE)
        self.assertTrue(policy.allows(MANUAL_RECORD_CREATE))
        self.assertFalse(any(policy.allows(key) for key in WRITE_KEYS))
        policy.revoke()
        self.assertFalse(policy.allows(MANUAL_RECORD_CREATE))
        for build in ('', '19.50', '19.5-alpha', '19.5 malformed', '20.5 (20.5.0)', '21.3', '22.0', None):
            self.host.getInfoLabel.return_value = build
            with self.subTest(build=build):
                self.assertFalse(matrix_confirmation_available(self.host, self.gui))
        self.host.getInfoLabel.side_effect = RuntimeError('SDK unavailable')
        self.assertFalse(matrix_confirmation_available(self.host, self.gui))
        self.host.getInfoLabel.side_effect = None
        self.host.getInfoLabel.return_value = '19.5'
        self.host.getSkinDir.return_value = 'skin.other'
        self.assertFalse(matrix_confirmation_available(self.host, self.gui))

    def test_native_default_no_uses_injected_dialog(self):
        self.gui.DLG_YESNO_NO_BTN = 10  # A newer SDK double.
        self.assertFalse(matrix_confirmation_available(self.host, self.gui))
        self.native.yesno.return_value = True
        gui = ModalGui(self.owner, self.gui)
        self.assertIs(guarded_confirmation(gui, gui.Dialog())('Review', 'Scope'), True)
        self.native.yesno.assert_called_once_with('Review', 'Scope', defaultbutton=10)
        self.assertTrue(gui_policy(self.gui).refresh(lambda key: True))

    def test_no_default_repeated_select_and_fresh_positive_in_a_new_review(self):
        def repeated(dialog):
            self.assertEqual(dialog.getFocusId(), self.adapter.NO)
            dialog.controls[101].setEnabled.assert_called_once_with(False)
            for _ in range(4):
                self.select(dialog)

        def positive(dialog):
            self.arm(dialog)
            self.select(dialog)
            self.select(dialog)

        self.assertFalse(self.confirm(repeated))
        self.assertTrue(self.confirm(positive))
        self.assertFalse(self.confirm(repeated))

    def test_back_left_focus_loss_and_unpaired_or_early_input_deny(self):
        def reject(dialog):
            self.arm(dialog)
            self.action(dialog, self.gui.ACTION_NAV_BACK)
            self.select(dialog)

        def left_before_focus_update(dialog):
            self.now += 1
            self.action(dialog, self.adapter.RIGHT)
            self.action(dialog, self.adapter.LEFT)
            dialog.focus = self.adapter.YES  # Late focus update cannot re-arm.
            self.select(dialog)

        def lost_focus(dialog):
            self.arm(dialog)
            dialog.onFocus(self.adapter.NO)
            self.select(dialog)

        def direct_click(dialog):
            self.arm(dialog)
            dialog.onClick(self.adapter.YES)

        def right_repeat_at_entry(dialog):
            for _ in range(5):
                self.now += .2
                self.action(dialog, self.adapter.RIGHT)
            dialog.observe_focus()
            self.assertEqual(dialog.getFocusId(), self.adapter.NO)
            self.select(dialog)

        for script in (reject, left_before_focus_update, lost_focus, direct_click, right_repeat_at_entry):
            with self.subTest(script=script.__name__):
                self.assertFalse(self.confirm(script))

    def test_callback_identity_parent_input_and_close_failures_deny(self):
        def identity(dialog):
            self.arm(dialog)
            self.top = SimpleNamespace(getProperty=lambda key: 'another-modal')
            self.select(dialog)

        def callback(dialog):
            self.arm(dialog)
            dialog.onAction(SimpleNamespace(getId=Mock(side_effect=RuntimeError('callback failed'))))
            self.select(dialog)

        def parent_activation(dialog):
            self.arm(dialog)
            self.dispatcher.note_raw_activation()
            self.select(dialog)

        def close(dialog):
            self.arm(dialog)
            dialog.close.side_effect = RuntimeError('close failed')
            self.select(dialog)

        for script in (identity, callback, parent_activation, close):
            with self.subTest(script=script.__name__):
                self.assertFalse(self.confirm(script))
