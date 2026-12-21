from channels_dvr.pass_editor_ui import open_draft
"""Hub route/pointer regressions with inert controls, and pure bookmark policy tests."""
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from threading import Event as Signal, get_ident
from time import monotonic, sleep, time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET
from urllib.parse import parse_qs, urlsplit

from channels_dvr.artwork import ArtBuilder, channel_key, event_key
from channels_dvr.artwork_ui import ArtworkUI
from channels_dvr.bookmark_storage import BookmarkReadState, BookmarkStore
from channels_dvr.dvr_ui import TABS as DVR_TABS
from channels_dvr.guide import BY_SOURCE, GuideController
from channels_dvr.guide_fixtures import stress_repository
from channels_dvr.guide_index import IndexInput, build_index
from channels_dvr.guide_limits import MIB, response_preset
from channels_dvr.guide_render import (GRID_LEFT, GUIDE_PANEL_TOP, GUIDE_TAB_INSET, ROW_PITCH, ROW_TOP)
from channels_dvr.guide_screen import (CLOCK, DAY, DESCRIPTION, GUIDE_SURFACE, HEADING, LOCAL_MATCH, METADATA,
                                       NOW, RANGE, RATINGS, TITLE, day_choices, paint_clock, paint_preview, timeline_x)
from channels_dvr.guide_source_filter import SETTING as GUIDE_SOURCE, updated as saved_guide_source
from channels_dvr.hub_bookmarks import (
    BookmarkScope, HubBookmarks, MAX_BOOKMARK_BYTES, MAX_RECENT_TERMS,
    StartupAdmission, decode_bookmarks, encode_bookmarks, startup_destination,
)
from channels_dvr.hub_session_ui import BookmarkWorker
from channels_dvr.library import LibraryBrowser
from channels_dvr.live_loader import DevelopmentConfig, IndexedLoadResult, IndexResult, LoadResult, MetadataSubmission
from channels_dvr.live_session import LiveDataSession
from channels_dvr.metadata_models import MetadataBatch
from channels_dvr.metadata_repository import DevelopmentSnapshot
from channels_dvr.models import Channel, ChannelKey, Event, Job, Recording
from channels_dvr.normalization import DataState
from channels_dvr.playback_descriptors import LiveProviderScope, PlaybackDescriptor
from channels_dvr.playback_ui import PlaybackUI
from channels_dvr.playback_worker import PlaybackResult
from channels_dvr.recording_worker import RecordingResult
from channels_dvr.repository import MockRepository
from channels_dvr.search import airing_key
from channels_dvr.search_projection import PassId, ProgrammeId, RecordingId, ScheduledId, SearchCategory
from channels_dvr.series_manager_models import GeneralSeriesPlan, ManagerView, ScopedCreatePlan, rule_rows
from channels_dvr.session import OfflineDataSession
from channels_dvr.ui_chrome import (ACTIONS, BACK, CONTENT, CONTEXT, DETAILS, DOWN, GUIDE_ACTIONS, GUIDE_LIBRARY, GUIDE_OTHER_TIMES,
                                   GUIDE_EPISODES, GUIDE_MORE, GUIDE_RECORD, GUIDE_WATCH, INFO, LEFT, NAV, NAV_BACK,
                                   PAGE_DOWN, PAGE_UP, RIGHT, UP, WHEEL_DOWN, WHEEL_UP)
from channels_dvr.ui_navigation import command_label, execute_command, execute_connection
from channels_dvr.ui_recordings import SORT, SOURCE, TABS as RECORDINGS_TABS
from channels_dvr.ui_search import TABS as SEARCH_TABS
from channels_dvr.ui_routes import PRIMARY, Route, launch_view

ADDON = Path(__file__).resolve().parents[1] / 'script.channelsdvr.hub'
ADAPTER = ADDON / 'resources/lib/channels_dvr/kodi_ui.py'
PASS_BUILD = '2026.10.24.0621'


class Control:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.ident = None
        self.properties = {}

    def getId(self):
        return self.ident

    def __getattr__(self, name):
        if name.startswith('set'):
            return lambda *args: self.properties.update({name: args})
        raise AttributeError(name)


class WindowXML:
    def __init__(self, *args, **kwargs):
        ids = (100, 109, 110, *range(112, 118), *range(120, 132), *range(140, 144),
               *range(150, 165), *NAV, *range(206, 212), *SEARCH_TABS, *DVR_TABS,
               *ACTIONS, *range(400, 406), *range(450, 456), *range(460, 472))
        self.controls = {ident: Control() for ident in ids}
        self.serial = 3000
        self.focus_id = 100
        self.focus_writes = []
        self.native_close = 0

    def getControl(self, ident):
        return self.controls[ident]

    def getFocusId(self):
        return self.focus_id

    def setFocusId(self, ident):
        self.focus_writes.append(ident)
        self.focus_id = ident

    def addControl(self, control):
        self.serial += 1
        control.ident = self.serial
        self.controls[self.serial] = control

    def addControls(self, controls):
        for control in controls:
            self.addControl(control)

    def removeControl(self, control):
        del self.controls[control.ident]

    def close(self):
        self.native_close += 1


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.profile = TemporaryDirectory()
        self.addCleanup(self.profile.cleanup)
        self.front = 10000
        self.native_dialog = 9999  # Omega WINDOW_INVALID: no active modal.
        self.dialog = SimpleNamespace(select=Mock(return_value=-1), textviewer=Mock(), ok=Mock(), notification=Mock(),
                                      input=Mock(return_value=''), yesno=Mock(return_value=False))
        self.gui = SimpleNamespace(WindowXML=WindowXML, WindowXMLDialog=WindowXML, ControlLabel=Control, ControlImage=Control, ControlButton=Control,
                                   getCurrentWindowId=lambda: self.front, Dialog=lambda: self.dialog, INPUT_ALPHANUM=0,
                                   getCurrentWindowDialogId=lambda: self.native_dialog,
                                   ACTION_MOUSE_LEFT_CLICK=100, ACTION_SELECT_ITEM=7, ACTION_STOP=13,
                                   DLG_YESNO_NO_BTN=10)
        fakes = patch.dict(sys.modules, {'xbmc': SimpleNamespace(), 'xbmcgui': self.gui, 'xbmcvfs': SimpleNamespace(translatePath=lambda path: path)})
        fakes.start()
        self.addCleanup(fakes.stop)
        # Isolate the adapter's SDK base class from the separate Dashboard fakes.
        spec = spec_from_file_location('channels_dvr._phase1_fake_adapter', ADAPTER)
        self.adapter = module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        self.w = self.window()

    def window(self, start='Dashboard', *, configure=None):
        w = self.adapter.ChannelsWindow(start_view=start)
        w._addon = SimpleNamespace(getSettingBool=lambda key: key == 'ShowDeveloperTools', getSettingString=lambda _: '',
                                   setSettingBool=Mock(), setSettingString=Mock(), openSettings=Mock())
        w._guide_runtime.poll = Mock(return_value=False)
        w._guide_runtime.close = Mock()
        w._artwork_ui = SimpleNamespace(poll=lambda: False, update=lambda **kwargs: None, draw=lambda gui: None,
                                       clear_preview=lambda: None,
                                       ready=lambda: False, reset=lambda: None, close=lambda: None, detached=lambda: None)
        w._metadata_loader.request = self.forbidden('metadata')
        w._playback_ui.request = self.forbidden('play')
        w._recording_ui.request = self.forbidden('recording')
        w._save_development = self.forbidden('settings write')
        if configure is not None:
            configure(w)
        w.onInit()
        w.process_pending()
        self.addCleanup(w.shutdown)
        return w

    def test_guide_shell_waits_to_paint_until_kodi_initializes_controls(self):
        def before_native_init(window):
            window._paint_pending = True
            with patch.object(window, 'render') as render:
                window.process_pending()
                render.assert_not_called()
            self.assertFalse(window.initialized)
            self.assertTrue(window._paint_pending)
        w = self.window('Guide', configure=before_native_init)
        self.assertTrue(w.initialized)
        self.assertEqual(w.view, 'Guide')
        self.assertFalse(w._paint_pending)

    def test_pass_toolbar_offers_short_create_only_with_permission(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        w.dvr_write_allowed = lambda key: key == 'dvr_allow_pass_create'
        self.assertNotIn(308, w._chrome.available())
        self.pass_result(workers[-1], rows)
        self.assertEqual(w._chrome.available()[308], ('dvr.new_pass', 'series_new_short'))
        w.dvr_write_allowed = lambda _: False
        self.assertNotIn(308, w._chrome.available())
        w.dvr_write_allowed = lambda _: True
        w._dvr.tab = 'dvr.scheduled'
        self.assertNotIn(308, w._chrome.available())

    @staticmethod
    def forbidden(label):
        return Mock(side_effect=AssertionError('unexpected ' + label))

    def seed(self):
        w = self.w
        w.transient_demo_mode = True
        w.repository = repository = MockRepository()
        w.library = LibraryBrowser(repository.recordings, strings=w.strings)
        w.data_session = OfflineDataSession(repository, strings=w.strings)
        w.guide = GuideController(repository, strings=w.strings)
        runtime_class = type(w._guide_runtime)
        ready = patch.object(runtime_class, 'ready', property(lambda runtime: runtime.window.demo_allowed()))
        ready.start()
        self.addCleanup(ready.stop)
        # This cohort exercises the prepared presentation boundary. The real
        # index/transport publication tests live in the guide/loader cohorts.
        w._guide_runtime.selected = lambda event=None: event or w.guide.selected_event()
        w.render()
        return repository

    def post_action(self, code):
        self.w.onAction(SimpleNamespace(getId=lambda: code))

    def action(self, code):
        self.post_action(code)
        self.w.process_pending()

    def click(self, ident):
        self.w.focus_id = ident  # Kodi focuses the hit before dispatching CLICKED.
        self.w.onClick(ident)
        self.w.process_pending()

    def enter(self, view):
        self.assertTrue(execute_command(self.w, self.gui, 'view.' + view.lower()))

    def settings_group(self, group):
        self.enter('Settings')
        self.click(self.hits('row')[(f'settings.{group}',)])

    def settings_refresh(self):
        self.settings_group('maintenance')
        self.click(self.hits('row')[('connection.refresh',)])
        self.enter('DVR')
        self.w.process_pending()

    def hits(self, kind):
        return {intent.target[1:]: ident for ident, intent in self.w._chrome.presented.items()
                if intent.target and intent.target[0] == kind}

    def test_new_profile_focuses_configure_then_explicit_connect_only_after_save(self):
        self.w = w = self.window(None)
        self.assertEqual(w.getFocusId(), 308)
        self.dialog.input.return_value = ''
        self.click(308)
        self.assertEqual(w.getFocusId(), 308)
        w._save_development.assert_not_called()
        self.dialog.input.return_value = 'not a DVR address'
        self.click(308)
        self.assertEqual(w.getFocusId(), 308)
        w._save_development.assert_not_called()

        saved = {}
        w._addon.getSettingString = lambda key: saved.get(key, '')
        w._addon.setSettingString = lambda key, value: (saved.__setitem__(key, value) is None)
        w._save_development = self.adapter.ChannelsWindow._save_development.__get__(w)
        self.dialog.input.return_value = '192.0.2.9'
        self.click(308)
        self.assertEqual(w.getFocusId(), 309)
        self.assertEqual(saved, {'server_origin': 'http://192.0.2.9:8089'})
        w._addon.setSettingBool.assert_not_called()
        w._metadata_loader.request.assert_not_called()

        other = self.window(None, configure=lambda existing:
                            setattr(existing._addon, 'getSettingString', w._addon.getSettingString))
        self.assertEqual(other.getFocusId(), 200)
        self.enter('Guide')
        self.action(NAV_BACK)
        self.assertEqual(w.getFocusId(), 201)

    def test_primary_navigation_and_back_from_all_regions(self):
        w = self.w
        self.assertEqual([w._chrome.capture(i).command for i in NAV],
                         ['view.' + view.lower() for view in PRIMARY])
        self.assertEqual(w.getFocusId(), 200)
        self.assertNotIn(310, w._chrome.presented)
        self.assertNotIn(304, w._chrome.presented)
        self.action(UP)
        self.assertEqual(w.getFocusId(), 200)
        for view in PRIMARY[1:]:
            for focus in (CONTENT, 200, 304):
                with self.subTest(view=view, focus=focus):
                    self.enter(view)
                    self.assertEqual(w.getFocusId(), {'Guide': CONTENT, 'Recordings': 202,
                                                       'DVR': 230, 'Search': 306, 'Settings': CONTENT}[view])
                    w.focus_id = focus
                    self.action(NAV_BACK)
                    if view == 'Guide':
                        self.assertEqual((w.view, w.getFocusId()), ('Guide', 201))
                        self.action(NAV_BACK)
                    self.assertEqual(w.view, 'Dashboard')
                    self.assertEqual(w.getFocusId(), 200 + PRIMARY.index(view))
        self.action(DOWN)
        self.assertEqual(w.getFocusId(), 308)  # Disconnected: Configure first.
        self.action(RIGHT)
        self.action(UP)
        self.assertEqual(w.getFocusId(), 205)  # Return to the originating nav tab.
        self.action(DOWN)
        self.assertEqual(w.getFocusId(), 308)
        self.action(NAV_BACK)
        self.assertTrue(w._closed)
        self.assertEqual(w.native_close, 1)

    def test_directional_edges_do_not_reverse_or_activate_across_primary_screens(self):
        self.seed()
        w = self.w
        for view in ('Dashboard', 'Recordings', 'DVR', 'Search', 'Settings'):
            with self.subTest(view=view):
                self.enter(view)
                nav = 200 + PRIMARY.index(view)
                w.focus_id = nav
                self.action(UP)
                self.assertEqual(w.getFocusId(), nav)
                self.action(RIGHT)
                self.assertEqual(w.getFocusId(), 200 + (nav - 200 + 1) % 6)
                self.assertEqual(w.view, view)
                self.action(LEFT)
                self.assertEqual(w.getFocusId(), nav)
                footer = next(ident for ident in w._chrome.presented if 300 <= ident <= 322)
                w.focus_id = footer
                self.action(DOWN)
                if view == 'Recordings':
                    self.assertEqual(w.getFocusId(), CONTENT)
                    w.library.move(len(w.library.rows()))
                    w.render()
                    self.action(DOWN)
                    self.assertEqual(w.getFocusId(), CONTENT)
                elif view == 'DVR':
                    self.assertEqual(w.getFocusId(), CONTENT)
                else:
                    self.assertEqual(w.getFocusId(), footer)
                self.action(UP)
                self.assertNotEqual(w.getFocusId(), footer)
                self.assertEqual(w.view, view)

    def test_kodi_launch_names_and_scheduled_alias(self):
        for view in PRIMARY:
            self.assertEqual(launch_view(view), view)
        for legacy, target in (('Scheduled', 'DVR'), ('unknown', 'Dashboard'), ('', 'Dashboard')):
            self.assertEqual(launch_view(legacy), target)
        launch = Mock()
        addon = SimpleNamespace(getAddonInfo=lambda key: self.profile.name if key == 'profile' else str(ADDON))
        fake_entry = SimpleNamespace(open_window=launch)
        with patch.dict(sys.modules, {'xbmcaddon': SimpleNamespace(Addon=lambda addon_id: addon),
                                     'channels_dvr.kodi_ui': fake_entry}), patch.object(sys, 'path', sys.path.copy()):
            for arguments, view in (([], None), (['Dashboard'], 'Dashboard'), (['unknown'], 'Dashboard'),
                                    (['Scheduled'], 'DVR'), (['Guide'], 'Guide'),
                                    (['Recordings'], 'Recordings'), (['Search'], 'Search'), (['Guide', 'bad'], 'Dashboard')):
                with patch.object(sys, 'argv', ['default.py', *arguments]):
                    runpy.run_path(str(ADDON / 'default.py'), run_name='__main__')
                launch.assert_called_with(str(ADDON), addon, start_view=view)

    def test_settings_entry_runs_owner_loop_and_restores_back_landings(self):
        addon = SimpleNamespace(getAddonInfo=lambda key: self.profile.name if key == 'profile' else str(ADDON), getSettingString=lambda _: '',
                               getSettingBool=lambda _: False)
        opened = []
        inputs = iter(('launch', 'settings', 'move', 'enter', 'group', 'enter', 'group', 'dashboard', 'exit'))
        case = self

        class EntryWindow(self.adapter.ChannelsWindow):
            def show(self):
                opened.append(self)
                case.front = 13017
                self.onInit()

        def drive(_wait):
            w, = opened
            phase = next(inputs)
            if phase == 'launch':
                self.assertEqual((w._route, w.getFocusId()), (Route('Dashboard'), 308))
                w.onAction(SimpleNamespace(getId=lambda: UP))
                w.onAction(SimpleNamespace(getId=lambda: LEFT))
            elif phase == 'settings':
                self.assertEqual((w._route, w.getFocusId()), (Route('Dashboard'), 205))
                w.onClick(205)
            elif phase == 'move':
                self.assertEqual((w._route, w.getFocusId()), (Route('Settings'), CONTENT))
                w.onAction(SimpleNamespace(getId=lambda: LEFT))
                w.onAction(SimpleNamespace(getId=lambda: DOWN))
            elif phase == 'enter':
                self.assertEqual((w._route, w.getFocusId()), (Route('Settings'), CONTENT))
                w.onClick(CONTENT)
            elif phase == 'group':
                self.assertEqual(w._route.settings_group, 'settings.maintenance')
                w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
            elif phase == 'dashboard':
                self.assertEqual((w._route, w.getFocusId()), (Route('Settings'), CONTENT))
                w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
            elif phase == 'exit':
                self.assertEqual((w._route, w.getFocusId()), (Route('Dashboard'), 205))
                w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
            return False

        monitor = SimpleNamespace(abortRequested=lambda: False, waitForAbort=drive)
        with patch.object(self.adapter, 'ChannelsWindow', EntryWindow), \
                patch.object(self.adapter.xbmc, 'Monitor', return_value=monitor, create=True), \
                patch.dict(sys.modules, {'xbmcaddon': SimpleNamespace(Addon=lambda _: addon),
                                         'channels_dvr.kodi_ui': self.adapter}), \
                patch.object(sys, 'path', sys.path.copy()), \
                patch.object(sys, 'argv', ['default.py']):
            runpy.run_path(str(ADDON / 'default.py'), run_name='__main__')
        self.assertEqual(opened[0].native_close, 1)

    def test_kodi_entry_keeps_cold_recordings_when_guide_is_incomplete(self):
        from test_metadata_repository import FakeClient, file_row, guide, page

        config = DevelopmentConfig.from_address('192.0.2.10')
        addon = SimpleNamespace(getAddonInfo=lambda key: self.profile.name if key == 'profile' else str(ADDON),
                               getSettingString=lambda key: config.origin if key == 'server_origin' else '',
                               getSettingBool=lambda key: key == 'development_metadata_enabled')
        case = self

        class EntryWindow(self.adapter.ChannelsWindow):
            def show(window):
                opened.append(window)
                case.front = 13017
                window._metadata_loader._client_factory = lambda _: client
                window._dashboard_ui.worker.request = case.forbidden('Dashboard transport')
                window._recording_ui.request = case.forbidden('recording mutation')
                window._playback_ui.request = case.forbidden('unsolicited playback')
                window.onInit()

        def drive(_wait):
            self.w, = opened
            session = self.w._live_session
            if session is None or not session.read_details:
                self.assertLess(monotonic(), deadline, 'Cold listing read did not complete')
                sleep(.005)
                return False
            self.assertEqual(self.w.view, destination)
            self.assertFalse(session.guide().can_browse)
            self.assertIsNone(session.guide_origin)
            self.assertIsNone(session.actual_version)
            self.assertEqual(session.recordings().state, DataState.READY)
            if destination == 'Guide':
                self.assertIsNone(self.w.selected_indexed_event())
                self.assertNotIn(GUIDE_WATCH, self.w._chrome.available())
                self.enter('Recordings')
            self.click(220)  # Recent recordings.
            row, = self.w._rows()
            self.assertEqual(self.w.library.recordings_by_row[row.id].id, 'cold-file')
            self.settings_group('maintenance')
            self.click(self.hits('row')[('connection.diagnostics',)])
            _, details = self.dialog.textviewer.call_args.args
            self.assertIn('Latest listing read (redacted)', details)
            self.assertIn('events: partial', details)
            self.assertIn('recordings: ready', details)
            self.assertNotIn(config.origin, details)
            return True

        monitor = SimpleNamespace(abortRequested=lambda: False, waitForAbort=drive)
        for destination in ('Guide', 'Recordings'):
            with self.subTest(destination=destination):
                client = FakeClient()
                client.namespace = config.namespace
                client.windows = [[guide('temporarily-unlisted', start=int(time()))], [], [], []]
                client.pages = [page(file_row('cold-file'), total=1)]
                opened = []
                deadline = monotonic() + 4
                self.dialog.textviewer.reset_mock()
                with patch.object(self.adapter, 'ChannelsWindow', EntryWindow), \
                        patch.object(self.adapter.xbmc, 'Monitor', return_value=monitor, create=True), \
                        patch.dict(sys.modules, {'xbmcaddon': SimpleNamespace(Addon=lambda _: addon),
                                                 'channels_dvr.kodi_ui': self.adapter}), \
                        patch.object(sys, 'path', sys.path.copy()), \
                        patch.object(sys, 'argv', ['default.py', destination]):
                    runpy.run_path(str(ADDON / 'default.py'), run_name='__main__')
                self.dialog.textviewer.assert_called_once()
                self.assertEqual(opened[0].native_close, 1)

    def test_post_31_cold_preview_navigation_and_positive_recovery(self):
        from guide_fill_fixture import FillFixture, SLOT, START, VALID_FIRST, VISIBLE
        from channels_dvr.ui_navigation import more_entries

        config = DevelopmentConfig.from_address('192.0.2.10')
        client = FillFixture(config.namespace)
        addon = SimpleNamespace(getAddonInfo=lambda key: self.profile.name if key == 'profile' else str(ADDON),
                               getSettingString=lambda key: config.origin if key == 'server_origin' else '',
                               getSettingBool=lambda key: key in ('development_metadata_enabled',
                                                                 'dvr_allow_record_create'))
        opened = []
        case = self
        phase = 0
        deadline = monotonic() + 10
        saved = {}

        class EntryWindow(self.adapter.ChannelsWindow):
            utc_now = staticmethod(lambda: START)

            def show(window):
                opened.append(window)
                case.front = 13017
                window._metadata_loader._client_factory = lambda _: client
                window._guide_runtime._disk_cache.tick = Mock()
                window._dashboard_ui.worker.request = case.forbidden('Dashboard transport')
                window._recording_ui.request = case.forbidden('recording mutation')
                window._playback_ui.request = case.forbidden('unsolicited playback')
                window.onInit()

        def drive(_wait):
            nonlocal phase
            self.w, = opened
            w = self.w
            session, runtime = w._live_session, w._guide_runtime
            self.assertLess(monotonic(), deadline, f'Guide phase {phase}')
            if (session is None or not session.read_details or session.loading or runtime.context
                    or runtime._request or runtime.result):
                sleep(.005)
                return False
            if phase == 0:
                self.assertEqual(w.view, 'Guide')
                self.assertTrue(runtime.preview_display and runtime.ready)
                self.assertEqual(len(w.guide.current_product.channels), VISIBLE)
                self.assertEqual({c.key for c in w.guide.channels},
                                 {e.channel for e in w.guide.current_product.events})
                self.assertEqual(len(w.guide.current_product.events), VALID_FIRST + 6)
                self.assertEqual(w.controls[114].properties['setLabel'], (w.t('guide_cold_preview'),))
                self.assertEqual((w.repository.channels, w.repository.events), ((), ()))
                self.assertIsNone(session.guide_origin)
                self.assertIsNone(session.actual_version)
                self.assertFalse(session.guide().can_browse)
                self.assertEqual(w.getFocusId(), CONTENT)
                self.assertEqual(w.controls[TITLE].properties['setLabel'], ('Fixture listing 1 at slot 0',))
                self.action(DOWN)
                self.assertEqual(w.controls[TITLE].properties['setLabel'], ('Fixture listing 2 at slot 0',))
                self.action(RIGHT)
                self.assertEqual(w.guide.selection.anchor, START + SLOT)
                self.assertEqual(w.controls[TITLE].properties['setLabel'], ('Fixture listing 2 at slot 1',))
                self.click(CONTENT)
                self.assertEqual(w._chrome.guide_region, 'pane')
                self.assertIsNone(w.selected_indexed_event())
                self.assertIn(GUIDE_WATCH, w._chrome.available())
                watch = w._playback_ui.selection(rebind=False)
                self.assertEqual(watch.identity, w.guide.selection.channel)
                self.assertEqual(watch.title, '2 Fixture channel 2')
                self.assertTrue(watch.require_source)
                self.assertNotIn(GUIDE_RECORD, w._chrome.available())
                self.assertNotIn('guide.manual_timer', dict(more_entries(w)))
                self.dialog.ok.assert_not_called()
                self.dialog.notification.assert_not_called()
                self.action(NAV_BACK)
                client.incomplete = False
                w._request_live(START)
            elif phase == 1:
                self.assertTrue(runtime.ready)
                self.assertFalse(runtime.preview_display)
                self.assertIsNotNone(session.guide_origin)
                self.assertIsNotNone(w.selected_indexed_event())
                self.assertIsNotNone(w._playback_ui.selection(rebind=False))
                w.guide.jump(START + SLOT)
                self.assertTrue(w._recording_ui.pane_action().enabled)
                saved['product'], saved['events'] = w.guide.current_product, w.repository.events
                saved['time'] = session.guide().updated_at
                client.incomplete = True
                w._request_live(START)
            else:
                self.assertIs(w.guide.current_product, saved['product'])
                self.assertIs(w.repository.events, saved['events'])
                self.assertEqual(session.guide().updated_at, saved['time'])
                self.assertTrue(session.guide().stale)
                self.assertEqual(session.guide().state, DataState.PARTIAL)
                self.assertFalse(runtime.preview_display)
                self.assertTrue(w._playback_ui.selection(rebind=False).require_source)
                self.assertIsNone(w.selected_indexed_event())
                self.assertEqual(len(client.requested_windows), 12)
                return True
            phase += 1
            return False

        monitor = SimpleNamespace(abortRequested=lambda: False, waitForAbort=drive)
        with patch.object(self.adapter, 'ChannelsWindow', EntryWindow), \
                patch.object(self.adapter.xbmc, 'Monitor', return_value=monitor, create=True), \
                patch.dict(sys.modules, {'xbmcaddon': SimpleNamespace(Addon=lambda _: addon),
                                         'channels_dvr.kodi_ui': self.adapter}), \
                patch.object(sys, 'path', sys.path.copy()), \
                patch.object(sys, 'argv', ['default.py', 'Guide']):
            runpy.run_path(str(ADDON / 'default.py'), run_name='__main__')

    def test_forum33_guide_entry_and_refresh_after_three_partial_windows(self):
        self._forum33_guide_entry_and_refresh(saved_slot=False)

    def test_forum33_guide_entry_blends_saved_slot_without_granting_actions(self):
        self._forum33_guide_entry_and_refresh(saved_slot=True)

    def _forum33_guide_entry_and_refresh(self, *, saved_slot):
        from channels_dvr.guide_delivery import GuideDelivery
        from channels_dvr.guide_disk_cache import GuideDiskCache, cache_scope
        from channels_dvr.guide_fill_store import SlotFillStore
        from channels_dvr.metadata_models import public_channels
        from guide_fill_fixture import FORUM33_EVENTS, FORUM33_VISIBLE, Forum33Fixture, SLOT, START, VERSION
        from test_metadata_http import FakeResponse, status_response

        config = DevelopmentConfig.from_address('192.0.2.10')
        client = Forum33Fixture(config.namespace)
        profile = TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        now = int(time())
        client.opening = now - now % SLOT if saved_slot else START
        start = client.opening
        if saved_slot:
            cache = GuideDiskCache(profile.name)
            lineup = public_channels(client.public_channels(), config.namespace, quarantine_conflicts=True)
            scope = cache_scope(config, client.verify_status(), (channel.key for channel in lineup.items))
            store = SlotFillStore(cache, scope, 'fixture', 'large')
            check = lambda: None
            key = next(channel.key for channel in lineup.items if channel.number == '1')
            listing = Event('saved', key, start, start + SLOT, 'Fixture listing 1 at slot 0 (saved)')
            proof = GuideDelivery(start, start+SLOT, frozenset(c.key for c in lineup.items), frozenset())
            encoded = cache.encode_rows(start, start + SLOT, (listing,), now, check, delivery=(proof,))
            self.assertTrue(store.finish(store.claim(now, 0, 'fixture-complete', check),
                                         now, 'listings', check, encoded=encoded))
            disk_before = cache.path.read_bytes()
        addon = SimpleNamespace(getAddonInfo=lambda key: profile.name if key == 'profile' else str(ADDON),
                               getSettingString=lambda key: {'server_origin': config.origin,
                                   'guide_response_limit': 'large'}.get(key, ''),
                               getSettingBool=lambda key: key in ('development_metadata_enabled',
                                                                 'dvr_allow_record_create'))
        case = self
        opened = []
        phase = 0
        deadline = monotonic() + 25
        saved = {}
        inventory = json.dumps(client.public_channels(), separators=(',', ':')).encode()

        class Listings:
            def open(self, request, *, timeout):
                target = urlsplit(request.full_url)
                if target.path == '/status':
                    client.verify_status()
                    return status_response(VERSION)
                if target.path == '/api/v1/channels':
                    return FakeResponse(inventory)
                if target.path == '/dvr/files':
                    return FakeResponse(b'{"items":[],"total":0}')
                if target.path == '/api/v1/jobs':
                    return FakeResponse()
                case.assertEqual(target.path, '/devices/ANY/guide')
                query = parse_qs(target.query)
                case.assertEqual(set(query), {'time', 'duration', 'raw'})
                case.assertEqual(query['raw'], ['false'])
                rows = client.guide_window(int(query['time'][0]), int(query['duration'][0]))
                body = json.dumps(rows, separators=(',', ':')).encode()
                case.assertLess(len(body), 16 * MIB)
                response = FakeResponse(body)
                response.headers['Content-Length'] = str(len(body))
                return response

        class EntryWindow(self.adapter.ChannelsWindow):
            utc_now = staticmethod(lambda: start)

            def show(window):
                opened.append(window)
                case.front = 13017
                window._recording_ui._programme_profile = lambda: profile.name
                window._guide_runtime._disk_cache.tick = Mock()
                window._dashboard_ui.worker.request = case.forbidden('Dashboard transport')
                window._dvr.request_refresh = Mock()
                window._recording_ui.request = case.forbidden('recording mutation')
                window.onInit()

        def refresh():
            self.settings_group('maintenance')
            self.click(self.hits('row')[('connection.refresh',)])
            if phase == 0:
                self.enter('Guide')

        def drive(_wait):
            nonlocal phase
            self.w, = opened
            w = self.w
            session, runtime = w._live_session, w._guide_runtime
            self.assertLess(monotonic(), deadline, f'Guide phase {phase}')
            if (session is None or not session.read_details or session.loading or runtime.context
                    or runtime._request or runtime.result):
                sleep(.005)
                return False
            if phase in (0, 1):
                if w._chrome.guide_region == 'pane':
                    self.action(NAV_BACK)
                details = session.read_details
                self.assertIn('items=15122, completed_windows=0, requested_windows=4, delivered_windows=3', details)
                self.assertIn('guide_time_limit', details)
                self.assertTrue(runtime.preview_display and runtime.ready, details)
                self.assertIn('window_4_result=time_budget', details)
                self.assertIn('verify_status: ok (HTTP 200)', details)
                self.assertNotIn('response_too_large', details)
                self.assertEqual(len(w.guide.current_product.channels), FORUM33_VISIBLE)
                self.assertEqual({c.key for c in w.guide.channels},
                                 {e.channel for e in w.guide.current_product.events})
                self.assertEqual(len(w.guide.current_product.events),
                                 FORUM33_EVENTS - 3 - (5039 if saved_slot else 0))
                suffix = ' (saved)' if saved_slot else client.suffix
                self.assertEqual(w.controls[TITLE].properties['setLabel'],
                                 ('Fixture listing 1 at slot 0' + suffix,))
                if saved_slot:
                    self.assertEqual(cache.path.read_bytes(), disk_before)
                    self.action(RIGHT)
                    self.assertEqual(w.controls[TITLE].properties['setLabel'],
                                     ('Fixture listing 1 at slot 1' + client.suffix,))
                    self.action(LEFT)
                self.assertIsNone(session.guide_origin)
                self.assertEqual(w.repository.events, ())
                self.assertIsNone(w.selected_indexed_event())
                self.click(CONTENT)
                self.assertTrue(w._playback_ui.selection(rebind=False).require_source)
                self.assertNotIn(GUIDE_RECORD, w._chrome.available())
                self.assertEqual(w.guide.gap_label(w.guide.selection.channel, start + 3*SLOT), 'guide_gap_unknown')
                if phase == 0:
                    client.suffix = ' (refreshed)'
                else:
                    client.incomplete = False
                    client.suffix = ' (complete)'
                if saved_slot and phase == 0:
                    self.assertEqual(command_label(w, 'guide.info'), 'refresh')
                    self.click(DETAILS)
                else:
                    self.action(NAV_BACK)
                    refresh()
            elif phase == 2:
                self.enter('Guide')
                self.assertTrue(runtime.ready)
                self.assertFalse(runtime.preview_display)
                self.assertIsNotNone(w.selected_indexed_event())
                self.assertEqual(w.controls[TITLE].properties['setLabel'], ('Fixture listing 1 at slot 0 (complete)',))
                saved['product'], saved['events'] = w.guide.current_product, w.repository.events
                client.incomplete = True
                client.suffix = ' (later partial)'
                refresh()
            else:
                self.enter('Guide')
                self.assertIs(w.guide.current_product, saved['product'])
                self.assertIs(w.repository.events, saved['events'])
                self.assertTrue(session.guide().stale)
                self.assertIsNone(w.selected_indexed_event())
                self.click(CONTENT)
                self.assertTrue(w._playback_ui.selection(rebind=False).require_source)
                self.assertEqual(len(client.requested_windows), 13)
                return True
            phase += 1
            return False

        monitor = SimpleNamespace(abortRequested=lambda: False, waitForAbort=drive)
        with patch.object(self.adapter, 'ChannelsWindow', EntryWindow), \
                patch.object(self.adapter.xbmc, 'Monitor', return_value=monitor, create=True), \
                patch('channels_dvr.metadata_http.build_opener', return_value=Listings()), \
                patch('channels_dvr.metadata_repository.time',
                      SimpleNamespace(monotonic=client.monotonic, time=time)), \
                patch.dict(sys.modules, {'xbmcaddon': SimpleNamespace(Addon=lambda _: addon),
                                         'channels_dvr.kodi_ui': self.adapter}), \
                patch.object(sys, 'path', sys.path.copy()), \
                patch.object(sys, 'argv', ['default.py', 'Guide']):
            runpy.run_path(str(ADDON / 'default.py'), run_name='__main__')
        self.assertEqual(opened[0].native_close, 1)

    def test_small_cold_guide_report_and_export_with_progress_hidden(self):
        self._small_guide_report_entry(saved_slot=False, initial_mode='damaged')

    def test_small_saved_guide_report_preserves_prior_slot_with_progress_hidden(self):
        self._small_guide_report_entry(saved_slot=True, initial_mode='damaged')

    def test_small_clean_cold_guide_report_and_timeout_control(self):
        self._small_guide_report_entry(saved_slot=False, initial_mode='clean')

    def _small_guide_report_entry(self, *, saved_slot, initial_mode):
        from channels_dvr.guide_delivery import GuideDelivery
        from channels_dvr.guide_disk_cache import GuideDiskCache, cache_scope
        from channels_dvr.guide_fill_store import SlotFillStore
        from channels_dvr.guide_limits import SLOT
        from channels_dvr.guide_sync_report import REPORT_NAME
        from channels_dvr.metadata_models import public_channels
        from channels_dvr.sync_status import guide_line
        from test_guide_sync_report import CONFIG, SMALL_VISIBLE, VERSION, SmallGuideOpener
        from test_metadata_http import FakeClock

        now = int(time())
        start = now - now % SLOT
        clock = FakeClock()
        opener = SmallGuideOpener(clock)
        opener.mode = initial_mode
        profile = TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        profile_path = Path(profile.name)
        if saved_slot:
            cache = GuideDiskCache(profile.name)
            lineup = public_channels(opener.lineup, CONFIG.namespace).items
            scope = cache_scope(CONFIG, {'identity_verified': True, 'version': VERSION},
                                (channel.key for channel in lineup))
            store = SlotFillStore(cache, scope, 'fixture', 'standard')
            key = next(channel.key for channel in lineup if channel.number == '1')
            listing = Event('private-saved-id', key, start, start + SLOT, 'Private saved listing')
            check = lambda: None
            proof = GuideDelivery(start, start+SLOT, frozenset(c.key for c in lineup), frozenset())
            encoded = cache.encode_rows(start, start + SLOT, (listing,), now, check, delivery=(proof,))
            self.assertTrue(store.finish(store.claim(now, 0, 'fixture', check), now, 'listings', check, encoded=encoded))
            disk_before = cache.path.read_bytes()

        hidden = initial_mode == 'damaged'
        addon = SimpleNamespace(getAddonInfo=lambda key: profile.name if key == 'profile' else str(ADDON),
                               getSettingString=lambda key: CONFIG.origin if key == 'server_origin' else '',
                               getSettingBool=lambda key: key in ('development_metadata_enabled', 'dvr_allow_record_create')
                               or key == 'show_sync_progress' and not hidden)
        case = self
        opened = []
        phase = initial_mode
        deadline = monotonic() + 10
        ready_product = None
        before = 0

        class EntryWindow(self.adapter.ChannelsWindow):
            utc_now = staticmethod(lambda: start)

            def show(window):
                opened.append(window)
                case.front = 13017
                window._recording_ui._programme_profile = lambda: profile.name
                window._guide_runtime._disk_cache.tick = Mock()
                window._dashboard_ui.worker.request = case.forbidden('Dashboard transport')
                window._dvr.request_refresh = Mock()
                window._recording_ui.request = case.forbidden('recording mutation')
                window.onInit()

        def refresh(mode):
            nonlocal phase, before
            phase = opener.mode = mode
            before = len(opener.requests)
            self.settings_group('maintenance')
            self.click(self.hits('row')[('connection.refresh',)])
            self.enter('Guide')

        def drive(_wait):
            nonlocal ready_product
            self.w, = opened
            w = self.w
            session, runtime = w._live_session, w._guide_runtime
            self.assertLess(monotonic(), deadline, f'Guide phase {phase}')
            if (session is None or not session.read_details or session.loading or runtime.context
                    or runtime._request or runtime.result):
                sleep(.005)
                return False
            report = w._metadata_loader.guide_sync.text()
            self.assertEqual(w.get_setting('show_sync_progress'), not hidden)
            self.assertTrue(all(0 < size < 128 * 1024 for size in opener.bodies))
            if phase == 'damaged':
                self.assertEqual(opener.requests, [start + i * SLOT for i in range(3)])
                self.assertTrue(runtime.preview_display and runtime.ready)
                self.assertEqual(len(w.guide.current_product.channels), SMALL_VISIBLE)
                self.assertEqual({c.key for c in w.guide.channels},
                                 {e.channel for e in w.guide.current_product.events})
                self.assertEqual(session.guide().state, DataState.PARTIAL)
                self.assertIsNone(session.guide_origin)
                self.assertIsNone(w.selected_indexed_event())
                self.assertEqual(w.guide.gap_label(w.guide.selection.channel, start + 3*SLOT), 'guide_gap_unknown')
                expected = 'Private saved listing' if saved_slot else 'Private listing 1'
                self.assertEqual(w.controls[TITLE].properties['setLabel'], (expected,))
                self.click(CONTENT)
                self.assertTrue(w._playback_ui.selection(rebind=False).require_source)
                self.assertNotIn(GUIDE_RECORD, w._chrome.available())
                self.dialog.notification.assert_not_called()
                self.assertIn('completed_windows=0, requested_windows=4, delivered_windows=3', session.read_details)
                self.assertEqual(report.count('— Data rejected'), 3)
                self.assertIn('Window 4 — Skipped before request — batch deadline', report)
                self.assertIn('body read 2000 ms', report)
                self.assertIn(f'body bytes read {opener.bodies[0]}', report)
                self.assertIn('normalization', report)
                self.assertIn('invalid rows 1', report)
                self.assertIn('complete saved slots used' if saved_slot else 'no eligible saved slots', report)
                if saved_slot:
                    self.assertEqual(cache.path.read_bytes(), disk_before)
                with patch('channels_dvr.pass_ui._programme_scope') as viewer:
                    self.settings_group('connection')
                    self.click(self.hits('row')[('connection.status',)])
                    self.assertIn(report, viewer.call_args.args[2])
                self.assertFalse((profile_path / REPORT_NAME).exists())
                self.click(self.hits('row')[('connection.export_guide_sync',)])
                exported = (profile_path / REPORT_NAME).read_text(encoding='utf-8')
                self.assertEqual(exported, report + '\n')
                for secret in ('Private', 'private-', CONFIG.origin, '/devices/ANY/guide', str(start)):
                    self.assertNotIn(secret, exported)
                refresh('clean')
            elif phase == 'clean':
                self.assertEqual(opener.requests[before:], [start + i * SLOT for i in range(4)])
                self.assertTrue(runtime.ready)
                self.assertFalse(runtime.preview_display)
                self.assertEqual(len(w.guide.channels), SMALL_VISIBLE)
                self.assertEqual(session.guide().state, DataState.READY)
                self.assertIsNotNone(session.guide_origin)
                self.assertIn('completed_windows=4', session.read_details)
                self.assertIn('Window 4 — Listings received', report)
                w.guide.jump(start + SLOT)
                self.assertIsNotNone(w.selected_indexed_event())
                self.assertTrue(w._recording_ui.pane_action().enabled)
                ready_product = w.guide.current_product
                refresh('delayed')
            else:
                self.assertEqual(opener.requests[before:], [start])
                self.assertIs(w.guide.current_product, ready_product)
                self.assertTrue(session.guide().stale)
                self.assertIsNone(session.guide_origin)
                self.assertIsNone(w.selected_indexed_event())
                batch = report.split('\n\n')[2]
                self.assertIn('Window 1 — Response body read timed out', batch)
                self.assertIn('body read 6000 ms', batch)
                self.assertIn('Window 2 — Skipped after an earlier window stopped the batch', batch)
                self.assertNotIn('batch deadline', batch)
                return True
            return False

        monitor = SimpleNamespace(abortRequested=lambda: False, waitForAbort=drive)
        with patch.object(self.adapter, 'ChannelsWindow', EntryWindow), \
                patch.object(self.adapter.xbmc, 'Monitor', return_value=monitor, create=True), \
                patch('channels_dvr.metadata_http.build_opener', return_value=opener), \
                patch('channels_dvr.metadata_http.time', SimpleNamespace(monotonic=clock.monotonic)), \
                patch('channels_dvr.metadata_repository.time', SimpleNamespace(monotonic=clock.monotonic, time=time)), \
                patch('channels_dvr.sync_status.guide_line', wraps=guide_line) as notices, \
                patch.dict(sys.modules, {'xbmcaddon': SimpleNamespace(Addon=lambda _: addon),
                                         'channels_dvr.kodi_ui': self.adapter}), \
                patch.object(sys, 'path', sys.path.copy()), \
                patch.object(sys, 'argv', ['default.py', 'Guide']):
            runpy.run_path(str(ADDON / 'default.py'), run_name='__main__')
        if hidden:
            notices.assert_not_called()
        self.assertEqual(opened[0].native_close, 1)

    def test_kodi_entry_guide_response_presets_on_large_lineup(self):
        from channels_dvr.guide_response_ui import diagnostic
        from test_metadata_http import FakeResponse, status_response
        from test_metadata_repository import file_row, page

        start = 1_800_000_000
        config = DevelopmentConfig.from_address('192.0.2.10')
        setting = 'guide_response_limit'
        schema = ET.parse(ADDON / 'resources/settings.xml')
        control = schema.find(f".//category[@id='guide']//setting[@id='{setting}']")
        reset = control.findtext('default')
        self.assertEqual(reset, 'standard')
        self.assertEqual([node.text for node in control.findall('constraints/options/option')],
                         ['low', 'standard', 'large'])
        for value in (None, True, 16, '16', 'other', '', 'large '):
            self.assertEqual(response_preset(value), reset)

        def encode(obj):
            return json.dumps(obj, separators=(',', ':')).encode()

        channels = []
        guide_rows = []
        for index in range(1, 7770):
            channel_id = f'{index:05}'
            source = f'source-{index % 8}'
            station = f'station-{index}'
            name = f'Fixture channel {index}'
            channels.append(dict(id=channel_id, source_id=source, number=str(index),
                                 name=name, station_id=station))
            guide_rows.append({'Channel': dict(DeviceID=source, ChannelID=channel_id,
                                               Station=station, Name=name, Number=str(index)),
                               'Airings': [dict(ProgramID=f'programme-{index}', Title=f'Private fixture show {index}',
                                                EpisodeTitle='The next segment', SeasonNumber=2, EpisodeNumber=5,
                                                Time=start, Duration=7200, SeriesID=f'series-{index % 120}',
                                                ContentRating='TV-PG', QualityRating=3, Genres=['News', 'Local'])]})
        channels.extend(dict(row, name='Conflicting entry') for row in channels[-15:])
        inventory = encode(channels)
        description = ('A fictional broadcast follows community events and weather in the region. '
                       'Reporters revisit earlier stories and talk with people from nearby towns. ')
        payloads = []
        for repeats in (6, 10):
            for row in guide_rows:
                row['Airings'][0]['FullSummary'] = description * repeats
            payloads.append(encode(guide_rows))
        moderate, large = (len(body) for body in payloads)
        self.assertTrue(9 * MIB < moderate < 10 * MIB, moderate)
        self.assertTrue(14 * MIB < large < 15 * MIB, large)
        del guide_rows, channels

        stored = {'server_origin': config.origin, 'guide_refresh_hours': '0'}
        addon = SimpleNamespace(getAddonInfo=lambda key: self.profile.name if key == 'profile' else str(ADDON),
                               getSettingString=lambda key: stored.get(key, ''),
                               getSettingBool=lambda key: key == 'development_metadata_enabled',
                               openSettings=Mock())
        mode = 'moderate'
        requests = []

        class Listings:
            def open(self, request, *, timeout):
                target = urlsplit(request.full_url)
                if target.path == '/status':
                    return status_response(config.expected_version)
                if target.path == '/api/v1/channels':
                    return FakeResponse(inventory)
                if target.path == '/dvr/files':
                    return FakeResponse(encode(page(file_row('fixture-recording'), total=1)))
                if target.path in ('/api/v1/jobs', '/api/v1/episodes'):
                    return FakeResponse()
                if target.path != '/devices/ANY/guide':
                    raise AssertionError(target.path)
                query = parse_qs(target.query)
                requests.append((mode, int(query['time'][0]), int(query['duration'][0]), set(query)))
                if mode == 'above-max':
                    response = FakeResponse(fail_read=True)
                    response.headers['Content-Length'] = str(16 * MIB + 1)
                else:
                    body = payloads[mode == 'large']
                    response = FakeResponse(body)
                    if mode == 'moderate':
                        response.headers['Content-Length'] = str(len(body))
                return response

        case = self
        opened = []
        phase = 0

        class EntryWindow(self.adapter.ChannelsWindow):
            utc_now = staticmethod(lambda: start)

            def show(window):
                opened.append(window)
                case.front = 13017
                window._dashboard_ui.worker.request = case.forbidden('Dashboard transport')
                window._recording_ui.request = case.forbidden('recording mutation')
                window._playback_ui.request = case.forbidden('unsolicited playback')
                window.onInit()

        def settings(value):
            def save():
                if value is None:
                    stored.pop(setting, None)
                else:
                    stored[setting] = value
            addon.openSettings.side_effect = save
            self.enter('Settings')
            self.click(self.hits('row')[('settings.preferences',)])

        def diagnostics():
            self.settings_group('maintenance')
            self.click(self.hits('row')[('connection.diagnostics',)])
            _, detail = self.dialog.textviewer.call_args.args
            self.assertNotIn(config.origin, detail)
            self.assertNotIn('Private fixture show', detail)
            self.assertNotIn('station-', detail)
            self.enter('Guide')
            return detail

        def drive(_wait):
            nonlocal phase, mode
            self.w, = opened
            w = self.w
            runtime = w._guide_runtime
            session = w._live_session
            self.assertLess(monotonic(), deadline, f'Guide phase {phase} did not complete')
            if session is None or session.loading or runtime._request or runtime.context:
                sleep(.005)
                return False
            if phase == 0:
                if not runtime.ready:
                    sleep(.005)
                    return False
                self.assertEqual(len(w.repository.channels), 7754)
                self.assertEqual(len(w.repository.events), 7754)
                self.assertIn('completed_windows=4', session.read_details)
                self.assertIn('quarantined_channels=15', session.read_details)
                self.assertIn('Standard (12 MiB)', diagnostics())
                initial = w.guide.selection.channel
                self.action(DOWN)
                self.assertNotEqual(w.guide.selection.channel, initial)
                settings('low')
            elif phase == 1:
                self.assertFalse(runtime.ready)
                self.assertTrue(session.guide().stale)
                self.assertEqual(len(w.repository.events), 7754)
                self.assertIsNone(w.selected_indexed_event())
                detail = diagnostics()
                self.assertIn('Low memory (4 MiB)', detail)
                self.assertIn(f'The DVR reported {moderate:,} bytes', detail)
                self.assertIn('guide_window: response_too_large (HTTP 200)', detail)
                self.assertNotIn('events: malformed', detail)
                self.assertIn('completed_windows=0', detail)
                self.assertIn('Choose Standard', w.controls[114].properties['setLabel'][0])
                initial = w.guide.selection.channel
                self.action(DOWN)
                self.assertNotEqual(w.guide.selection.channel, initial)
                mode = 'large'
                settings(None)
            elif phase == 2:
                detail = diagnostics()
                self.assertIn('Standard (12 MiB)', detail)
                self.assertIn('more than 12 MiB', detail)
                self.assertNotIn('reported', detail.split('Guide response too large', 1)[1].split('\n', 1)[0])
                self.assertEqual(len(w.repository.events), 7754)
                self.assertEqual(session.recordings().state, DataState.READY)
                with patch('channels_dvr.pass_ui._programme_scope') as viewer:
                    self.settings_group('connection')
                    self.click(self.hits('row')[('connection.status',)])
                    status = viewer.call_args.args[2]
                    self.assertIn('Standard (12 MiB)', status)
                    self.assertIn('more than 12 MiB', status)
                settings('large')
                updating = diagnostic(w)
                self.assertIn('Guide response limit · Large lineup (16 MiB)', updating)
                self.assertIn('Last rejected Guide read · Guide response too large for Standard (12 MiB)', updating)
                self.assertIn('more than 12 MiB', updating)
            elif phase == 3:
                self.assertTrue(runtime.ready)
                self.assertIsNone(runtime.guide_size)
                self.assertIn('completed_windows=4', session.read_details)
                detail = diagnostics()
                self.assertIn('Large lineup (16 MiB)', detail)
                self.assertNotIn('response_too_large', detail)
                before = w.guide.bookmark()
                self.action(RIGHT)
                self.assertNotEqual(w.guide.bookmark(), before)
                mode = 'above-max'
                w._refresh_live()
            else:
                detail = diagnostics()
                self.assertIn('16,777,217 bytes', detail)
                self.assertIn('This is the maximum', detail)
                self.assertNotIn('Choose Large lineup', detail)
                return True
            phase += 1
            return False

        deadline = monotonic() + 25
        monitor = SimpleNamespace(abortRequested=lambda: False, waitForAbort=drive)
        with patch.object(self.adapter, 'ChannelsWindow', EntryWindow), \
                patch.object(self.adapter.xbmc, 'Monitor', return_value=monitor, create=True), \
                patch('channels_dvr.metadata_http.build_opener', return_value=Listings()), \
                patch.dict(sys.modules, {'xbmcaddon': SimpleNamespace(Addon=lambda _: addon),
                                         'channels_dvr.kodi_ui': self.adapter}), \
                patch.object(sys, 'path', sys.path.copy()), \
                patch.object(sys, 'argv', ['default.py', 'Guide']):
            runpy.run_path(str(ADDON / 'default.py'), run_name='__main__')
        self.assertEqual(opened[0].native_close, 1)
        self.assertEqual([duration for _, _, duration, _ in requests], [1800] * 11)
        self.assertTrue(all(keys == {'time', 'duration', 'raw'} for _, _, _, keys in requests))

    def pending_hub_startup(self, preference, *, explicit=None, saved=None, enabled=True, profile=None):
        config = DevelopmentConfig.from_address('192.0.2.10')
        now = 3600
        key = ChannelKey(config.namespace, 'device', '1')
        record = Recording('record', 'Episode', 'Show', 2, 1, False, 1000, 1800,
                           namespace=config.namespace, provenance='dvr', show_id='show')
        prefs = {'server_origin': config.origin, 'hub_startup_view': preference}
        worker = Mock()

        def configure(w):
            w._addon.getSettingString = lambda name: prefs.get(name, '')
            w._addon.getSettingBool = lambda name: name == 'development_metadata_enabled' and enabled
            w._hub_session._worker = worker
            w._recording_ui._programme_profile = lambda: str(self.profile.name if profile is None else profile)
            w.utc_now = lambda: now + 60
            w._dvr.poll = Mock(return_value=False)
            w._dashboard_ui.poll = Mock(return_value=False)
            w._dashboard_ui.worker.request = self.forbidden('Dashboard transport in startup fake')
            w._set_search_query = self.forbidden('startup search')

            def activate(value):
                w._hub_session.source_changed()
                w._development_config = value
                w._live_session = LiveDataSession(value.namespace, value.expected_version, clock=lambda: now + 60)
                w.repository = w._live_session.repository
                w._live_session.begin(1, now, guide_windows=1)
                w.library = LibraryBrowser((), strings=w.strings)
                w._reset_dvr()
                w._reset_search()

            w._activate = activate
            w._request_live = Mock()  # the accepted result below replaces transport

        w = self.window(start=explicit, configure=configure)
        worker.take.side_effect = lambda: (w._hub_session._store,
                                           BookmarkReadState.MISSING if saved is None else saved)
        patch_ready = patch.object(type(w._guide_runtime), 'ready', property(lambda runtime: runtime.window is w))
        patch_ready.start()
        self.addCleanup(patch_ready.stop)

        def publish(*, failure=False, prime_library=True, additional_recordings=(), channels=None,
                    jobs=MetadataBatch((), DataState.EMPTY)):
            session = w._live_session
            stations = channels if channels is not None else (Channel(key, '1', 'Station', ('Favorites',)),)
            snapshot = None if failure else DevelopmentSnapshot(config.namespace, config.expected_version, now,
                (now, now + 1800), MetadataBatch(stations, DataState.READY),
                MetadataBatch((Event('event', key, now, now + 600, 'Programme'),), DataState.READY),
                MetadataBatch((*additional_recordings, record), DataState.READY), jobs)
            self.assertTrue(session.apply(LoadResult(session._generation, now, 1, snapshot, None)))
            w.guide = GuideController(w.repository, strings=w.strings)
            if prime_library:
                w.library.update(w.repository.recordings)

        return w, worker, prefs, config, publish

    def test_startup_shows_guide_shell_immediately_but_does_not_admit_data_early(self):
        for pref, destination in (('Dashboard', 'Dashboard'), ('Guide', 'Guide'), ('Recordings', 'Recordings'),
                                  ('DVR', 'DVR'), ('Search', 'Dashboard'), ('bad', 'Dashboard')):
            with self.subTest(pref=pref):
                w, worker, _, _, publish = self.pending_hub_startup(pref)
                self.assertEqual(w.view, 'Guide' if pref == 'Guide' else 'Dashboard')
                self.assertFalse(w._live_session.guide().can_browse)
                worker.bind.assert_not_called()
                publish()
                w.process_pending()
                self.assertEqual(w.view, destination)
                worker.submit.assert_not_called()
                w._playback_ui.request.assert_not_called()
                w._recording_ui.request.assert_not_called()
                w._request_live.assert_called_once()

    def test_recent_search_restore_is_passive_and_recall_requires_input_submission(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        saved = HubBookmarks(scope, recent_terms=('Episode', 'Older phrase'), last_view='Guide')
        w, worker, _, _, publish = self.pending_hub_startup('Last', saved=saved)
        # The bookmark flow is independent of the recording index worker.
        # Keep that worker from writing to the disposable profile after cleanup.
        w._search_ui.record_index.factory = Mock(return_value=Mock(running=False))
        publish()
        w.process_pending()
        self.assertEqual((w.view, w.search_query, w.search_selection), ('Guide', '', None))
        worker.submit.assert_not_called()

        w._set_search_query = partial(self.adapter.ChannelsWindow._set_search_query, w)
        execute_command(w, self.gui, 'view.search')
        execute_command(w, self.gui, 'search.tab.recordings')
        self.assertEqual((w.view, w.search_query, w._search_ui.category), ('Search', '', SearchCategory.RECORDINGS))
        worker.submit.assert_not_called()
        prefix = w.t('recordings_recent') + ': '
        self.dialog.select.side_effect = lambda _, labels: labels.index(prefix + 'Older phrase')
        self.dialog.input.return_value = ''
        execute_command(w, self.gui, 'search.query')
        self.assertEqual(self.dialog.input.call_args.kwargs['defaultt'], 'Older phrase')
        self.assertEqual(w.search_query, '')
        worker.submit.assert_not_called()

        self.dialog.input.return_value = 'Older phrase'
        execute_command(w, self.gui, 'search.query')
        self.assertEqual((w.search_query, w._search_ui.category), ('Older phrase', SearchCategory.RECORDINGS))
        worker.submit.assert_called_once_with(w._hub_session._store,
                                             replace(saved, recent_terms=('Older phrase', 'Episode')))

        self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('search_enter'))
        self.dialog.input.return_value = 'Episode two'
        execute_command(w, self.gui, 'search.query')
        self.assertEqual(worker.submit.call_args.args[1],
                         replace(saved, recent_terms=('Episode two', 'Older phrase', 'Episode')))
        worker.submit.reset_mock()
        for invalid in ('', 'x' * 129, 'https://example.invalid/media'):
            self.dialog.input.return_value = invalid
            execute_command(w, self.gui, 'search.query')
        worker.submit.assert_not_called()

    def test_recent_search_choices_are_fenced_by_current_source_and_modal_receipt(self):
        a = DevelopmentConfig.from_address('192.0.2.10')
        b = DevelopmentConfig.from_address('192.0.2.11')
        saved_a = HubBookmarks(BookmarkScope.from_config(a), recent_terms=('Only A',))
        saved_b = HubBookmarks(BookmarkScope.from_config(b), recent_terms=('Only B',))
        w, worker, prefs, _, publish = self.pending_hub_startup('Dashboard', explicit='Search', saved=saved_a)
        publish()
        w.process_pending()
        token, _ = w._hub_session.recent_search()
        self.assertIsNotNone(token)
        prefix = w.t('recordings_recent') + ': '

        def select_after_source_changes(_, labels):
            self.assertNotIn(prefix + 'Only B', labels)
            prefs['server_origin'] = b.origin  # Even before the layout or session is replaced.
            return labels.index(prefix + 'Only A')

        self.dialog.select.side_effect = select_after_source_changes
        execute_command(w, self.gui, 'search.query')
        self.dialog.input.assert_not_called()
        self.assertEqual((w.view, w.search_query), ('Search', ''))
        self.assertEqual(w._hub_session.recent_search(), (None, ()))
        worker.submit.assert_not_called()

        w._activate(b)
        worker.take.side_effect = lambda: (w._hub_session._store, saved_b)
        publish()
        w.process_pending()
        self.dialog.select.side_effect = None
        self.dialog.select.return_value = -1
        execute_command(w, self.gui, 'search.query')
        labels = self.dialog.select.call_args.args[1]
        self.assertIn(prefix + 'Only B', labels)
        self.assertNotIn(prefix + 'Only A', labels)
        w._hub_session.remember_search_term(token, 'Stale A submission')
        self.assertEqual(w._hub_session.recent_search()[1], ('Only B',))
        worker.submit.assert_not_called()

        def submit_after_keyboard_source_change(*args, **kwargs):
            prefs['server_origin'] = a.origin
            return 'Rejected after editing'

        self.dialog.select.return_value = 0
        self.dialog.input.side_effect = submit_after_keyboard_source_change
        execute_command(w, self.gui, 'search.query')
        self.assertEqual(w.search_query, '')
        worker.submit.assert_not_called()

    def test_recent_search_merges_explicit_input_while_profile_read_is_pending(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        saved = HubBookmarks(scope, recent_terms=('Older phrase', 'Another phrase'))
        w, worker, _, _, publish = self.pending_hub_startup('Dashboard', explicit='Search', saved=saved)
        w._set_search_query = partial(self.adapter.ChannelsWindow._set_search_query, w)
        worker.take.side_effect = lambda: None
        publish()
        w.process_pending()
        self.dialog.select.return_value = 0
        self.dialog.input.return_value = 'New term'
        execute_command(w, self.gui, 'search.query')
        self.assertEqual(w.search_query, 'New term')
        worker.submit.assert_not_called()
        worker.take.side_effect = lambda: (w._hub_session._store, saved)
        w.process_pending()
        worker.submit.assert_called_once_with(w._hub_session._store,
            replace(saved, recent_terms=('New term', 'Older phrase', 'Another phrase')))
        self.assertEqual((w.view, w.search_query), ('Search', 'New term'))

    def test_failed_search_save_cannot_replay_on_navigation_after_profile_recovery(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        initial = HubBookmarks(scope, recent_terms=('Initial history',))
        recovered = HubBookmarks(scope, recent_terms=('Recovered history',), last_view='DVR')
        with TemporaryDirectory() as root:
            profile = Path(root) / 'profile'
            path = profile / 'hub-bookmarks' / (scope.server_key + '.json')
            path.parent.mkdir(parents=True)
            path.write_bytes(encode_bookmarks(initial))
            w, _, prefs, config, publish = self.pending_hub_startup('Dashboard', explicit='Search', profile=profile)
            w._hub_session._worker = worker = BookmarkWorker()
            w._set_search_query = partial(self.adapter.ChannelsWindow._set_search_query, w)

            def finish_read():
                w.process_pending()
                with worker._condition:
                    self.assertTrue(worker._condition.wait_for(
                        lambda: worker._loaded is not None or w._hub_session._loaded, timeout=2))
                w.process_pending()

            try:
                publish()
                finish_read()
                self.assertEqual(w._hub_session.recent_search()[1], initial.recent_terms)
                with patch.object(BookmarkStore, 'save', autospec=True, side_effect=BookmarkStore.save) as save:
                    unavailable = profile.rename(Path(root) / 'unavailable')
                    self.dialog.select.return_value = 0
                    self.dialog.input.return_value = 'Unsaved term'
                    execute_command(w, self.gui, 'search.query')
                    self.assertEqual(w.search_query, 'Unsaved term')
                    with worker._condition:
                        self.assertTrue(worker._condition.wait_for(
                            lambda: worker._fence is not None and worker._fence.failed, timeout=2))
                    self.assertEqual(save.call_count, 1)

                    unavailable.rename(profile)
                    recovered_bytes = encode_bookmarks(recovered)
                    path.write_bytes(recovered_bytes)
                    w.onClick(201)
                    w.process_pending()
                    self.assertEqual(w.view, 'Guide')
                    self.assertEqual(path.read_bytes(), recovered_bytes)
                    self.assertEqual(save.call_count, 1)

                    # A passive drop and readmission of the same incarnation
                    # may reread the recovered history, but must not enable saves.
                    incarnation = w._live_session.incarnation
                    prefs['server_origin'] = ''
                    w.process_pending()
                    prefs['server_origin'] = config.origin
                    finish_read()
                    self.assertIs(w._live_session.incarnation, incarnation)
                    self.assertEqual(w._hub_session.recent_search()[1], recovered.recent_terms)
                    w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
                    w.process_pending()
                    self.assertEqual((w.view, w.getFocusId()), ('Guide', 201))
                    w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
                    w.process_pending()
                    self.assertEqual(w.view, 'Dashboard')
                    self.assertEqual(path.read_bytes(), recovered_bytes)
                    self.assertEqual(save.call_count, 1)

                    # A deliberate source replacement gets a new lease and a
                    # fresh read, not the failed term from the old snapshot.
                    w._activate(config)
                    self.assertIsNot(w._live_session.incarnation, incarnation)
                    publish()
                    finish_read()
                    self.assertEqual(w._hub_session.recent_search()[1], recovered.recent_terms)
                    w.onClick(202)
                    w.process_pending()
                    w.shutdown()
                    worker._thread.join(2)
                    self.assertFalse(worker._thread.is_alive())
                    self.assertEqual(save.call_count, 2)
                    self.assertEqual(decode_bookmarks(scope, path.read_bytes()),
                                     replace(recovered, last_view='Recordings'))
            finally:
                worker.close()
                if worker._thread is not None:
                    worker._thread.join(2)

    def test_no_recent_search_writes_for_disconnected_or_demo_input(self):
        w = self.w
        worker = w._hub_session._worker = Mock()
        self.enter('Search')
        self.dialog.select.return_value = 0
        self.dialog.input.return_value = 'Disconnected term'
        execute_command(w, self.gui, 'search.query')
        self.assertEqual(w.search_query, 'Disconnected term')
        self.seed()
        self.dialog.input.return_value = 'Demo term'
        execute_command(w, self.gui, 'search.query')
        self.assertEqual(w.search_query, 'Demo term')
        self.assertEqual(w._hub_session.recent_search(), (None, ()))
        worker.submit.assert_not_called()

    def test_explicit_launch_manual_route_and_failed_initial_admission_supersede_startup(self):
        w, worker, _, _, publish = self.pending_hub_startup('Guide', explicit='Dashboard')
        publish()
        w.process_pending()
        self.assertEqual(w.view, 'Dashboard')
        worker.submit.assert_not_called()
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        w, _, _, _, publish = self.pending_hub_startup('Last', saved=HubBookmarks(scope, last_view='Guide'))
        publish()
        w._guide_runtime.poll.side_effect = lambda: (w.onClick(205), False)[1]
        w.process_pending()  # user route was posted while the accepted result was polled
        self.assertEqual(w.view, 'Dashboard')
        w._guide_runtime.poll.side_effect = None
        w.process_pending()
        self.assertEqual(w.view, 'Settings')
        w, _, _, _, publish = self.pending_hub_startup('Guide')
        publish(failure=True)
        w.process_pending()
        self.assertEqual(w.view, 'Guide')
        self.assertFalse(w._live_session.guide().can_browse)
        w._live_session.begin(2, 3600, guide_windows=1)
        publish()
        w.process_pending()
        self.assertEqual(w.view, 'Guide')
        w, worker, _, _, _ = self.pending_hub_startup('Guide', enabled=False)
        self.assertEqual(w.view, 'Dashboard')
        w._request_live.assert_not_called()
        worker.bind.assert_not_called()

    def test_accepted_dashboard_arrow_travel_cancels_delayed_redirect(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        w, worker, _, _, publish = self.pending_hub_startup('Last', saved=HubBookmarks(scope, last_view='Guide'))
        self.assertEqual((w.view, w.getFocusId()), ('Dashboard', 200))
        w.onAction(SimpleNamespace(getId=lambda: RIGHT))
        w.process_pending()
        self.assertEqual((w.view, w.getFocusId()), ('Dashboard', 201))
        publish()
        w.process_pending()
        self.assertEqual((w.view, w.getFocusId()), ('Dashboard', 201))
        worker.submit.assert_not_called()

    def test_early_explicit_tabs_survive_the_read_only_for_their_incarnation(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        saved = HubBookmarks(scope, dvr_tab='scheduled', recordings_category='Recent')
        w, worker, _, config, publish = self.pending_hub_startup('Dashboard', saved=saved)
        for code in ('view.dvr', 'dvr.passes', 'view.recordings', 'recording.tab.movies'):
            self.assertTrue(execute_command(w, self.gui, code))
        worker.bind.assert_not_called()
        read_result = worker.take.side_effect
        worker.take.side_effect = lambda: None
        publish()
        w.process_pending()
        self.assertEqual((w._dvr.tab, w.library.mode), ('dvr.passes', 'Movies'))
        worker.take.side_effect = read_result
        w.process_pending()
        self.assertEqual((w._dvr.tab, w.library.mode), ('dvr.passes', 'Movies'))
        worker.submit.assert_not_called()
        old = w._live_session.incarnation
        w._activate(config)
        self.assertIsNot(w._live_session.incarnation, old)
        publish()
        w.process_pending()
        self.assertEqual((w._dvr.tab, w.library.mode), ('dvr.scheduled', 'Recent'))

    def test_guide_time_does_not_cross_a_deferred_source_switch_or_reconnect(self):
        w = self.w
        a = DevelopmentConfig.from_address('192.0.2.10')
        b = DevelopmentConfig.from_address('192.0.2.11')
        from channels_dvr.time_display import TimeDisplay
        w.time_display = TimeDisplay(mode='12h', offset='when-needed')
        prefs = {'server_origin': a.origin}
        w._addon.getSettingString = lambda name: prefs.get(name, '')
        w._addon.getSettingBool = lambda name: name == 'development_metadata_enabled'
        w.utc_now = lambda: 3660
        w._dashboard_ui.poll = Mock(return_value=False)
        loader = w._metadata_loader = Mock()
        loader.offer_retirement.return_value = object()
        loader.request.side_effect = range(1, 10)
        loader.submitted.return_value = None
        runtime = w._guide_runtime

        w._activate(a)
        w._request_live(w.utc_now())
        future = 3600 + 2 * 86400
        w._request_live(future)
        self.assertEqual(w._intended_anchor, future)
        self.assertEqual(loader.request.call_args.args, (a, future))
        loader.offer_retirement.return_value = None
        w._request_live(future + 3600)
        abandoned = runtime._request
        self.assertIsNotNone(abandoned)

        prefs['server_origin'] = b.origin
        execute_connection(w, self.gui, 'connection.refresh')
        self.assertIsNone(w._intended_anchor)
        self.assertEqual(loader.request.call_count, 2)
        self.assertIsNot(runtime._request, abandoned)
        self.assertEqual(runtime._request[1:], (b, w.utc_now(), w.utc_now(), False))
        loader.offer_retirement.return_value = object()
        self.assertTrue(runtime._change_mode())
        self.assertEqual(w.library.stamp, w.time_display.stamp)
        runtime._start_request()
        self.assertEqual(loader.request.call_args.args, (b, 3600))
        self.assertEqual(w._intended_anchor, w.utc_now())

        prefs['server_origin'] = a.origin
        w._activate(a)
        # Even a first request carrying an obsolete cursor must start the new
        # incarnation at Now, including after A had a different prior horizon.
        w._request_live(future)
        self.assertEqual(loader.request.call_args.args, (a, 3600))
        self.assertEqual(w._intended_anchor, w.utc_now())

    def test_manual_navigation_keeps_unreadable_or_unsupported_bookmark_bytes(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        other = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.11'))
        good = encode_bookmarks(HubBookmarks(scope, last_view='Guide'))
        future = json.dumps(dict(json.loads(good), version=99)).encode()
        for label, raw in (('unreadable', good), ('future', future), ('corrupt', b'{'),
                           ('wrong source', encode_bookmarks(HubBookmarks(other))), ('missing', None)):
            with self.subTest(slot=label), TemporaryDirectory() as profile:
                path = Path(profile) / 'hub-bookmarks' / (scope.server_key + '.json')
                if raw is not None:
                    path.parent.mkdir()
                    path.write_bytes(raw)
                w, worker, _, _, publish = self.pending_hub_startup('Dashboard', profile=profile)
                worker.take.side_effect = lambda: (w._hub_session._store, w._hub_session._store.read())
                worker.submit.side_effect = lambda store, snapshot: store.save(snapshot)
                publish()
                if label == 'unreadable':
                    with patch('channels_dvr.bookmark_storage.open', create=True, side_effect=PermissionError):
                        w.process_pending()
                else:
                    w.process_pending()
                worker.submit.assert_not_called()
                w.onClick(202)
                w.process_pending()
                self.assertEqual(w.view, 'Recordings')
                if raw is None:
                    worker.submit.assert_called_once()
                    self.assertEqual(decode_bookmarks(scope, path.read_bytes()).last_view, 'Recordings')
                else:
                    worker.submit.assert_not_called()
                    self.assertEqual(path.read_bytes(), raw)

    def test_last_startup_restores_only_current_source_and_safe_navigation_state(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        other = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.11'))
        model = HubBookmarks(scope, guide_group='Favorites', guide_channel=ChannelKey(scope.namespace, 'device', '1'),
                             recordings_category='Shows', recordings_filter='dvr', recordings_sort='oldest',
                             recording_selection=(scope.namespace, 'dvr', 'record'), dvr_tab='passes', last_view='Guide')
        w, worker, prefs, _, publish = self.pending_hub_startup('Last', saved=model)
        publish()
        w.process_pending()
        self.assertEqual((w.view, w.guide.group, w.guide.selection.anchor), ('Guide', 'Favorites', w.utc_now()))
        self.assertEqual(w.guide.selection.channel, model.guide_channel)
        self.assertEqual((w.library.depth, w.library.sort_order, w.library.provenance_filter), (2, 'oldest', 'dvr'))
        self.assertEqual(w.library.selected_recording().id, 'record')
        self.assertEqual(w._dvr.tab, 'dvr.passes')
        worker.submit.assert_not_called()
        w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
        w.process_pending()
        self.assertEqual((w.view, w.getFocusId()), ('Guide', 201))
        worker.submit.assert_not_called()
        w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
        w.process_pending()
        self.assertEqual(worker.submit.call_args.args[1].last_view, 'Dashboard')
        prefs['server_origin'] = '192.0.2.11'
        w.process_pending()
        worker.bind.assert_called_with(None)
        self.assertIsNone(w._hub_session._binding)
        w, worker, _, _, publish = self.pending_hub_startup('Last', saved=HubBookmarks(other, last_view='DVR'))
        publish()
        w.process_pending()
        self.assertEqual(w.view, 'Dashboard')
        worker.submit.assert_not_called()

    def test_cold_recordings_restore_resolves_exact_leaf_without_visiting_recordings(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        identity = (scope.namespace, 'dvr', 'record')
        bookmark = HubBookmarks(scope, recording_selection=identity)
        decoy = Recording('record', 'Decoy', 'A decoy show', 1, 1, False, 999, 1800,
                          namespace=scope.namespace, provenance='import', show_id='decoy')
        season_one = Recording('early', 'Earlier episode', 'Show', 1, 1, False, 995, 1800,
                               namespace=scope.namespace, provenance='dvr', show_id='show')
        show_key = ('show', scope.namespace, 'dvr', 'id', 'show')
        for explicit, view in ((None, 'Dashboard'), ('Guide', 'Guide')):
            with self.subTest(initial_view=view):
                w, worker, _, _, publish = self.pending_hub_startup('Dashboard', explicit=explicit, saved=bookmark)
                self.assertEqual(w.view, view)
                publish(prime_library=False, additional_recordings=(decoy, season_one))
                self.assertEqual(w._live_session.recordings().state, DataState.READY)
                self.assertEqual(w.library.rows(), ())
                w.process_pending()
                self.assertEqual(w.view, view)
                self.assertEqual(w.library.depth, 2)
                selected = w.library.selected_recording()
                self.assertIsNotNone(selected)
                self.assertEqual((selected.namespace, selected.provenance, selected.id), identity)
                worker.submit.assert_not_called()
                self.assertTrue(execute_command(w, self.gui, 'view.recordings'))
                w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
                w.process_pending()
                self.assertEqual((w.view, w.library.depth, w.library.selected.id),
                                 ('Recordings', 1, repr(('season', show_key, 2))))
                w.onAction(SimpleNamespace(getId=lambda: NAV_BACK))
                w.process_pending()
                self.assertEqual((w.view, w.library.depth, w.library.selected.id),
                                 ('Recordings', 0, repr(show_key)))

    def test_guide_restore_uses_last_played_full_key_when_favorite_is_lost(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        target = ChannelKey(scope.namespace, 'device', '1')
        other = ChannelKey(scope.namespace, 'another-device', '1')
        retired = ChannelKey(scope.namespace, 'retired-device', '1')
        stations = (Channel(other, '1', 'Decoy'), Channel(target, '1', 'Original'))
        for saved_key, expected in ((target, target), (retired, other)):
            with self.subTest(saved_key=saved_key):
                saved = HubBookmarks(scope, guide_group='Favorites', guide_channel=other, last_live_channel=saved_key)
                w, worker, _, _, publish = self.pending_hub_startup('Guide', saved=saved)
                publish(channels=stations)
                w.process_pending()
                self.assertEqual((w.view, w.guide.group, w.guide.selection.channel, w.guide.selection.anchor),
                                 ('Guide', 'All', expected, w.utc_now()))
                worker.submit.assert_not_called()

    def test_guide_reopen_goes_to_now_on_last_played_or_first_visible(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        first = ChannelKey(scope.namespace, 'one', 'same')
        played = ChannelKey(scope.namespace, 'two', 'same')
        for last, expected in ((None, first), (played, played)):
            with self.subTest(last=last):
                saved = HubBookmarks(scope, guide_channel=played, last_live_channel=last)
                w, _, _, _, publish = self.pending_hub_startup('Guide', saved=saved)
                publish(channels=(Channel(first,'1','First'),Channel(played,'2','Last played')))
                w.process_pending()
                self.assertEqual((expected,w.utc_now()),(w.guide.selection.channel,w.guide.selection.anchor))
                w.guide.vertical(1 if last is None else -1)
                w.guide.jump(w.utc_now()+600)
                self.assertTrue(execute_command(w,self.gui,'view.settings'))
                self.assertTrue(execute_command(w,self.gui,'view.guide'))
                self.assertEqual((expected,w.utc_now()),(w.guide.selection.channel,w.guide.selection.anchor))

    def test_left_at_current_time_edge_does_not_render_or_load(self):
        w, _, _, _, publish = self.pending_hub_startup('Guide')
        publish()
        w.process_pending()
        w._request_live.reset_mock()
        old = w.guide.bookmark()
        with patch.object(w,'render') as paint:
            w._navigate(LEFT)
            w._navigate(LEFT, defer_guide=True)
        self.assertEqual(old,w.guide.bookmark())
        paint.assert_not_called()
        w._request_live.assert_not_called()

    def test_live_bookmark_waits_for_matching_av_start(self):
        worker, player, _ = self.watch_live_fixture()
        w = self.w
        remember = Mock()
        w._hub_session.remember_live = remember
        self.dialog.yesno.return_value = True
        self.click(301)
        self.prepare_playback_result(worker)
        w.process_pending()
        self.prepare_playback_result(worker)
        w.process_pending()
        remember.assert_not_called()
        player.poll.return_value = ('av_started',)
        w.process_pending()
        w.process_pending()
        remember.assert_called_once()

    def test_guide_startup_keeps_saved_collection_when_source_filter_excludes_saved_channel(self):
        scope = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        target = ChannelKey(scope.namespace, 'device', '1')
        other = ChannelKey(scope.namespace, 'another-device', '1')
        saved = HubBookmarks(scope, guide_group='Favorites', guide_channel=target)
        w, worker, _, _, publish = self.pending_hub_startup('Guide', saved=saved)
        publish(channels=(Channel(target, '1', 'Original', ('Favorites',)), Channel(other, '1', 'Other')))
        w.guide.set_source_filter((other.namespace, other.source_id))
        w.process_pending()
        self.assertEqual((w.view, w.guide.group, w.guide.selection.anchor), ('Guide', 'Favorites', w.utc_now()))
        self.assertEqual(w.guide.channels, ())
        worker.submit.assert_not_called()

    def test_guide_ok_focuses_watch_with_legacy_preferences_and_expired_listings(self):
        self.w, _, prefs, _, publish = self.pending_hub_startup('Guide')
        w = self.w
        publish()
        w.process_pending()
        w._guide_runtime.selected = lambda event=None: event or w.guide.selected_event()
        event = w.selected_indexed_event()
        assert event is not None and event.end is not None
        w.utc_now = w._live_session._clock = lambda: event.start + 301
        self.assertLess(w.utc_now(), event.end)
        self.assertTrue(w._live_session.guide().stale)
        prefs['hub_guide_ok'] = 'live'
        w._addon.getSettingBool = Mock(wraps=w._addon.getSettingBool)
        w._show_event_details = Mock()
        w.render()
        bookmark = w.guide.bookmark()
        self.click(CONTENT)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (GUIDE_WATCH, bookmark))
        w._show_event_details.assert_not_called()
        self.dialog.select.assert_not_called()
        w._playback_ui.request.assert_not_called()
        w._recording_ui.request.assert_not_called()
        self.assertNotIn(('guide_ok_watch_live',), [c.args for c in w._addon.getSettingBool.call_args_list])

    def test_immersive_guide_back_reveals_tabs_and_guide_resumes_exact_scroll(self):
        self.seed()
        self.click(201)
        w = self.w
        self.action(PAGE_DOWN)
        self.action(RIGHT)
        saved = w.guide.bookmark()
        route, revision = w._route, w._guide_runtime.revision
        self.assertEqual((w.view, w.getFocusId()), ('Guide', CONTENT))
        self.assertFalse(set(NAV) & w._chrome.presented.keys())
        self.assertFalse(set(ACTIONS) & w._chrome.presented.keys())
        self.assertTrue(all(w.controls[i].properties['setEnabled'] == (False,) for i in (*NAV, *ACTIONS)))
        self.assertEqual(w.controls[155].properties['setPosition'], (64, GUIDE_PANEL_TOP))
        self.assertEqual(w.controls[114].properties['setLabel'], ('',))
        self.assertTrue(self.hits('cell'))
        self.action(NAV_BACK)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (201, saved))
        self.assertEqual(w.controls[155].properties['setPosition'], (64, GUIDE_PANEL_TOP + GUIDE_TAB_INSET))
        self.assertTrue(set(NAV) <= w._chrome.presented.keys())
        self.assertTrue(all(w.controls[i].properties['setEnabled'] == (True,) for i in NAV))
        self.assertEqual([w.controls[i].properties['setLabel'][0] for i in NAV],
                         ['Dashboard', 'Guide', 'Library', 'DVR', 'Search', 'Settings'])
        self.assertFalse(self.hits('cell'))
        self.click(201)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, saved))
        self.assertIs(w._route, route)
        self.assertEqual(w._guide_runtime.revision, revision)
        self.assertFalse(set(NAV) & w._chrome.presented.keys())
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertEqual((w.view, w.getFocusId()), ('Dashboard', 201))

    def test_guide_dpad_stays_in_visible_region(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        while w.guide.selection.channel != w.guide.channels[0].key:
            self.action(UP)
        self.action(RIGHT)
        saved = w.guide.bookmark()
        self.action(UP)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, saved))
        self.action(BACK)
        self.action(RIGHT)
        self.assertEqual((w.view, w.getFocusId()), ('Guide', 202))
        self.action(DOWN)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, saved))
        self.action(BACK)
        self.click(202)
        self.assertEqual(w.view, 'Recordings')
        self.click(201)
        self.assertEqual(w.guide.bookmark(), saved)
        while w.guide.selection.channel != w.guide.channels[-1].key:
            self.action(DOWN)
        bottom = w.guide.bookmark()
        self.action(DOWN)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, bottom))
        self.click(CONTENT)
        self.assertEqual(w.getFocusId(), DETAILS)
        self.action(UP)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, bottom))

    def test_expanded_pane_withdraws_the_last_rows_hits_text_and_live_tick(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        bottom = ROW_TOP + (w.guide.rows - 1) * ROW_PITCH
        grid_hits = self.hits('cell')
        covered = {key: ident for key, ident in grid_hits.items() if w.controls[ident].args[1] >= bottom}
        key, hit = next(iter(covered.items()))
        stale = w._chrome.capture(hit)
        self.click(hit)
        saved = w.guide.bookmark()
        self.assertEqual(w.getFocusId(), DETAILS)
        self.assertEqual(airing_key(w.guide.selected_event()), key)
        self.assertEqual(w.controls[155].properties['setPosition'], (64, bottom))
        self.assertEqual(w.controls[125].properties['setVisible'], (False,))
        self.assertEqual(w.controls[131].properties['setVisible'], (False,))
        self.assertEqual(w._guide_ticks[-1].properties['setVisible'], (False,))
        self.assertEqual(set(self.hits('cell')), set(grid_hits) - set(covered))
        self.assertFalse(w._chrome.click(stale, self.gui))
        self.action(NAV_BACK)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, saved))
        self.assertEqual(w.controls[155].properties['setPosition'], (64, GUIDE_PANEL_TOP))
        self.assertEqual(w.controls[125].properties['setVisible'], (True,))
        self.assertEqual(set(self.hits('cell')), set(grid_hits))
        self.assertFalse(w._chrome.click(stale, self.gui))

    def test_guide_notice_has_no_connection_age_cache_or_listing_boilerplate(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        w._addon.getSettingBool = lambda key: key in ('ShowDeveloperTools', 'show_sync_progress')
        for scenario, expected in (('healthy', ''), ('loading', 'live_loading'),
                                   ('partial', 'live_partial'), ('outage', 'live_outage')):
            with self.subTest(scenario=scenario):
                w.data_session.choose(scenario)
                w.render()
                self.assertEqual(w.controls[114].properties['setLabel'], (w.t(expected) if expected else '',))

    def test_guide_sync_notice_uses_real_counts_and_hide_leaves_errors(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        w._addon.getSettingBool = lambda key: key in ('ShowDeveloperTools', 'show_sync_progress')
        w._metadata_loader = SimpleNamespace(listing_progress=('sync_guide_count', 2, 4),
                                             close=lambda: None)
        w.data_session.choose('loading')
        w.render()
        self.assertEqual(w.controls[114].properties['setLabel'], ('Guide: 2/4 windows checked',))
        w._addon.getSettingBool = lambda key: key == 'ShowDeveloperTools'
        w.render()
        self.assertEqual(w.controls[114].properties['setLabel'], ('',))
        w.data_session.choose('outage')
        w.render()
        self.assertEqual(w.controls[114].properties['setLabel'], (w.t('live_outage'),))

    def test_recording_page_progress_preserves_browse_and_coverage_when_hidden(self):
        from channels_dvr.sync_status import status_tick
        w = self.w
        self.playback_fixture()
        w._addon.getSettingBool = lambda key: key in ('development_metadata_enabled', 'show_sync_progress')
        normal = w._live_session.recordings()
        source = SimpleNamespace(**dict(vars(normal), coverage_notice='Partial recording coverage'))
        w._live_session.recordings = lambda: source
        older = w._recording_ui.older
        older.intent, older.cancel = object(), Signal()
        older._progress = older.cancel, 100, 300
        w.render()
        row, focus = w.library.selected, w.getFocusId()
        self.assertEqual(w.controls[116].properties['setLabel'], ('Reading recordings: 100/300 checked',))
        self.assertIn('Partial recording coverage', w.controls[113].properties['setLabel'][0])
        older._progress = older.cancel, 200, 300
        w._status_tick = None
        status_tick(w)
        self.assertEqual(w.controls[116].properties['setLabel'], ('Reading recordings: 200/300 checked',))
        self.assertIs(w.library.selected, row)
        self.assertEqual(w.getFocusId(), focus)
        w._addon.getSettingBool = lambda key: key == 'development_metadata_enabled'
        w.render()
        self.assertEqual(w.controls[116].properties['setLabel'], ('',))
        self.assertIn('Partial recording coverage', w.controls[113].properties['setLabel'][0])

    def test_guide_typed_info_is_the_only_programme_details_button(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        event = w.guide.selected_event()
        with patch.object(self.adapter, 'show_event_details') as details:
            self.click(CONTENT)
            self.assertEqual(w.getFocusId(), DETAILS)
            for ident, label in ((GUIDE_OTHER_TIMES, 'Other Times'), (DETAILS, 'Other Info'), (GUIDE_MORE, '…')):
                self.assertEqual(w.controls[ident].properties['setLabel'], (label,))
            for ident in (GUIDE_WATCH, GUIDE_RECORD, GUIDE_LIBRARY):
                self.assertEqual(w.controls[ident].properties['setVisible'], (False,))
            details.assert_not_called()
            self.click(DETAILS)
            details.assert_called_once()
            self.assertIs(details.call_args.args[1], event)
            self.assertIs(details.call_args.kwargs['native'], True)

    def test_guide_burst_moves_in_order_and_paints_once(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        with patch.object(w, 'render', wraps=w.render) as render, \
                patch.object(w.guide, 'vertical', wraps=w.guide.vertical) as move:
            for action in (DOWN, DOWN, UP, DOWN):
                self.post_action(action)
            w.process_pending()
            self.assertEqual([call.args for call in move.call_args_list], [(1,), (1,), (-1,), (1,)])
            render.assert_called_once_with()
            self.assertEqual(w.guide.selection.channel, w.guide.channels[2].key)
            self.action(DOWN)
            self.assertEqual(w.guide.selection.channel, w.guide.channels[3].key)
            self.assertEqual(render.call_count, 2)

    def test_guide_burst_stops_at_focus_boundary_and_back_discards_queued_moves(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        self.action(DOWN)
        for action in (UP, UP, RIGHT, RIGHT):
            self.post_action(action)
        w.process_pending()
        self.assertEqual((w.guide.selection.channel, w.getFocusId()), (w.guide.channels[0].key, CONTENT))
        self.action(BACK)
        self.action(RIGHT)  # A fresh press on the nav still has ordinary behavior.
        self.assertEqual(w.getFocusId(), 202)
        self.action(DOWN)
        saved = w.guide.bookmark()
        for _ in range(60):
            self.post_action(DOWN)
        self.post_action(NAV_BACK)
        self.post_action(RIGHT)
        w.process_pending()
        self.assertEqual((w.view, w.getFocusId(), w.guide.bookmark()), ('Guide', 201, saved))
        w.process_pending()
        self.assertEqual((w.view, w.getFocusId()), ('Guide', 201))

    def test_guide_direction_cannot_replay_after_leaving_and_returning_to_grid_focus(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        before = w.guide.bookmark()
        self.post_action(DOWN)
        # Native focus notices can arrive between owner polls.
        w.focus_id = DETAILS
        w.onFocus(DETAILS)
        w.focus_id = CONTENT
        w.onFocus(CONTENT)
        w.process_pending()
        self.assertEqual(w.guide.bookmark(), before)
        self.action(DOWN)
        self.assertNotEqual(w.guide.bookmark(), before)

    def test_guide_flushes_before_select_and_click_checks_the_captured_hit(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        self.post_action(DOWN)
        self.post_action(DOWN)
        w.onClick(CONTENT)  # Select was captured against the old published selection.
        w.process_pending()
        self.assertEqual((w.guide.selection.channel, w.getFocusId()), (w.guide.channels[2].key, CONTENT))
        self.click(CONTENT)
        self.assertEqual(w.getFocusId(), DETAILS)
        self.action(BACK)

        target, hit = next((target, ident) for target, ident in self.hits('cell').items()
                           if target[0] == w.guide.channels[3].key and target[1] is not None)
        self.post_action(UP)
        self.click(hit)
        self.assertEqual((w.guide.selection.channel, w.guide.selection.event_id, w.guide.selection.event_start), target)
        self.assertEqual(w.getFocusId(), DETAILS)
        w._playback_ui.request.assert_not_called()
        w._recording_ui.request.assert_not_called()

    def test_guide_preview_waits_for_last_move_and_never_publishes_intermediate_art(self):
        repo = self.seed()
        w = self.w
        repo.now = repo.horizon[0] + 900
        repo.events = tuple(replace(event, description='Synopsis for ' + event.title, content_rating='TV-PG')
                            for event in repo.events)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.guide = GuideController(repo, strings=w.strings)
        art = w._artwork_ui = ArtworkUI(w)
        inventory = ArtBuilder()
        for index, channel in enumerate(repo.channels):
            inventory.add(channel_key(channel.key), f'/logo-{index}')
        for index, event in enumerate(repo.events):
            inventory.add(event_key(event), f'/poster-{index}')
        binding = object(), inventory.freeze(), SimpleNamespace(origin='http://192.0.2.10:8089'), 'Guide'
        art._source = lambda: binding if w.view == 'Guide' else None
        self.enter('Guide')
        initial = w.guide.selected_event()
        poster, logo = art._preview, art._images[0]
        self.assertEqual(w.controls[DESCRIPTION].properties['setText'], (initial.description,))
        self.assertTrue(poster.properties['setImage'][0])
        self.assertEqual(logo.properties['setVisible'], (True,))
        clock = w._guide_input.clock = Mock(return_value=10.0)
        w._dispatcher._clock = clock
        match = w._guide_input.match = Mock()
        match.poll.return_value = 'local_match_movie'
        w._guide_input.match_enabled = True
        w.process_pending()
        self.assertEqual(w.controls[LOCAL_MATCH].properties['setVisible'], (True,))
        self.assertTrue(w.controls[LOCAL_MATCH].properties['setImage'][0].endswith('library-match.png'))
        match.reset_mock()

        title = w.controls[TITLE]
        write_title = title.setLabel

        def check_withdrawal(value):
            self.assertEqual(w.controls[DESCRIPTION].properties['setText'], ('',))
            self.assertEqual(w.controls[LOCAL_MATCH].properties['setVisible'], (False,))
            self.assertEqual(poster.properties['setVisible'], (False,))
            write_title(value)

        with patch.object(title, 'setLabel', side_effect=check_withdrawal):
            self.post_action(DOWN)
            self.post_action(DOWN)
            w.process_pending()
            self.assertEqual(title.properties['setLabel'], (w.guide.selected_event().title,))
            clock.return_value = 10.15
            self.action(DOWN)
        final = w.guide.selected_event()
        self.assertIsNot(final, initial)
        self.assertEqual(title.properties['setLabel'], (final.title,))
        self.assertEqual(logo.properties['setVisible'], (True,))
        self.assertEqual(w.controls[RATINGS].properties['setLabel'], ('',))
        self.assertEqual(poster.properties['setImage'], ('',))
        self.assertTrue(art.ready(event_key(final)))  # An explicit Details request can use current art.
        clock.return_value = 10.34
        w.process_pending()
        match.poll.assert_not_called()
        self.assertEqual(w.controls[DESCRIPTION].properties['setVisible'], (False,))
        clock.return_value = 10.36
        with patch.object(w, 'render', wraps=w.render) as render:
            w.process_pending()
            render.assert_not_called()
        self.assertEqual(w.controls[DESCRIPTION].properties['setText'], (final.description,))
        self.assertEqual(w.controls[RATINGS].properties['setLabel'], ('TV-PG',))
        self.assertEqual(poster.properties['setImage'], (f'http://192.0.2.10:8089/poster-{repo.events.index(final)}',))
        match.poll.assert_called_once_with(final, quiet_elapsed=True)

        match.reset_mock()
        self.action(DOWN)
        self.action(BACK)
        self.action(BACK)
        clock.return_value = 11.0
        w.process_pending()
        self.assertEqual(w.view, 'Dashboard')
        self.assertEqual(poster.properties['setVisible'], (False,))
        match.poll.assert_not_called()

    def test_guide_page_keys_move_rows_and_action_back_preserves_the_listing(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        first = w.guide.bookmark()
        anchor = w.guide.selection.anchor
        self.action(PAGE_DOWN)
        self.assertEqual(w.guide.selection.channel, w.guide.channels[w.guide.rows].key)
        self.assertEqual(w.guide.selection.anchor, anchor)
        self.assertEqual(w.getFocusId(), CONTENT)
        self.action(PAGE_UP)
        self.assertEqual(w.guide.bookmark(), first)
        self.action(RIGHT)
        self.action(DOWN)
        saved = w.guide.bookmark()
        self.click(CONTENT)
        self.assertEqual(w.getFocusId(), DETAILS)
        self.action(RIGHT)
        self.assertEqual(w.getFocusId(), 304)
        self.action(PAGE_DOWN)
        self.assertEqual(w.guide.bookmark(), saved)
        self.action(BACK)
        self.assertEqual((w.view, w.getFocusId(), w.guide.bookmark()), ('Guide', CONTENT, saved))
        self.click(CONTENT)
        self.action(NAV_BACK)
        self.assertEqual((w.view, w.getFocusId(), w.guide.bookmark()), ('Guide', CONTENT, saved))
        self.action(BACK)
        self.action(BACK)
        self.assertEqual((w.view, w.getFocusId()), ('Dashboard', 201))
        self.click(201)
        self.assertEqual((w.view, w.getFocusId(), w.guide.bookmark()), ('Guide', CONTENT, saved))
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertEqual((w.view, w.getFocusId()), ('Dashboard', 201))

    def test_guide_more_jumps_to_top_tabs_from_bottom_without_resetting_selection(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        while w.guide.selection.channel != w.guide.channels[-1].key:
            self.action(DOWN)
        self.action(RIGHT)
        saved = w.guide.bookmark()
        self.click(CONTENT)
        self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('guide_top_navigation'))
        self.action(CONTEXT)
        self.assertEqual(w.getFocusId(), 201)
        self.assertEqual(w.guide.bookmark(), saved)
        self.action(DOWN)
        self.assertEqual(w.getFocusId(), CONTENT)
        self.assertEqual(w.guide.bookmark(), saved)
        self.action(CONTEXT)
        self.action(RIGHT)
        self.click(202)
        self.assertEqual(w.view, 'Recordings')
        self.click(201)
        self.assertEqual(w.guide.bookmark(), saved)
        w._playback_ui.request.assert_not_called()

    def test_guide_group_day_now_controls_and_primary_bookmark(self):
        repo = self.seed()
        self.enter('Guide')
        w = self.w
        self.click(CONTENT)
        def choose(heading, labels, **kwargs):
            if heading == w.t('more'):
                return labels.index(w.t(choice))
            return 1 if heading == w.t('collection') else 0

        self.dialog.select.side_effect = choose
        choice = 'collection'
        self.click(GUIDE_MORE)
        self.assertEqual(w.guide.group, 'Favorites')

        days = day_choices(*repo.horizon)
        choice = 'date_time'
        self.click(GUIDE_MORE)
        self.assertEqual(w.guide.selection.anchor, days[0][2][0])
        self.assertEqual(w.controls[NOW].properties['setVisible'], (False,))
        self.assertEqual(w.getFocusId(), GUIDE_MORE)
        choice = 'now'
        self.click(GUIDE_MORE)
        self.assertEqual(w.guide.selection.anchor, repo.now)
        self.assertEqual(w.controls[NOW].properties['setPosition'],
                         (timeline_x(repo.now, w.guide.viewport, w.guide.span), ROW_TOP - 6))
        self.assertEqual(w.controls[NOW].properties['setVisible'], (True,))
        self.assertEqual(w.getFocusId(), GUIDE_MORE)
        self.action(UP)  # rail to content
        self.action(RIGHT)
        saved = w.guide.bookmark()
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertEqual(w.controls[TITLE].properties['setVisible'], (False,))
        self.assertEqual(w.controls[NOW].properties['setVisible'], (False,))
        self.enter('Guide')
        self.assertEqual(w.guide.bookmark(), saved)
        w._metadata_loader.request.assert_not_called()
        w._playback_ui.request.assert_not_called()

    def source_filter_window(self, prefs, *, group_numbers=False):
        config = DevelopmentConfig.from_address(prefs['server_origin'])
        start = 1_800_000_000

        def configure(w):
            w._addon.getSettingString = lambda key: prefs.get(key, '')
            w._addon.getSettingBool = lambda key: key == 'development_metadata_enabled' or prefs.get(key, False)
            w.utc_now = lambda: start + 60
            w._hub_session.poll = Mock(return_value=False)
            w._dashboard_ui.worker.request = self.forbidden('Dashboard transport')
            w._request_live = Mock()  # Publish catalog reads through the runtime below.

            def save(key, value):
                self.assertEqual(key, GUIDE_SOURCE)
                prefs[key] = value
                return True

            def activate(value):
                w._development_config = value
                w._live_session = LiveDataSession(value.namespace, value.expected_version, clock=w.utc_now)
                w.repository = w._live_session.repository

            w._addon.setSettingString.side_effect = save
            w._activate = activate

        w = self.window('Guide', configure=configure)
        runtime, session, loader = w._guide_runtime, w._live_session, w._metadata_loader
        loader.owns_result = Mock(return_value=True)
        loader.offer_retirement = Mock(return_value=object())
        loader.replace_display = Mock(return_value=object())
        loader.commit_retirement = Mock()

        def publish(channels, *, source_ids=None, channel_state=None, event_state=DataState.READY,
                    event_batch=None, delivery=()):
            generation = (session._generation or 0) + 1
            ticket = object()
            session.begin(generation, start, guide_windows=4, index_ticket=ticket)
            receipt = MetadataSubmission(generation, generation, session.incarnation, ticket, 0)
            snapshot = source = product = None
            if channels is not None:
                state = channel_state or (DataState.READY if channels else DataState.EMPTY)
                if event_batch is None:
                    events = tuple(Event('airing', c.key, start, start + 7200, c.name) for c in channels
                                   if event_state == DataState.READY)
                    event_batch = MetadataBatch(events, event_state if channels else DataState.EMPTY)
                horizon = (start, start + 7200)
                snapshot = DevelopmentSnapshot(config.namespace, config.expected_version, start + 60, horizon,
                    MetadataBatch(channels, state), event_batch,
                    MetadataBatch((), DataState.EMPTY), MetadataBatch((), DataState.EMPTY),
                    channel_source_ids=source_ids, guide_delivery=delivery)
                if (state in (DataState.READY, DataState.EMPTY)
                        and event_batch.state in (DataState.READY, DataState.EMPTY)):
                    source = IndexInput(event_batch.items, channels, config.namespace, config.expected_version, horizon,
                                        snapshot.fetched_at, generation, ticket, session.incarnation, generation,
                                        delivery=delivery, group_numbers=group_numbers)
                    product = build_index(source)
            runtime.context = runtime._context(receipt)
            runtime.result = IndexedLoadResult(generation, start, 4, snapshot, None, work_generation=generation,
                                               receipt=receipt, index_source=source, index_product=product)
            self.assertTrue(runtime._consume())  # Accept metadata first.
            self.assertTrue(runtime._consume())  # Adopt the product or retain the old grid.
            w.render()

        stations = tuple(Channel(ChannelKey(config.namespace, ident, '1'), '1', name, ('Visible', 'Favorites'),
                                 'Xfinity 98335') for ident, name in (('lineup-a', 'First'), ('lineup-b', 'Second')))
        return w, publish, stations

    def incomplete_watch_fixture(self, *, developer=False):
        prefs = {'server_origin': '192.0.2.10', 'ShowDeveloperTools': developer,
                 'dvr_allow_record_create': True, 'dvr_allow_pass_create': True}
        self.w, publish, stations = self.source_filter_window(prefs, group_numbers=True)
        w = self.w
        publish(stations)
        publish(stations, event_state=DataState.PARTIAL)
        runtime = w._guide_runtime
        self.assertFalse(runtime.ready)
        runtime._disk_cache.cancel = Mock()
        self.assertIsNone(w.selected_indexed_event())
        self.assertIsNone(w._recording_ui.preview._selection())
        self.assertIsNone(w._series_selection())
        worker = Mock(submit=Mock(return_value=True), poll=Mock(return_value=None))
        sent = []

        def handoff(descriptor, *, admit, windowed):
            self.assertTrue(admit())
            self.assertFalse(admit())
            sent.append(descriptor)
            return True

        player = Mock(handoff=Mock(side_effect=handoff), poll=Mock(return_value=()))
        w._playback_ui = PlaybackUI(w, worker_factory=lambda binding: worker,
                                   player_factory=lambda assert_owner: player, clock=lambda: 10.0)
        w._chrome.show_guide_region('pane', GUIDE_WATCH)
        self.assertNotIn(GUIDE_RECORD, w._chrome.available())
        self.assertEqual(w._chrome.capture(GUIDE_WATCH).command, 'playback.play')
        worker.submit.assert_not_called()
        return prefs, stations, worker, sent

    def test_incomplete_guide_watch_explicit_source_and_two_reads_with_review(self):
        _, stations, worker, sent = self.incomplete_watch_fixture(developer=True)
        w = self.w
        runtime = w._guide_runtime
        self.dialog.select.return_value = 0
        self.click(GUIDE_WATCH)
        worker.submit.assert_not_called()
        self.assertEqual(self.dialog.select.call_args.kwargs['preselect'], 0)
        self.dialog.select.return_value = 2
        self.dialog.yesno.return_value = True
        self.click(GUIDE_WATCH)
        runtime._disk_cache.cancel.assert_called()
        scope = LiveProviderScope(w._development_config.expected_version, stations[1].key.source_id)
        first = self.prepare_playback_result(worker, source_pinned=True, live_scope=scope)
        self.assertEqual(first.selection.identity, stations[1].key)
        self.assertEqual(first.selection.title, '1 Second')
        self.assertEqual(first.selection.expected_live_group, frozenset(c.key for c in stations))
        self.assertTrue(first.selection.require_source)
        w.process_pending()
        self.dialog.yesno.assert_called_once()
        self.assertEqual(self.dialog.yesno.call_args.kwargs['defaultbutton'], self.gui.DLG_YESNO_NO_BTN)
        self.assertEqual(worker.submit.call_count, 2)
        second = self.prepare_playback_result(worker, source_pinned=True, live_scope=scope)
        self.assertNotEqual(first.attempt, second.attempt)
        self.assertEqual(sent, [])
        w.process_pending()
        w.process_pending()
        self.assertEqual(sent, [second])
        self.assertIsNone(w.selected_indexed_event())

    def test_incomplete_guide_watch_revokes_source_choice_on_changed_scope(self):
        for change in ('connection', 'source', 'row', 'stale', 'raw', 'foreground'):
            with self.subTest(change=change):
                self.front = 10000
                prefs, stations, worker, sent = self.incomplete_watch_fixture()
                w = self.w

                def choose(*args, **kwargs):
                    if change == 'connection':
                        prefs['server_origin'] = '192.0.2.11'
                    elif change == 'source':
                        prefs[GUIDE_SOURCE] = saved_guide_source('', w._development_config,
                                                               (stations[0].key.namespace, stations[0].key.source_id))
                    elif change == 'row':
                        w.guide.jump(w.guide.selection.anchor + 1800)
                    elif change == 'stale':
                        w._live_session._clock = lambda: w.utc_now() + 301
                    elif change == 'raw':
                        self.post_action(self.gui.ACTION_SELECT_ITEM)
                    else:
                        self.front = 10030
                    # Reentrant owner poll cannot publish a choice or tune.
                    w.process_pending()
                    return 2

                self.dialog.select.side_effect = choose
                self.click(GUIDE_WATCH)
                w.process_pending()
                worker.submit.assert_not_called()
                self.assertEqual(sent, [])

    def test_incomplete_guide_watch_uses_single_explicit_source_filter(self):
        _, stations, worker, sent = self.incomplete_watch_fixture()
        w = self.w
        key = stations[1].key
        w.guide.set_source_filter((key.namespace, key.source_id))
        runtime = w._guide_runtime
        receipt = MetadataSubmission(1, 1, w._live_session.incarnation, object(), 0)
        runtime.context = runtime._context(receipt)
        runtime.context.archive = object()
        w._metadata_loader.cancel_index = Mock()
        w.render()
        self.click(GUIDE_WATCH)
        w._metadata_loader.cancel_index.assert_called_once_with(receipt.ticket)
        worker.submit.assert_called_once()
        selection = worker.submit.call_args.args[0]
        self.assertEqual(selection.identity, key)
        self.assertTrue(selection.require_source)
        self.assertIsNone(selection.expected_live_group)
        self.dialog.select.assert_not_called()
        self.assertEqual(sent, [])

    def test_watch_retains_selected_channel_during_a_foreground_guide_refresh(self):
        _, stations, worker, sent = self.incomplete_watch_fixture()
        w = self.w
        session, runtime = w._live_session, w._guide_runtime
        self.action(NAV_BACK)
        key = stations[1].key
        w.guide.set_source_filter((key.namespace, key.source_id))
        generation = session._generation+1
        start = w.guide.repository.horizon[0]
        ticket = object()
        session.begin(generation, start, index_ticket=ticket)
        receipt = MetadataSubmission(generation, generation, session.incarnation, ticket, 0)
        runtime.context = runtime._context(receipt)
        w.render()
        self.assertTrue(session.loading)
        self.click(CONTENT)
        self.assertEqual(w.getFocusId(), GUIDE_WATCH)
        self.assertNotIn(GUIDE_RECORD, w._chrome.available())
        self.click(GUIDE_WATCH)
        self.assertEqual(worker.submit.call_args.args[0].identity, key)
        runtime.result = result = IndexedLoadResult(generation, start, 4, None, None, 0)
        self.assertFalse(runtime._consume())
        self.assertIs(runtime.result, result)
        scope = LiveProviderScope(w._development_config.expected_version, key.source_id)
        self.prepare_playback_result(worker, source_pinned=True, live_scope=scope)
        w.process_pending()
        second = self.prepare_playback_result(worker, source_pinned=True, live_scope=scope)
        w.process_pending()
        self.assertEqual(sent, [second])
        self.assertIsNone(w.selected_indexed_event())

    def test_grouped_guide_watch_rechecks_scoped_export_before_one_native_send(self):
        from guide_parity_fixture import SOURCE_A, SOURCE_B
        from channels_dvr.playback_http import PlaybackMetadataClient
        from channels_dvr.playback_worker import PlaybackWorker
        from test_native_playback import LivePlaylistFixture

        for stream_choice, answer, state, gap, mutation, inputstream, kodi_major in (
                ('ts', True, 'handoff', False, 'direct', None, None),
                ('ts', True, 'handoff', False, 'direct', 'missing', None),
                ('hls', True, 'adaptive_unavailable', False, 'direct', 'missing', 21),
                ('ts', False, 'cancelled', False, None, None, None),
                ('ts', True, 'handoff', False, None, None, None),
                ('ts', True, 'handoff', False, 'oldest_on', None, None),
                ('ts', True, 'handoff', False, 'oldest_on', 'enabled', None),
                ('ts', True, 'live_route_missing', False, 'source', None, None),
                ('ts', True, 'handoff', True, None, None, None),
                ('ts', True, 'live_identity_conflict', True, 'identity', None, None),
                ('ts', True, 'handoff', True, None, 'enabled', None),
                ('ts', True, 'handoff', True, None, 'missing', None),
                ('ts', False, 'cancelled', False, 'decline_fallback', 'missing', None),
                ('ts', True, 'timeshift_changed', False, 'availability_in_fallback', 'disabled', None),
                ('ts', True, 'timeshift_changed', False, 'availability_in_review', 'enabled', None),
                ('ts', True, 'cancelled', False, 'timeshift_in_review', 'enabled', None),
                ('hls', True, 'handoff', True, None, None, 19),
                ('hls', True, 'handoff', False, None, None, 20),
                ('hls', True, 'handoff', False, None, None, 21),
                ('hls', True, 'handoff', False, None, 'enabled', 22),
                ('hls', True, 'handoff', False, 'oldest_off', None, 21),
                ('hls', True, 'handoff', False, 'oldest_invalid', None, 21),
                ('hls', True, 'handoff', False, 'oldest_on', None, 21),
                ('hls', True, 'selection_changed', False, 'oldest_in_prepare', None, 21),
                ('hls', True, 'cancelled', False, 'oldest_in_review', None, 21),
                ('hls', True, 'selection_changed', False, 'oldest_in_recheck', None, 21),
                ('hls', True, 'handoff_refused', False, 'oldest_in_item', None, 21),
                ('hls', True, 'adaptive_unavailable', False, 'adaptive_missing', None, 21),
                ('hls', True, 'adaptive_unavailable', False, 'adaptive_disabled', 'enabled', 21),
                ('hls', True, 'adaptive_unavailable', False, 'adaptive_unknown', None, 21),
                ('hls', True, 'adaptive_unavailable', False, 'adaptive_version_unknown', None, '21'),
                ('hls', True, 'live_route_missing', False, 'format', None, 21),
                ('hls', True, 'cancelled', False, 'setting_in_review', None, 21),
                ('hls', True, 'selection_changed', False, 'setting_in_recheck', None, 21),
                ('hls', True, 'adaptive_changed', False, 'availability_in_review', None, 21),
                ('hls', True, 'handoff_refused', False, 'availability_in_item', 'enabled', 21),
                ('hls', True, 'handoff_refused', False, 'version_in_item', None, 21),
                ('hls', True, 'handoff_unknown', True, 'sdk_error', 'enabled', 21),
                ('hls', True, 'handoff', False, 'timeshift_in_recheck', 'enabled', 21),
                ('hls:standard', True, 'handoff', False, 'oldest_on', 'enabled', None),
                ('hls:standard', True, 'handoff', False, 'oldest_in_review', None, None),
                ('hls:standard', False, 'cancelled', False, None, None, None),
                ('hls:standard', True, 'live_route_missing', False, 'source_in_prepare', None, None),
                ('hls:standard', True, 'live_route_missing', False, 'source', None, None),
                ('hls:standard', True, 'live_route_missing', False, 'format', None, None),
                ('hls:standard', True, 'selection_changed', False, 'player_in_prepare', None, None),
                ('hls', True, 'cancelled', False, 'player_in_review', None, 21),
                ('hls:standard', True, 'selection_changed', False, 'player_in_recheck', None, None),
                ('hls:standard', True, 'handoff_refused', False, 'player_in_item', None, None)):
            with self.subTest(stream_choice=stream_choice, state=state, gap=gap, mutation=mutation,
                              inputstream=inputstream, kodi_major=kodi_major):
                stream_format, _, hls_player = stream_choice.partition(':')
                hls = stream_format == 'hls'
                adaptive = hls and not hls_player
                developer = mutation != 'direct'
                prefs = {'server_origin': '192.0.2.10', 'ShowDeveloperTools': developer}
                if hls:
                    prefs['live_stream_format'] = stream_format
                if hls_player:
                    prefs['live_hls_player'] = hls_player
                if inputstream is not None:
                    prefs['live_timeshift'] = True
                if mutation == 'oldest_off':
                    prefs['live_hls_start_oldest'] = False
                elif mutation == 'oldest_invalid':
                    prefs['live_hls_start_oldest'] = 'true'
                elif mutation in ('oldest_on', 'oldest_in_review'):
                    prefs['live_hls_start_oldest'] = True
                self.w, publish, _ = self.source_filter_window(prefs, group_numbers=True)
                w = self.w
                self.addCleanup(w.shutdown)
                addon_id = 'inputstream.adaptive' if hls else 'inputstream.ffmpegdirect'
                addon = {'status': 'enabled' if hls else inputstream, 'major': kodi_major}
                if mutation == 'direct' and hls:
                    addon['status'] = inputstream
                if mutation in ('adaptive_missing', 'adaptive_disabled', 'adaptive_unknown'):
                    addon['status'] = mutation.partition('_')[2]

                def query_addon(request):
                    self.assertTrue(adaptive or (not hls and inputstream is not None))
                    query = json.loads(request)
                    if query['method'] == 'Application.GetProperties':
                        self.assertTrue(hls)
                        self.assertEqual(query['params'], {'properties': ['version']})
                        return json.dumps({'id': query['id'], 'result': {'version': {'major': addon['major']}}})
                    self.assertEqual(query['method'], 'Addons.GetAddonDetails')
                    self.assertEqual(query['params'], {'addonid': addon_id, 'properties': ['enabled']})
                    if addon['status'] == 'missing':
                        return json.dumps({'id': query['id'], 'error': {'code': -32602}})
                    if addon['status'] == 'unknown':
                        return 'private malformed SDK response'
                    return json.dumps({'id': query['id'], 'result': {'addon': {
                        'addonid': addon_id, 'enabled': addon['status'] == 'enabled'}}})

                rpc, builtin = Mock(side_effect=query_addon), Mock()
                config = w._development_config
                fixture = LivePlaylistFixture(number_only=not gap, stream_format=stream_format)
                if mutation == 'source_in_prepare':
                    fixture.scoped_body = fixture.playlist(SOURCE_A)
                channels = tuple(Channel(ChannelKey(config.namespace, source, fixture.ids[source]),
                                         fixture.number, 'Fixture station', ('Visible',), f'Fixture {source}')
                                 for source in (SOURCE_A, SOURCE_B))
                target = channels[1].key
                start = w.utc_now() - 60
                fixture.channels.append(dict(id='custom/regional', source_id='M3U-Regional', number='90', hidden=True))
                if gap:
                    publish(channels, event_batch=MetadataBatch((), DataState.EMPTY))
                    self.assertTrue(w._guide_runtime.ready)
                    self.assertFalse(w._current_data().can_browse)
                    self.assertIsNone(command_label(w, 'playback.play'))
                    self.assertFalse(execute_command(w, self.gui, 'playback.play'))
                    self.dialog.select.side_effect = lambda heading, labels, **kwargs: labels.index(
                        w.t('guide_source') if heading == w.t('more') else f'Fixture {SOURCE_B}')
                    self.click(CONTENT)
                    self.click(GUIDE_MORE)
                    self.assertIsNone(w.guide.selected_event())
                    self.assertEqual(w.guide.source_filter, (config.namespace, SOURCE_B))
                    self.assertIsNone(command_label(w, 'guide.record'))
                    self.assertIsNone(w._recording_ui.preview._selection())
                    self.assertIsNone(w._series_selection())
                    gap_selection = w._playback_ui.selection(rebind=False)
                    self.assertIsNotNone(gap_selection)
                    self.assertTrue(gap_selection.require_source)
                    with patch.object(w._live_session, '_loading', True):
                        self.assertIsNone(command_label(w, 'playback.play'))
                    self.action(NAV_BACK)  # Return from the pane to open the source-specific gap.
                else:
                    publish(channels, event_batch=MetadataBatch((
                        Event('B-airing', target, start, start + 1800, 'Fixture B airing'),), DataState.READY))
                self.assertEqual(w.guide.selection.channel, target)

                item, send = Mock(), Mock()
                if mutation == 'sdk_error':
                    send.side_effect = RuntimeError('private fixture SDK failure')
                if mutation == 'availability_in_item':
                    def prepare_item(_):
                        addon['status'] = 'disabled'
                    item.setContentLookup.side_effect = prepare_item
                if mutation == 'version_in_item':
                    def change_version(_):
                        addon['major'] = 22
                    item.setContentLookup.side_effect = change_version
                if mutation == 'oldest_in_item':
                    def change_start(_):
                        prefs['live_hls_start_oldest'] = True
                    item.setContentLookup.side_effect = change_start
                if mutation == 'player_in_item':
                    def change_player(_):
                        prefs['live_hls_player'] = 'adaptive'
                    item.setContentLookup.side_effect = change_player

                class Player:
                    def play(self, *args, **kwargs):
                        send(*args, **kwargs)

                    def isPlaying(self):
                        return True

                    isPlayingVideo = isPlaying

                    def isExternalPlayer(self):
                        return False

                    def getPlayingFile(self):
                        return rechecked_url

                    def getPlayingItem(self):
                        return item

                path = ADAPTER.with_name('playback_native.py')
                spec = spec_from_file_location('channels_dvr._fake_live_player', path)
                native = module_from_spec(spec)
                with patch.dict(sys.modules, {'xbmc': SimpleNamespace(Player=Player),
                                              'xbmcgui': SimpleNamespace(ListItem=Mock(return_value=item))}):
                    spec.loader.exec_module(native)

                def make_client(config, cancelled):
                    if mutation == 'direct' and reader.call_count == 2:
                        fixture.scoped_body = fixture.scoped_body.replace(fixture.media(SOURCE_B).encode(),
                                                                        rechecked_url.encode())
                    if ((mutation == 'oldest_in_prepare' and reader.call_count == 1)
                            or (mutation == 'oldest_in_recheck' and reader.call_count == 2)):
                        prefs['live_hls_start_oldest'] = True
                    if mutation == 'setting_in_recheck' and reader.call_count == 2:
                        prefs['live_stream_format'] = 'ts'
                    if mutation == 'timeshift_in_recheck' and reader.call_count == 2:
                        prefs['live_timeshift'] = False
                    if ((mutation == 'player_in_prepare' and reader.call_count == 1)
                            or (mutation == 'player_in_recheck' and reader.call_count == 2)):
                        prefs['live_hls_player'] = 'adaptive'
                    return PlaybackMetadataClient(config, cancelled, opener=fixture)

                reader = Mock(side_effect=make_client)
                w._playback_ui = PlaybackUI(w, worker_factory=lambda config: PlaybackWorker(config, client_factory=reader),
                                           player_factory=native.NativePlayer)
                prepared = fixture.metadata_paths + [fixture.scoped_export, '/status']
                rechecked_url = fixture.media(SOURCE_B).replace(f'format={stream_format}&codec=copy',
                                                               f'codec=copy&format={stream_format}')
                format_label = 'HLS' if hls else 'Original (MPEG-TS)'
                if adaptive:
                    expected_mode = 'adaptive_mode_oldest' if mutation in ('oldest_on', 'oldest_in_review') else 'adaptive_mode'
                elif hls or inputstream is None:
                    expected_mode = 'timeshift_standard'
                else:
                    expected_mode = 'timeshift_local' if inputstream == 'enabled' else 'timeshift_fallback_mode'

                def review(_, body, *, defaultbutton):
                    self.assertEqual(defaultbutton, self.gui.DLG_YESNO_NO_BTN)
                    self.assertTrue(body.startswith(fixture.number))
                    self.assertIn(w.t('play_source_pin'), body)
                    self.assertEqual(len(body.splitlines()), 3)
                    self.assertNotIn(fixture.media(SOURCE_B), body)
                    self.assertNotIn(target.source_id, body)
                    self.assertIn('HLS' if hls else 'MPEG-TS', body)
                    self.assertEqual(fixture.paths, prepared)
                    send.assert_not_called()
                    review_mode = {'adaptive_mode': 'hls_player_adaptive',
                                   'adaptive_mode_oldest': 'adaptive_mode_oldest_short',
                                   'timeshift_fallback_mode': 'timeshift_standard'}.get(expected_mode, expected_mode)
                    self.assertIn(w.t(review_mode), body)
                    if not adaptive:
                        self.assertNotIn('oldest', body)
                        self.assertNotIn('start near live', body)
                    if mutation == 'source':
                        fixture.scoped_body = fixture.playlist(SOURCE_A)
                    elif mutation == 'format':
                        fixture.scoped_body = LivePlaylistFixture(number_only=True).scoped_body
                    elif mutation == 'identity':
                        fixture.channels.append(dict(id=target.channel_id, source_id='M3U-Regional/Fixture', number='90'))
                    elif mutation == 'setting_in_review':
                        prefs['live_stream_format'] = 'ts'
                    elif mutation == 'oldest_in_review':
                        prefs['live_hls_start_oldest'] = False
                        fixture.scoped_body = fixture.scoped_body.replace(fixture.media(SOURCE_B).encode(),
                                                                        rechecked_url.encode())
                    elif mutation == 'player_in_review':
                        prefs['live_hls_player'] = 'standard'
                    elif mutation == 'timeshift_in_review':
                        prefs['live_timeshift'] = False
                    elif mutation == 'availability_in_review':
                        addon['status'] = 'disabled'
                    else:
                        fixture.scoped_body = fixture.scoped_body.replace(fixture.media(SOURCE_B).encode(),
                                                                        rechecked_url.encode())
                    return answer

                def choose_fallback(heading, options, *, preselect):
                    self.assertEqual(heading, w.t('timeshift_' + inputstream))
                    self.assertEqual(options, [w.t('timeshift_cancel'), w.t('timeshift_fallback')])
                    self.assertEqual(preselect, 0)
                    send.assert_not_called()
                    if mutation == 'availability_in_fallback':
                        addon['status'] = 'enabled'
                    return 0 if mutation == 'decline_fallback' else 1

                self.dialog.yesno.reset_mock()
                self.dialog.yesno.side_effect = review
                self.dialog.select.reset_mock()
                self.dialog.select.side_effect = choose_fallback
                self.dialog.ok.reset_mock()
                self.click(CONTENT)
                self.assertEqual(w.getFocusId(), GUIDE_WATCH)
                reader.assert_not_called()
                self.assertTrue(w._playback_ui.selection(rebind=False).require_source)
                self.assertEqual(w._playback_ui.selection(rebind=False).live_hls_player, hls_player or 'adaptive')
                self.assertIs(w._playback_ui.selection(rebind=False).live_hls_start_oldest,
                              adaptive and mutation in ('oldest_on', 'oldest_in_review'))
                if hls and mutation == 'oldest_on':
                    watch = w._chrome.capture(GUIDE_WATCH)
                    menu_watch = w._chrome.command_activation('playback.play', watch.label_key)
                    key, alternate = ('live_hls_start_oldest', False) if adaptive else ('live_hls_player', 'adaptive')
                    saved = prefs[key]
                    prefs[key] = alternate
                    self.assertFalse(w._chrome.command_current(menu_watch))
                    w._chrome.click(watch, self.gui)
                    reader.assert_not_called()
                    prefs[key] = saved
                    w.render()
                w._addon.setSettingBool.reset_mock()
                w._addon.setSettingString.reset_mock()
                with patch.object(self.adapter.xbmc, 'executeJSONRPC', rpc, create=True), \
                        patch.object(self.adapter.xbmc, 'executebuiltin', builtin, create=True):
                    self.click(GUIDE_WATCH)
                    deadline = monotonic() + 2
                    while w._playback_ui.state in ('preparing', 'rechecking_live') and monotonic() < deadline:
                        w.process_pending()
                        sleep(0.001)
                    w.process_pending()
                self.assertEqual(w._playback_ui.state, state)
                self.assertEqual(self.dialog.select.call_count, int(not hls and inputstream in ('missing', 'disabled')))
                confirmation = state != 'adaptive_unavailable' and mutation not in (
                    'decline_fallback', 'availability_in_fallback', 'oldest_in_prepare', 'player_in_prepare',
                    'source_in_prepare')
                self.assertEqual(self.dialog.yesno.call_count, int(confirmation and developer))
                rechecks = confirmation and answer and mutation not in (
                    'setting_in_review', 'timeshift_in_review', 'availability_in_review', 'player_in_review')
                rechecks = rechecks and not (adaptive and mutation == 'oldest_in_review')
                self.assertEqual(reader.call_count, 2 if rechecks else 1)
                w._addon.setSettingBool.assert_not_called()
                w._addon.setSettingString.assert_not_called()
                builtin.assert_not_called()
                if hls_player or (not hls and inputstream is None):
                    rpc.assert_not_called()
                if hls_player:
                    self.assertNotIn(fixture.scoped_export.replace('format=hls', 'format=ts'), fixture.paths)
                if state == 'adaptive_unavailable':
                    self.assertIn(w.t('adaptive_missing' if mutation == 'direct' else mutation),
                                  self.dialog.ok.call_args.args[1])
                    self.assertIn(w.t('adaptive_watch_help'), self.dialog.ok.call_args.args[1])
                    self.assertNotIn('private malformed', str(self.dialog.ok.mock_calls))
                if mutation in ('availability_in_review', 'availability_in_fallback',
                                'availability_in_item', 'version_in_item'):
                    diagnostic = w._playback_ui.diagnostic_text()
                    self.assertIn(w.t('adaptive_changed' if hls else 'timeshift_changed'), diagnostic)
                    self.assertNotIn(rechecked_url, diagnostic)
                if state == 'handoff':
                    self.assertEqual(fixture.paths, prepared * 2)
                    send.assert_called_once_with(rechecked_url, item, windowed=False)
                    item.setContentLookup.assert_called_once_with(False)
                    item.setPath.assert_called_once_with(rechecked_url)
                    item.setMimeType.assert_called_once_with(
                        'application/vnd.apple.mpegurl' if stream_format == 'hls' else 'video/mp2t')
                    props = dict(call.args for call in item.setProperty.call_args_list)
                    expected = {'StartOffset': '0',
                                'ChannelsDvrHub.PlaybackAttempt': w._playback_ui.player._descriptor.attempt}
                    if adaptive:
                        expected['inputstream'] = addon_id
                        if kodi_major in (19, 20):
                            expected['inputstream.adaptive.manifest_type'] = 'hls'
                        if mutation == 'oldest_on':
                            expected['inputstream.adaptive.play_timeshift_buffer'] = 'true'
                    elif not hls and inputstream == 'enabled':
                        expected.update({'inputstream': 'inputstream.ffmpegdirect',
                                         'inputstream.ffmpegdirect.is_realtime_stream': 'true',
                                         'inputstream.ffmpegdirect.stream_mode': 'timeshift'})
                    self.assertEqual(props, expected)
                    diag = w._playback_ui.diagnostic_text()
                    self.assertIn('Live preflight: Fresh live metadata verified', diag)
                    self.assertIn(f'Live TV stream format: {format_label}', diag)
                    self.assertIn(w.t(expected_mode), diag)
                    if not adaptive:
                        self.assertNotIn('oldest', diag)
                        self.assertNotIn('start near live', diag)
                    self.assertNotIn(rechecked_url, diag)
                    self.assertIn('Kodi handoff: Sent', diag)
                    self.assertIn('AV started: Not observed', diag)
                    item.getProperty.return_value = w._playback_ui.player._descriptor.attempt
                    observer = w._playback_ui.player._player
                    observer.onAVStarted()
                    w.process_pending()
                    observer.onPlayBackEnded()
                    w.process_pending()
                    self.assertIn('AV started: Observed', w._playback_ui.diagnostic_text())
                    self.assertIn('Terminal callback: Ended (advisory)', w._playback_ui.diagnostic_text())
                    send.assert_called_once()
                elif state == 'live_identity_conflict':
                    self.assertEqual(w._playback_ui._error_stage, 'channels')
                    self.assertEqual(fixture.paths, prepared + fixture.metadata_paths)
                    diag = w._playback_ui.diagnostic_text()
                    self.assertIn('Pre-tune recheck · Channel catalog · Identity conflict', diag)
                    self.assertIn('Kodi handoff: Not attempted', diag)
                    self.assertNotIn(target.channel_id, diag)
                    send.assert_not_called()
                elif mutation in ('oldest_in_prepare', 'player_in_prepare'):
                    item.setProperty.assert_not_called()
                    send.assert_not_called()
                elif mutation == 'source_in_prepare':
                    self.assertEqual(fixture.paths, prepared[:-1])
                    item.setProperty.assert_not_called()
                    send.assert_not_called()
                elif mutation in ('setting_in_recheck', 'oldest_in_recheck', 'player_in_recheck'):
                    self.assertEqual(fixture.paths[:len(prepared)], prepared)
                    self.assertNotIn(fixture.scoped_export.replace('format=hls', 'format=ts'), fixture.paths)
                    send.assert_not_called()
                elif mutation in ('availability_in_item', 'version_in_item', 'oldest_in_item', 'player_in_item'):
                    self.assertEqual(fixture.paths, prepared * 2)
                    send.assert_not_called()
                elif mutation == 'sdk_error':
                    self.assertEqual(fixture.paths, prepared * 2)
                    send.assert_called_once_with(rechecked_url, item, windowed=False)
                    self.assertIn('Kodi handoff: Send outcome unknown', w._playback_ui.diagnostic_text())
                    self.assertNotIn('private fixture SDK failure', w._playback_ui.diagnostic_text())
                else:
                    self.assertEqual(fixture.paths, prepared + (prepared[:-1] if rechecks else []))
                    send.assert_not_called()

    def test_grouped_guide_selected_gap_reports_current_evidence_and_preparing(self):
        from channels_dvr.metadata_repository import load_metadata
        from guide_parity_fixture import MetadataFixture, SOURCE_A

        self.w, publish, _ = self.source_filter_window({'server_origin': '192.0.2.10'}, group_numbers=True)
        w = self.w
        snapshot = load_metadata(MetadataFixture(w._development_config.namespace),
                                 time_s=w.utc_now()-60, guide_windows=4)
        publish(snapshot.channels.items, event_batch=snapshot.events, delivery=snapshot.guide_delivery)
        conflicted = next(event for event in snapshot.events.items if event.title == 'Fixture B wins')
        self.assertTrue(w.guide.focus_event(conflicted))
        paint_preview(w)
        self.assertIn('Multiple DVR listings share this start time',
                      w.controls[DESCRIPTION].properties['setText'][0])
        w.guide.set_source_filter((w._development_config.namespace, SOURCE_A))
        for number, message in (('88.1', 'No matching row in this DVR response'),
                                ('2.5', 'DVR sent a matching row with no airing at this time')):
            with self.subTest(number=number):
                channel = next(c for c in w.guide.channels if c.number == number)
                self.assertTrue(w.guide.focus_channel(channel.key))
                self.assertIsNone(w.guide.selected_event())
                self.assertTrue(execute_command(w, self.gui, 'selection.open'))
                body = self.dialog.ok.call_args.args[1]
                self.assertIn(message, body)
                self.assertNotIn(channel.key.channel_id, body)
        with patch.object(w._live_session, '_loading', True):
            w.render()
            self.assertIn(w.t('preparing_guide'), w.controls[TITLE].properties['setLabel'][0])
            w._details()
            body = self.dialog.ok.call_args.args[1]
            self.assertIn('Preparing the Guide', body)
            self.assertNotIn('DVR sent a matching row', body)

    def test_grouped_guide_actions_and_search_reveal_return_to_exact_bookmark(self):
        from channels_dvr.metadata_repository import load_metadata
        from guide_parity_fixture import MetadataFixture, SOURCE_A, SOURCE_B

        self.w, publish, _ = self.source_filter_window({'server_origin': '192.0.2.10'}, group_numbers=True)
        w = self.w
        self.assertFalse(w._guide_runtime.ready)  # Cold Guide has no positive receipt.
        snapshot = load_metadata(MetadataFixture(w._development_config.namespace),
                                 time_s=w.utc_now()-60, guide_windows=4)
        publish(snapshot.channels.items, event_batch=snapshot.events, delivery=snapshot.guide_delivery)
        self.assertTrue(w._guide_runtime.ready)
        self.assertEqual(w.controls[TITLE].properties['setLabel'], ('Fixture B only',))
        self.assertEqual(w.controls[126].properties['setLabel'], (w.t('guide_multiple_sources'),))
        self.assertEqual(w.guide.selection.channel.source_id, SOURCE_B)
        playback = w._playback_ui
        playback._factory = self.forbidden('Guide controls must not start a tuner request')
        w._recording_ui._get_worker = self.forbidden('unsafe action must not reach the recording worker')
        w._addon.getSettingBool = lambda key: True
        w._refresh_dvr_permissions()
        self.click(CONTENT)
        self.assertEqual(w.getFocusId(), GUIDE_WATCH)
        watch = playback.selection(rebind=False)
        self.assertEqual(watch.identity, w.guide.selection.channel)
        self.assertTrue(watch.require_source)
        first = w.guide.bookmark()
        future = next(e for e in snapshot.events.items if e.title == 'Fixture B only' and e.start > w.utc_now())
        self.assertTrue(w.guide.focus_event(future))
        w.render()
        self.assertIsNone(command_label(w, 'guide.record'))
        self.assertFalse(w._recording_ui.pane_action(future).enabled)
        self.assertFalse(execute_command(w, self.gui, 'guide.record'))
        self.assertIsNone(command_label(w, 'guide.manual_timer'))
        self.assertIsNone(w._recording_ui.preview._selection())
        self.assertIsNone(w._series_selection())
        self.assertFalse(execute_command(w, self.gui, 'recording.schedule'))
        w.guide.restore_bookmark(first)
        w.render()
        self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('search_programmes'))
        self.click(GUIDE_MORE)
        self.assertEqual(w._route, Route('Search', 'Guide'))
        w._set_search_query('Fixture A conflicting')
        w.render()
        hit = w.search_selection
        self.assertEqual(hit.channel.source_id, SOURCE_A)
        self.assertIsNone(playback.selection(rebind=False))
        self.assertTrue(execute_command(w, self.gui, 'search.reveal', origin=302))
        self.assertEqual(w._route, Route('Guide', 'Search'))
        self.assertEqual(w.guide.group, BY_SOURCE)
        self.assertEqual(w.guide.selection.channel, hit.channel)
        self.assertEqual(w.controls[TITLE].properties['setLabel'], ('Fixture A conflicting',))
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId(), w.search_selection), (Route('Search', 'Guide'), 302, hit))
        self.assertEqual(w.guide.bookmark(), first)
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Guide'), GUIDE_MORE))
        self.assertEqual(w.guide.bookmark(), first)
        w._metadata_loader.request.assert_not_called()

    def test_grouped_guide_keeps_previous_rows_during_partial_refresh(self):
        from channels_dvr.metadata_repository import load_metadata
        from guide_parity_fixture import MetadataFixture

        self.w, publish, _ = self.source_filter_window({'server_origin': '192.0.2.10'}, group_numbers=True)
        w = self.w
        snapshot = load_metadata(MetadataFixture(w._development_config.namespace),
                                 time_s=w.utc_now()-60, guide_windows=4)
        publish(snapshot.channels.items, event_batch=snapshot.events, delivery=snapshot.guide_delivery)
        before = w.guide.bookmark()
        rows = w.guide.channels
        product = w.guide.current_product
        incomplete = replace(snapshot.events, state=DataState.PARTIAL, items=snapshot.events.items[:1])
        publish(snapshot.channels.items, event_batch=incomplete, delivery=snapshot.guide_delivery[:1])
        self.assertIs(w.guide.current_product, product)
        self.assertIs(w.guide.channels, rows)
        self.assertEqual(w.guide.bookmark(), before)
        self.assertTrue(w._playback_ui.selection(rebind=False).require_source)
        self.assertIsNone(w._recording_ui.preview._selection())
        publish(snapshot.channels.items, event_batch=snapshot.events, delivery=snapshot.guide_delivery)
        self.assertTrue(w._guide_runtime.ready)
        self.assertEqual(w.guide.bookmark(), before)
        self.assertEqual(w.guide.channels, rows)

    def test_stationless_programmes_keep_exact_guide_and_search_scope(self):
        from channels_dvr.metadata_repository import load_metadata
        from test_metadata_repository import FakeClient, channel, guide

        self.w, publish, _ = self.source_filter_window({'server_origin': '192.0.2.10'}, group_numbers=True)
        w = self.w
        client = FakeClient()
        client.namespace = w._development_config.namespace
        client.channels = [dict(channel('lineup-a', station=''), name='Same station', source_name='Antenna'),
                           dict(channel('lineup-b', station=None), name='Same station', source_name='Cable TV'),
                           channel('hidden', station='', hidden=True)]
        start = 1_800_000_000
        rows = [guide('lineup-a', start=start, station='', title='Fixture blank'),
                guide('lineup-b', start=start, station=None, title='Fixture omitted'),
                guide('hidden', start=start, station='', title='Fixture hidden')]
        client.windows = [rows] * 4
        accepted = load_metadata(client, time_s=start, guide_windows=4)
        publish(accepted.channels.items, event_batch=accepted.events)
        self.assertIs(w.repository.events, accepted.events.items)
        w.guide.set_group(BY_SOURCE)
        playback = w._playback_ui
        playback._factory = self.forbidden('Guide display must not start a tuner request')
        first, second = accepted.events.items
        for event, source in ((first, 'Antenna'), (second, 'Cable TV')):
            self.assertTrue(w.guide.focus_event(event))
            w.render()
            self.assertEqual(w.controls[TITLE].properties['setLabel'], (event.title,))
            self.assertEqual(w.guide.projection.source_label(event.channel), source)
            self.assertIs(w.selected_indexed_event(), event)
            self.assertIsNone(playback.selection(rebind=False))

        self.enter('Search')
        w._search_ui.set_category(SearchCategory.GUIDE)
        w._set_search_query('Fixture')
        w.render()
        hits = w._search_ui.page().groups[0].hits
        self.assertEqual({hit.id.channel for hit in hits}, {first.channel, second.channel})
        for event in (first, second):
            hit = next(hit for hit in hits if hit.id.channel == event.channel)
            w._search_ui.select_hit(hit.id)
            self.assertIs(w._search_ui._entity(hit.id), event)
            self.assertEqual(w._search_ui.reveal_label(), 'show_in_guide')
            self.assertIsNone(playback.selection(rebind=False))
        playback._factory.assert_not_called()

        self.enter('Guide')
        w.guide.set_source_filter((second.channel.namespace, second.channel.source_id))
        self.assertEqual(tuple(c.key for c in w.guide.channels), (second.channel,))
        self.assertIsNone(w.selected_indexed_event(first))

    def test_guide_burst_crosses_the_live_horizon_through_cache_once(self):
        self.w, publish, stations = self.source_filter_window({'server_origin': '192.0.2.10'})
        w = self.w
        publish(stations)
        end = w.repository.horizon[1]
        w.guide.jump(end-1)
        w.render()
        w._chrome.initialize_focus(CONTENT)
        w._request_live.reset_mock()
        def request(anchor, **kwargs):
            w._guide_runtime._request = w._guide_runtime._scroll_intent = object()
        with patch('channels_dvr.guide_cache_policy.time_range',return_value=(end-7200,end+86400)), \
                patch.object(w._guide_runtime,'request',side_effect=request) as queued:
            for action in (RIGHT, RIGHT, LEFT, RIGHT):
                self.post_action(action)
            w.process_pending()
        w._request_live.assert_not_called()
        queued.assert_called_once_with(end-7200,focus=end+1799,background=True,prefer_cache=True,scroll=True)
        self.assertEqual(w.guide.selection.anchor,end-1+3600)
        self.assertEqual(w.guide.viewport,end-3600)
        self.assertIsNone(w.guide.selected_event())

    def test_dense_guide_owner_drains_busy_scroll_then_requests_only_latest_view(self):
        self.w, publish, stations = self.source_filter_window({'server_origin': '192.0.2.10'})
        w = self.w
        publish(stations)
        g, rt = w.guide, w._guide_runtime
        start, end = g.repository.horizon
        rt.poll = type(rt).poll.__get__(rt)
        rt.prepare = Mock()
        rt.automatic_refresh = Mock()
        w._chrome.initialize_focus(CONTENT)
        w._request_live.reset_mock()
        cursor = g.selection.anchor

        def hold_request(anchor, **kwargs):
            rt.context = rt._context(MetadataSubmission(2, 2, w._live_session.incarnation, object(), 0))

        with patch('channels_dvr.guide_cache_policy.time_range', return_value=(start, end+86400)), \
                patch('channels_dvr.guide_cache_policy.COMPACT_ARCHIVE_MIN_CHANNELS', 2), \
                patch.object(rt, 'request', side_effect=hold_request) as requested:
            for action in (RIGHT, RIGHT, LEFT, RIGHT):
                self.post_action(action)
            w.process_pending()
            self.assertEqual((g.viewport, g.selection.anchor), (start+3600, cursor+3600))
            requested.assert_called_once_with(start+1800, focus=cursor+1800,
                                              background=True, prefer_cache=True, scroll=True)
            rt.context = None  # Borrowed stale job retired; no old command is replayed.
            w.process_pending()
            self.assertEqual(requested.call_count, 2)
            requested.assert_called_with(start+3600, focus=cursor+3600,
                                         background=True, prefer_cache=True, scroll=True)
            self.assertEqual((g.viewport, g.selection.anchor, w.getFocusId()),
                             (start+3600, cursor+3600, CONTENT))
        w._request_live.assert_not_called()
        w._playback_ui.request.assert_not_called()

    def test_cached_scroll_adoption_rejects_regression_and_keeps_the_live_session(self):
        from channels_dvr.guide_archive_page import ArchiveSource
        from channels_dvr.guide_delivery import GuideDelivery

        self.w, publish, stations = self.source_filter_window({'server_origin': '192.0.2.10'}, group_numbers=True)
        w = self.w
        publish(stations)
        g, rt, live = w.guide, w._guide_runtime, w._live_session
        start, end = g.repository.horizon
        viewport = start+1800
        g.restore_slot(viewport, viewport+60)
        g.timeline_limit = end+86400
        previous = g.bookmark()
        archive = ArchiveSource('/tmp/synthetic', live.actual_version, w.repository.channels, start, 3, True)

        def deliver(horizon):
            ident = object()
            receipt = MetadataSubmission(2, 2, live.incarnation, ident, 0)
            events = tuple(Event('preview', c.key, horizon[0], horizon[0]+1800, c.name, action_qualified=False)
                           for c in reversed(stations))
            delivery = (GuideDelivery(horizon[0]+1800, horizon[0]+3600, frozenset(), frozenset()),)
            src = IndexInput(events, archive.channels, w._development_config.namespace,
                             archive.version, horizon, start, 2, ident, live.incarnation,
                             delivery=delivery, group_numbers=True)
            rt.context = rt._context(receipt)
            rt.context.viewport_scroll = True
            rt.context.archive = archive
            rt.result = IndexedLoadResult(2, horizon[0], 4, None, None, work_generation=2,
                receipt=receipt, index_source=src, index_product=build_index(src), archive=archive)
            return rt._consume()

        with patch.object(rt, '_archive_source', return_value=archive):
            self.assertFalse(deliver((start-1800, end-1800)))
            self.assertIs(w.guide, g)
            self.assertEqual(w.guide.bookmark(), previous)
            self.assertIsNone(rt.result)
            self.assertIsNone(rt.context)
            self.assertTrue(deliver((viewport, viewport+7200)))
        self.assertTrue(rt.cached_display)
        self.assertIs(w._live_session, live)
        self.assertEqual(live._generation, 1)
        self.assertEqual((w.guide.viewport, w.guide.selection.anchor), (viewport, viewport+60))
        self.assertEqual(w.guide.channels, stations[:1])
        self.assertEqual(w.guide.selection.channel, stations[1].key)
        self.assertFalse(rt.selected())
        self.assertTrue(w._playback_ui.selection(rebind=False).require_source)
        with patch.object(rt, '_archive_source', return_value=archive):
            w.render()
            with patch.object(rt, 'refresh_cached_selection', return_value=True) as refresh:
                self.click(CONTENT)
                self.assertEqual(w._chrome.guide_region, 'pane')
                self.assertEqual(w.getFocusId(), GUIDE_WATCH)
                self.assertNotIn(GUIDE_RECORD, w._chrome.available())
                refresh.assert_not_called()
                self.assertTrue(execute_command(w, self.gui, 'guide.info'))
                refresh.assert_called_once_with()
            self.action(NAV_BACK)
            w.guide.jump(viewport+1800)
            self.assertIsNone(w.guide.selected_event())
            w.render()
            paint_preview(w)
            self.assertEqual(w.controls[TITLE].properties['setLabel'], (w.t('guide_slot_cached'),))
            self.assertIn('saved Guide', w.controls[DESCRIPTION].properties['setText'][0])
            self.assertNotIn('DVR row not received', w.controls[DESCRIPTION].properties['setText'][0])

    def test_guide_source_picker_preserves_focus_collection_and_time_across_reopen(self):
        prefs = {'server_origin': '192.0.2.10'}
        self.w, publish, stations = self.source_filter_window(prefs)
        w = self.w
        publish(stations)
        self.assertIsNone(w.guide.source_filter)
        key = 'collection'
        def choose(heading, labels, **kwargs):
            if heading == w.t('more'):
                return labels.index(w.t(key))
            return self.dialog.select.return_value

        self.dialog.select.side_effect = choose
        self.dialog.select.return_value = w.guide.groups.index('Favorites')
        self.click(CONTENT)
        self.click(GUIDE_MORE)
        w.guide.jump(w.utc_now() + 1800)
        w.guide.vertical(1)
        before = w.guide.bookmark()
        w.render()

        key = 'guide_source'
        self.dialog.select.return_value = 2
        self.click(GUIDE_MORE)
        _, labels = self.dialog.select.call_args.args
        self.assertEqual(labels[0], w.t('all_sources'))
        self.assertIn('Xfinity 98335', labels[1])
        self.assertIn('Xfinity 98335', labels[2])
        self.assertNotEqual(labels[1], labels[2])
        self.assertEqual(self.dialog.select.call_args.kwargs['preselect'], 0)
        self.assertEqual(w.getFocusId(), GUIDE_MORE)
        self.assertEqual(w.guide.channels, stations[1:])
        self.assertEqual(w.guide.bookmark(), before)
        self.assertEqual(w.repository.channels, stations)
        self.assertIn(labels[2], w.controls[RANGE].properties['setLabel'][0])
        w._metadata_loader.request.assert_not_called()
        w.shutdown()

        self.w, publish, _ = self.source_filter_window(prefs)
        w = self.w
        renamed = replace(stations[1], source_name='Renamed source')
        publish((renamed, stations[0]))
        self.assertEqual(w.guide.channels, (renamed,))
        self.click(CONTENT)
        self.dialog.select.return_value = -1
        self.click(GUIDE_MORE)
        self.assertEqual(self.dialog.select.call_args.args[1][1], 'Renamed source')
        self.assertEqual(self.dialog.select.call_args.kwargs['preselect'], 1)
        w._addon.setSettingString.assert_not_called()
        self.dialog.select.return_value = 0
        self.click(GUIDE_MORE)
        self.assertEqual(w.guide.channels, (renamed, stations[0]))
        self.assertEqual(w.guide.selection.channel, renamed.key)
        self.assertEqual(prefs, {'server_origin': '192.0.2.10', GUIDE_SOURCE: ''})
        w._metadata_loader.request.assert_not_called()

    def test_guide_pane_fits_all_connected_actions_at_720p_and_restores_hub_chrome(self):
        self.w, publish, stations = self.source_filter_window({'server_origin': '192.0.2.10'})
        w = self.w
        publish(stations)
        self.assertEqual(w.controls[GUIDE_SURFACE].properties['setVisible'], (True,))
        self.assertEqual(w.controls[HEADING].properties['setLabel'], (w.t('guide_listings'),))
        self.assertEqual(w.controls[109].properties['setVisible'], (False,))
        self.assertEqual(w.controls[207].properties['setVisible'], (False,))
        self.click(CONTENT)
        rail = [i for i in GUIDE_ACTIONS if w.controls[i].properties['setVisible'] == (True,)]
        self.assertEqual(rail, [GUIDE_WATCH, GUIDE_OTHER_TIMES, DETAILS, GUIDE_MORE])
        self.assertEqual(w.getFocusId(), GUIDE_WATCH)
        previous_end = 0
        for ident in rail:
            changes = w.controls[ident].properties
            left, top = (value * 2 / 3 for value in changes['setPosition'])
            width, height = (changes[key][0] * 2 / 3 for key in ('setWidth', 'setHeight'))
            self.assertGreater(left, previous_end)
            self.assertGreaterEqual(width, 48 if ident == GUIDE_MORE else 140)
            self.assertGreaterEqual(height, 34)
            self.assertGreaterEqual(top, 640)
            self.assertLessEqual(left + width, 1240)
            self.assertLessEqual(top + height, 690)
            previous_end = left + width
        self.enter('Dashboard')
        self.assertEqual(w.controls[GUIDE_SURFACE].properties['setVisible'], (False,))
        self.assertEqual(w.controls[109].properties['setVisible'], (True,))
        self.assertEqual(w.controls[201].properties['setPosition'], (376, 110))
        self.assertEqual(w.controls[201].properties['setWidth'], (280,))

    def test_guide_source_fallback_requires_fresh_catalog_even_when_listings_fail(self):
        prefs = {'server_origin': '192.0.2.10'}
        self.w, publish, stations = self.source_filter_window(prefs)
        w = self.w
        source = (stations[1].key.namespace, stations[1].key.source_id)
        saved = prefs[GUIDE_SOURCE] = saved_guide_source('', w._development_config, source)
        publish(stations)
        self.assertEqual(w.guide.source_filter, source)
        for channels, state in ((None, None), ((), DataState.OUTAGE), (stations[:1], DataState.PARTIAL)):
            with self.subTest(state=state):
                publish(channels, channel_state=state)
                self.assertEqual(w.guide.source_filter, source)
                self.assertEqual(prefs[GUIDE_SOURCE], saved)
                self.assertFalse(w._guide_runtime.source_filter_missing)
        publish(stations[:1], source_ids=tuple(c.key.source_id for c in stations))
        self.assertEqual(w.guide.source_filter, source)  # The source now has only DVR-hidden channels.
        self.assertEqual(w.guide.channels, ())
        self.assertEqual(command_label(w, 'guide.source'), 'guide_source')
        self.assertIsNone(w._chrome.capture(309))
        w._addon.setSettingString.assert_not_called()

        publish(stations[:1], event_state=DataState.OUTAGE)
        self.assertEqual(prefs[GUIDE_SOURCE], '')
        self.assertIsNone(w.guide.source_filter)
        self.assertEqual(w.controls[113].properties['setLabel'], (w.t('guide_source_missing'),))
        publish(stations)
        self.assertEqual(w.guide.channels, stations)
        w._addon.setSettingString.assert_called_once_with(GUIDE_SOURCE, '')
        prefs[GUIDE_SOURCE] = saved
        publish(())
        self.assertEqual(prefs[GUIDE_SOURCE], '')
        self.assertEqual(w.guide.channels, ())
        self.assertEqual(w.controls[113].properties['setLabel'], (w.t('guide_source_missing'),))
        w._metadata_loader.request.assert_not_called()

    def test_date_rejects_post_modal_viewport_change_and_cancel_keeps_focus(self):
        repo = self.seed()
        self.enter('Guide')
        w = self.w
        original = w.guide.bookmark()
        self.dialog.select.side_effect = lambda heading, labels, **_: (
            labels.index(w.t('date_time')) if heading == w.t('more')
            else 0 if heading == w.t('guide_day') else -1)
        self.click(CONTENT)
        self.click(GUIDE_MORE)
        self.assertEqual(w.guide.bookmark(), original)
        self.assertEqual(w.getFocusId(), GUIDE_MORE)

        def alter_selection(heading, labels, **_kwargs):
            if heading == w.t('more'):
                return labels.index(w.t('date_time'))
            w.guide.jump(repo.horizon[1] - 1)
            return 0

        self.dialog.select.side_effect = alter_selection
        self.dialog.select.reset_mock()
        self.click(GUIDE_MORE)
        self.assertEqual(self.dialog.select.call_count, 2)  # Reject before asking for a time.
        self.assertEqual(w.guide.selection.anchor, repo.horizon[1] - 1)
        self.assertEqual(w.getFocusId(), GUIDE_MORE)

    def test_guide_uses_display_formatter_without_changing_jump_identity(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        w.time_display = SimpleNamespace(clock=lambda value, zone: f'clock:{value}',
            date=lambda value, zone: f'date:{value}',
            stamp=lambda value, *, seconds=False: ('precise:' if seconds else 'stamp:') + str(value))
        w.render()
        viewport = w.guide.viewport
        self.assertEqual(w.controls[140].properties['setLabel'], (f'clock:{viewport}',))
        self.assertEqual(w.controls[DAY].properties['setLabel'], (f'date:{viewport}',))
        event = w.guide.selected_event()
        self.assertIsNotNone(event)
        self.assertEqual(w.controls[METADATA].properties['setLabel'],
                         (f'clock:{event.start} – clock:{event.end}',))
        from channels_dvr.event_details_ui import selected_text
        details = selected_text(w, event)
        self.assertIn(f'precise:{event.start}', details)
        self.assertIn(f'precise:{event.end}', details)

        start = w.guide.repository.horizon[0]
        def select(heading, labels, **_):
            if heading == w.t('more'):
                return labels.index(w.t('date_time'))
            if heading == w.t('guide_day'):
                self.assertIn(f'date:{start}', labels)
            else:
                self.assertEqual(heading, w.t('date_offset'))
                self.assertIn(f'stamp:{start}', labels)
            return 0
        self.dialog.select.side_effect = select
        self.click(CONTENT)
        self.click(GUIDE_MORE)
        self.assertEqual(self.dialog.select.call_count, 3)
        self.assertEqual(w.guide.selection.anchor, start)

    def test_date_shortcuts_jump_to_exact_retained_endpoints_without_loading(self):
        repo = self.seed()
        self.enter('Guide')
        w = self.w
        self.click(CONTENT)
        for key, instant in (('latest', repo.horizon[1] - 1), ('earliest', repo.horizon[0])):
            with self.subTest(key=key):
                self.dialog.select.reset_mock()
                self.dialog.select.side_effect = lambda heading, labels, **kw: labels.index(
                    w.t('date_time' if heading == w.t('more') else key))
                self.click(GUIDE_MORE)
                self.assertEqual(self.dialog.select.call_count, 2)
                self.assertEqual(w.guide.selection.anchor, instant)
                self.assertEqual(w.getFocusId(), GUIDE_MORE)
        w._metadata_loader.request.assert_not_called()

    def test_now_survives_index_adoption_after_live_metadata_has_settled(self):
        ready = type(self.w._guide_runtime).ready
        old = self.seed()
        self.enter('Guide')
        w = self.w
        self.click(CONTENT)
        runtime = w._guide_runtime
        repo = MockRepository()
        start = old.horizon[1]
        repo.horizon, repo.now = (start, start + 7200), start
        now = start + 1200
        event = Event('new', repo.channels[0].key, now, now + 900, 'New horizon')
        repo.events = (event,)
        owner = object()
        source = IndexInput(repo.events, repo.channels, 'synthetic', 'fixture', repo.horizon,
                            start, 1, object(), owner)
        product = build_index(source)
        w.repository = repo
        w._live_session = SimpleNamespace(loading=False, incarnation=owner, _generation=1, _catalog_epoch=1,
            channel_projection=None, guide=w.data_session.guide, accepts_index_origin=lambda p: p is product,
            cached_event_refs=lambda: (), cached_resource_refs=lambda: ())
        w.transient_demo_mode = False
        w._intended_anchor = start
        runtime.result = IndexResult(1, source, source, product)
        runtime.context = runtime._context(source)
        runtime.context.applied = True  # Metadata advanced while the old controller is still installed.
        with patch.object(type(runtime), 'ready', ready), \
                patch.object(w, 'utc_now', return_value=now), \
                patch.object(w._metadata_loader, 'owns_result', return_value=True), \
                patch.object(w._metadata_loader, 'replace_display', return_value=object()), \
                patch.object(w._metadata_loader, 'commit_retirement'):
            self.assertFalse(runtime.ready)
            w.render()
            self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('now'))
            self.click(GUIDE_MORE)
            self.assertEqual(w._intended_anchor, now)
            self.assertTrue(runtime._consume())
            self.assertTrue(runtime.ready)
            self.assertEqual(w.guide.selection.anchor, now)
            self.assertIs(w.guide.selected_event(), event)
            self.assertIsNone(w._intended_anchor)
        w._metadata_loader.request.assert_not_called()

    def test_retained_guide_drops_hits_and_current_details_without_moving_focus(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        w.focus_writes.clear()
        w._show_event_details = Mock()
        with patch.object(GuideController, 'prepared_ready', True), patch.object(type(w._guide_runtime), 'ready', False):
            w.render()
            self.assertTrue(w.pool)
            self.assertFalse(self.hits('cell'))
            self.assertIsNone(w._chrome.capture(307))
            self.assertIn(w.t('preparing_guide'), w.controls[TITLE].properties['setLabel'][0])
            self.assertEqual(w.controls[DESCRIPTION].properties['setText'], ('',))
            self.assertFalse(w.focus_writes)
            w.onClick(CONTENT)
            w.process_pending()
            w._show_event_details.assert_not_called()

    def test_clock_update_does_not_rebuild_hits_or_move_focus(self):
        repo = self.seed()
        self.enter('Guide')
        w = self.w
        active = w._chrome.presented
        w._addon.getSettingBool = lambda key: key == 'hub_header_clock'
        w.focus_writes.clear()
        with patch.object(w, '_live_session', object()), patch.object(w, 'utc_now', return_value=repo.now + 300) as now:
            paint_clock(w)
            self.assertEqual(w.controls[CLOCK].properties['setLabel'], (w.time_display.clock(repo.now + 300),))
            self.assertEqual(w.controls[NOW].properties['setPosition'],
                             (timeline_x(repo.now + 300, w.guide.viewport, w.guide.span), ROW_TOP - 6))
            now.return_value = w.guide.viewport + w.guide.span
            paint_clock(w)
            self.assertEqual(w.controls[NOW].properties['setVisible'], (False,))
            self.assertTrue(all(t.properties['setVisible'] == (False,) for t in w._guide_ticks))
        self.assertIs(w._chrome.presented, active)
        self.assertFalse(w.focus_writes)

    def test_now_ticks_stay_below_text_and_stop_at_short_horizon(self):
        repo = self.seed()
        w = self.w
        start = repo.horizon[0]
        end = start + 1800
        repo.horizon, repo.now = (start, end), end - 1
        key = repo.channels[0].key
        repo.events = (Event('long', key, start, end, 'Occupied row'),)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.guide = GuideController(repo, strings=w.strings)
        self.enter('Guide')
        right = timeline_x(end, start, w.guide.span)
        first_line = w._guide_ticks[0]
        hit = self.hits('cell')[(key, 'long', start)]
        self.assertEqual(first_line.properties['setPosition'], (right - 1, ROW_TOP + ROW_PITCH - 5))
        self.assertEqual(first_line.properties['setWidth'], (1,))
        self.assertEqual(first_line.properties['setVisible'], (True,))
        self.assertEqual(w.controls[NOW].properties['setWidth'], (1,))
        self.assertTrue(w.controls[140].properties['setLabel'][0])
        self.assertTrue(all(w.controls[i].properties['setLabel'] == ('',) for i in range(141, 144)))
        self.assertIsNone(w._chrome.capture(first_line.ident))
        self.assertIsNotNone(w._chrome.capture(hit))
        with patch.object(w, '_live_session', object()), patch.object(w, 'utc_now', return_value=start + 300):
            paint_clock(w)
        x = first_line.properties['setPosition'][0]
        hit_x, hit_y, hit_width, _ = w.controls[hit].args[:4]
        self.assertTrue(hit_x < x < hit_x + hit_width)
        self.assertEqual(hit_y, ROW_TOP)
        self.assertEqual(first_line.properties['setWidth'], (4,))
        self.assertEqual(first_line.properties['setHeight'], (4,))

        repo.events = (Event('first', key, start, start + 900, 'First'),
                       Event('second', key, start + 900, end, 'Second'))
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.guide.refresh()
        w.render()
        self.assertIs(w._guide_ticks[0], first_line)
        for row, tick in enumerate(w._guide_ticks):
            self.assertEqual(tick.properties['setPosition'][1], ROW_TOP + (row + 1) * ROW_PITCH - 5)
            self.assertEqual(tick.properties['setHeight'], (4,))
            self.assertIsNone(w._chrome.capture(tick.ident))
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertTrue(all(t.properties['setVisible'] == (False,) for t in w._guide_ticks))

    def test_stress_guide_keeps_mouse_and_draw_budgets_and_skips_overflow_targets(self):
        self.seed()
        w = self.w
        w.repository = repo = stress_repository()
        w.data_session = OfflineDataSession(repo, 'stress', strings=w.strings)
        w.guide = GuideController(repo, strings=w.strings)
        self.enter('Guide')
        self.assertLessEqual(len(w.pool), GuideController.max_cells)
        hits = self.hits('cell')
        self.assertLessEqual(len(hits), GuideController.max_cells)
        overflow = [cell for cell in w.guide.cells(0) if cell.overflow]
        self.assertTrue(overflow)
        self.assertTrue(all((cell.channel, None, cell.start) not in hits for cell in overflow))
        self.assertIn(w.t('guide_dense_notice'), w.controls[113].properties['setLabel'][0])

    def test_modal_back_and_queued_select_are_not_parent_actions(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        self.click(CONTENT)
        w._show_event_details = Mock()

        def cancel_dropdown(*args, **kwargs):
            self.assertTrue(w._dispatcher.modal_active)
            self.post_action(NAV_BACK)
            w.onClick(CONTENT)
            w.process_pending()  # no reentrant parent dispatch or poll
            return -1

        self.dialog.select.side_effect = cancel_dropdown
        w.focus_id = GUIDE_MORE  # Guide More button.
        w.focus_writes.clear()
        w.onClick(GUIDE_MORE)
        self.post_action(NAV_BACK)  # already captured in the same owner batch
        w.onClick(CONTENT)
        w.process_pending()
        self.assertEqual(w.view, 'Guide')
        self.assertEqual(w.getFocusId(), GUIDE_MORE)
        self.assertEqual(w.focus_writes, [])
        w._show_event_details.assert_not_called()
        self.action(NAV_BACK)
        self.assertEqual((w.view, w.getFocusId()), ('Guide', CONTENT))
        self.action(NAV_BACK)
        self.assertEqual((w.view, w.getFocusId()), ('Guide', 201))
        self.action(NAV_BACK)
        self.assertEqual(w.view, 'Dashboard')

    def test_back_queued_before_route_or_window_transition_cannot_exit(self):
        w = self.w
        w.onClick(201)
        self.post_action(NAV_BACK)
        w.onClick(200)
        w.process_pending()
        self.assertEqual(w.view, 'Guide')
        self.post_action(NAV_BACK)
        w.onInit()
        w.process_pending()
        self.assertEqual(w.view, 'Guide')
        self.front += 1
        self.action(NAV_BACK)
        self.assertEqual(w.view, 'Guide')
        self.front -= 1
        self.action(NAV_BACK)
        self.assertEqual((w.view, w.getFocusId()), ('Guide', 201))
        self.action(NAV_BACK)
        self.assertEqual(w.view, 'Dashboard')


    def test_settings_grid_groups_follow_use_order_and_restore_tile_focus(self):
        w = self.w
        self.enter('Settings')
        ordered = ['settings.sources', 'settings.appearance', 'settings.preferences', 'settings.connection', 'settings.maintenance']
        self.assertEqual([row.id for row in w._rows()], ordered)
        self.assertEqual(set(self.hits('row')), {(code,) for code in ordered})
        self.assertTrue(all(icon.properties['setVisible'] == (True,) for icon in w._settings_icons.values()))
        self.action(LEFT)
        self.assertEqual(w._selected_position(w._rows()), 0)
        for _ in range(4):
            self.action(RIGHT)
        self.assertEqual(w._selected_position(w._rows()), 3)
        self.action(DOWN)
        self.assertEqual(w._selected_position(w._rows()), 4)
        self.click(CONTENT)
        self.assertEqual(w._route, Route('Settings', settings_group='settings.maintenance'))
        self.assertEqual(w._rows()[0].id, 'connection.refresh')
        self.action(DOWN)
        self.assertEqual(w._selected_position(w._rows()), 4)
        self.action(UP)
        self.assertEqual(w._selected_position(w._rows()), 0)
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Settings'), CONTENT))
        self.assertEqual(w._rows()[w._selected_position(w._rows())].id, 'settings.maintenance')
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Dashboard'), 205))
        self.assertTrue(all(icon.properties['setVisible'] == (False,) for icon in w._settings_icons.values()))

    def test_cache_maintenance_uses_settings_confirmation_and_drains_before_disposal(self):
        from channels_dvr.cache_lifecycle import GUIDE, RECORDINGS, RESET_ALL, RESET_GUIDE
        from channels_dvr.guide_disk_cache import GuideDiskCache
        from channels_dvr.recording_search_store import open_store

        w = self.w
        profile = Path(self.profile.name)
        protected = {name: profile / name for name in ('settings.xml', 'favourites.xml', 'guide-sync-report.txt')}
        for name, path in protected.items():
            path.write_bytes(name.encode())
        w._recording_ui._programme_profile = lambda: self.profile.name
        guide = GuideDiskCache(self.profile.name)
        guide.publish_block('a' * 64, 1799992800, (), 1799992800)
        with open_store(self.profile.name):
            pass
        before = (profile / GUIDE).read_bytes(), (profile / RECORDINGS).read_bytes()

        self.settings_group('maintenance')
        self.assertEqual({row.label for row in w._rows() if row.id.startswith('cache.')},
                         {'Clear Guide Cache', 'Clear All Hub Caches'})
        w._playback_ui.cancel = Mock()
        for code in ('cache.clear_guide', 'cache.clear_all'):
            self.click(self.hits('row')[(code,)])
            self.assertEqual(self.dialog.yesno.call_args.kwargs['defaultbutton'], self.gui.DLG_YESNO_NO_BTN)
            self.assertEqual(((profile / GUIDE).read_bytes(), (profile / RECORDINGS).read_bytes()), before)
        self.assertFalse((profile / RESET_GUIDE).exists() or (profile / RESET_ALL).exists())

        self.dialog.yesno.return_value = True
        w._guide_runtime._disk_cache = SimpleNamespace(busy=True, cancel=Mock())
        self.click(self.hits('row')[('cache.clear_guide',)])
        self.assertTrue((profile / RESET_GUIDE).exists())
        self.assertEqual((profile / GUIDE).read_bytes(), before[0])
        w._guide_runtime._disk_cache.cancel.assert_called()
        w._guide_runtime._disk_cache.busy = False

        def drained():
            deadline = monotonic() + 2
            while w._cache_maintenance._task is not None and monotonic() < deadline:
                w.process_pending()
                sleep(.01)
            self.assertIsNone(w._cache_maintenance._task)

        drained()
        self.assertFalse((profile / GUIDE).exists())
        self.assertEqual((profile / RECORDINGS).read_bytes(), before[1])
        self.assertFalse((profile / RESET_GUIDE).exists())
        guide.publish_block('a' * 64, 1799992800, (), 1799992800)
        self.click(self.hits('row')[('cache.clear_all',)])
        drained()
        self.assertFalse(any((profile / name).exists() for name in (GUIDE, RECORDINGS, RESET_ALL)))
        w._playback_ui.cancel.assert_not_called()
        self.assertEqual({name: path.read_bytes() for name, path in protected.items()},
                         {name: name.encode() for name in protected})

    def test_live_inputstream_setup_requires_an_explicit_current_choice(self):
        def report(status):
            if status == 'missing':
                return json.dumps({'id': 1, 'error': {'code': -32602}})
            if status == 'unknown':
                return 'private malformed SDK response'
            return json.dumps({'id': 1, 'result': {'addon': {
                'addonid': addon_id, 'enabled': status == 'enabled'}}})

        w = self.w
        self.settings_group('maintenance')
        for addon_id, command in (('inputstream.ffmpegdirect', 'playback.timeshift_setup'),
                                  ('inputstream.adaptive', 'playback.adaptive_setup')):
            setup_tile = self.hits('row')[(command,)]
            for status, choice, after, expected in (
                ('enabled', 1, 'enabled', 'Addon.OpenSettings'),
                ('disabled', 1, 'disabled', 'EnableAddon'),
                ('missing', 1, 'missing', 'InstallAddon'),
                ('disabled', 0, None, None),
                ('missing', -1, None, None),
                ('unknown', 1, None, None),
                ('missing', 1, 'disabled', None),
            ):
                with self.subTest(addon_id=addon_id, status=status, choice=choice, after=after):
                    self.dialog.select.reset_mock()
                    self.dialog.ok.reset_mock()
                    self.dialog.select.return_value = choice
                    rpc = Mock(side_effect=[report(status), report(after)])
                    builtin = Mock()
                    with patch.object(self.adapter.xbmc, 'executeJSONRPC', rpc, create=True), \
                            patch.object(self.adapter.xbmc, 'executebuiltin', builtin, create=True):
                        self.click(setup_tile)
                    self.assertEqual(rpc.call_count, 1 if after is None else 2)
                    for invocation in rpc.call_args_list:
                        query = json.loads(invocation.args[0])
                        self.assertEqual(query['method'], 'Addons.GetAddonDetails')
                        self.assertEqual(query['params'], {'addonid': addon_id, 'properties': ['enabled']})
                    if expected:
                        builtin.assert_called_once_with(f'{expected}({addon_id})', True)
                    else:
                        builtin.assert_not_called()
                    self.assertNotIn('private malformed', str(self.dialog.ok.mock_calls))
                    w._addon.setSettingBool.assert_not_called()
                    w._addon.setSettingString.assert_not_called()
                    self.assertEqual(w.getFocusId(), CONTENT)

    def test_layouts_startup_and_developer_gate_are_owned_by_settings(self):
        from channels_dvr import list_layout_picker
        w = self.w
        w._addon.setSettingString.return_value = True
        for view in ('Recordings', 'DVR'):
            self.enter(view)
            self.assertIsNone(command_label(w, 'appearance.library'))
            self.assertIsNone(command_label(w, 'connection.refresh'))
        self.settings_group('appearance')
        for lane, alternate, encoded in (('library', 'posters', 'posters|details|details'),
                                         ('scheduled', 'compact', 'details|compact|details'),
                                         ('passes', 'compact', 'details|details|compact')):
            code = 'appearance.' + lane
            with patch.object(list_layout_picker, 'choose', return_value=alternate) as choose:
                self.click(self.hits('row')[(code,)])
                choose.assert_called_once_with(w, 'details', alternate)
                w._addon.setSettingString.assert_called_with('hub_list_layouts', encoded)
            self.assertEqual((w._rows()[w._selected_position(w._rows())].id, w.getFocusId()), (code, CONTENT))
        self.dialog.select.return_value = 1
        self.click(self.hits('row')[('appearance.startup',)])
        w._addon.setSettingString.assert_called_with('hub_startup_view', 'Guide')
        self.action(NAV_BACK)
        self.assertEqual(w._rows()[w._selected_position(w._rows())].id, 'settings.appearance')
        self.settings_group('maintenance')
        self.assertIn(('developer.menu',), self.hits('row'))
        w._addon.getSettingBool = lambda key: False
        w.render()
        self.assertNotIn(('developer.menu',), self.hits('row'))
        self.assertFalse(execute_command(w, self.gui, 'developer.menu'))

    def test_connected_source_tools_live_under_settings_and_cancel_returns_to_tile(self):
        self.w, publish, stations = self.source_filter_window({'server_origin': '192.0.2.10'})
        w = self.w
        publish(stations)
        for moved in ('guide.origin_labels', 'guide.channel_preferences', 'sources.inspect'):
            self.assertIsNone(command_label(w, moved))
        self.settings_group('sources')
        self.dialog.select.return_value = 2
        self.click(self.hits('row')[('guide.source',)])
        self.assertEqual(w.guide.channels, stations[1:])
        self.assertEqual((w._route.settings_group, w.getFocusId()), ('settings.sources', CONTENT))
        self.dialog.select.return_value = -1
        w._addon.setSettingString.reset_mock()
        self.click(self.hits('row')[('guide.channel_preferences',)])
        self.assertEqual(self.dialog.select.call_args.args[1],
                         [f'1 {c.name} · {w.guide.projection.source_label(c.key)}' for c in stations])
        w._addon.setSettingString.assert_not_called()
        self.assertEqual(w._rows()[w._selected_position(w._rows())].id, 'guide.channel_preferences')
        self.action(NAV_BACK)
        self.assertEqual(w._rows()[w._selected_position(w._rows())].id, 'settings.sources')


    def test_recordings_tree_and_search_return_to_exact_logical_parent(self):
        self.seed()
        self.enter('Recordings')
        w = self.w
        show = w.library.rows()[1].id
        self.click(self.hits('row')[(show,)])
        self.assertEqual(w.library.depth, 1)
        season = w.library.selected.id
        self.click(CONTENT)
        self.assertEqual(w.library.depth, 2)
        episode = w.library.selected.id
        bookmark = w.library.bookmark()
        self.click(303)
        self.assertEqual((w._route, w.getFocusId()), (Route('Search', 'Recordings'), 306))
        self.assertEqual(w._search_ui.category, SearchCategory.RECORDINGS)
        self.dialog.select.return_value = 0
        self.dialog.input.return_value = 'chapter'
        self.click(306)
        hit = w.search_selection
        self.assertIsInstance(hit, RecordingId)
        self.click(DETAILS)
        self.assertEqual((w.search_query, w.search_selection), ('chapter', hit))
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Recordings'), 303))
        self.assertEqual(w.library.bookmark(), bookmark)
        self.assertEqual(w.library.selected.id, episode)
        for depth, identity in ((1, season), (0, show)):
            self.action(NAV_BACK)
            self.assertEqual((w.library.depth, w.library.selected.id), (depth, identity))
        self.action(NAV_BACK)
        self.assertEqual((w.view, w.getFocusId()), ('Dashboard', 202))

    def test_recordings_search_back_restores_valid_ancestor_when_season_disappears(self):
        repo = self.seed()
        w = self.w
        source = repo.recordings[0]
        surviving = replace(source, id='another-season', season=2)
        repo.recordings = (source, surviving)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        self.enter('Recordings')
        show = w.library.selected.id
        self.click(CONTENT)
        self.click(CONTENT)
        self.assertEqual((w.library.depth, w.library.selected_recording()), (2, source))
        self.click(303)
        self.assertEqual(w._route, Route('Search', 'Recordings'))

        repo.recordings = (surviving,)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.library.update(repo.recordings)
        w.focus_id = max(SEARCH_TABS)  # Back follows the route even from a category.
        self.post_action(NAV_BACK)
        self.post_action(NAV_BACK)  # Captured in Search, so it cannot also pop the Library route.
        w.process_pending()
        self.assertEqual((w._route, w.library.depth, w.getFocusId()),
                         (Route('Recordings'), 1, 303))
        self.assertEqual(w.library.selected.children[0].id, repr(
            (surviving.namespace, surviving.provenance, surviving.id)))
        w.focus_id = SOURCE
        self.action(NAV_BACK)
        self.assertEqual((w.library.depth, w.library.selected.id), (0, show))
        w.focus_id = 224
        self.action(NAV_BACK)
        self.assertEqual((w.view, w.getFocusId()), ('Dashboard', 202))
        w._playback_ui.request.assert_not_called()
        w._recording_ui.request.assert_not_called()

    def test_recordings_search_back_falls_to_root_when_the_show_disappears(self):
        repo = self.seed()
        w = self.w
        original = repo.recordings[0]
        other = replace(original, id='same-title-file', show_id='different-show')
        repo.recordings = (original,)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        self.enter('Recordings')
        self.click(CONTENT)
        self.click(CONTENT)
        self.assertEqual(w.library.selected_recording(), original)
        self.action(LEFT)
        for _ in range(6):
            if w.getFocusId() == 303:
                break
            self.action(RIGHT)
        self.assertEqual(w.getFocusId(), 303)
        self.click(303)
        self.assertEqual(w._route, Route('Search', 'Recordings'))

        repo.recordings = (other,)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.library.update(repo.recordings)
        self.action(BACK)
        self.assertEqual((w._route, w.library.depth, w.getFocusId()), (Route('Recordings'), 0, 303))
        self.assertIsNone(w.library.selected_recording())
        self.action(BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Dashboard'), 202))
        w._playback_ui.request.assert_not_called()

    def test_recordings_tabs_and_local_controls_have_reachable_distinct_native_ids(self):
        self.seed()
        self.enter('Recordings')
        w = self.w
        self.assertEqual([w.controls[i].properties['setLabel'][0] for i in RECORDINGS_TABS],
                         ['Recent', w.t('recordings_active_tab', tab='TV Shows'), 'Movies', 'All', 'Continue Watching'])
        self.assertEqual(w.getFocusId(), CONTENT)
        self.action(LEFT)
        self.assertEqual(w.getFocusId(), 221)  # Active TV Shows tab.
        self.action(LEFT)
        self.assertEqual(w.getFocusId(), 220)
        w.onClick(w.getFocusId())  # Remote Select on the focused native tab.
        w.process_pending()
        self.assertEqual((w.library.mode, w.getFocusId()), ('Recent', 220))
        self.action(DOWN)
        self.action(RIGHT)
        self.assertEqual(w.getFocusId(), SOURCE)  # No walk to the last row.
        self.assertEqual(w.controls[SOURCE].properties['setPosition'][1], 242)
        self.action(DOWN)
        self.assertEqual(w.getFocusId(), CONTENT)
        self.action(RIGHT)
        self.assertEqual(w.getFocusId(), SOURCE)
        self.dialog.select.return_value = 2
        w.onClick(w.getFocusId())
        w.process_pending()
        self.assertEqual((w.library.provenance_filter, len(w.library.rows())), ('import', 2))
        self.action(RIGHT)
        self.assertEqual(w.getFocusId(), SORT)
        self.dialog.select.return_value = 0
        w.onClick(w.getFocusId())
        w.process_pending()
        self.assertEqual(w.library.sort_order, 'title')
        self.assertIn(w.t('recordings_title'), w.library.breadcrumb)
        self.click(222)
        self.assertEqual((w.library.mode, len(w.library.rows())), ('Movies', 1))
        self.click(223)
        self.assertEqual((w.library.mode, len(w.library.rows())), ('All', 2))
        self.assertEqual(w._chrome.capture(224).command, 'recording.tab.continue')
        for _ in range(5):
            if w.getFocusId() == 303:
                break
            self.action(RIGHT)
        self.assertEqual(w.getFocusId(), 303)
        self.click(303)
        self.assertEqual(w._search_ui.category, SearchCategory.RECORDINGS)
        self.action(NAV_BACK)
        self.assertEqual((w.library.mode, w.library.provenance_filter, w.getFocusId()), ('All', 'import', 303))
        self.enter('Guide')
        for ident in (*RECORDINGS_TABS, *DVR_TABS, SOURCE, SORT, 224):
            self.assertIsNone(w._chrome.capture(ident))
            self.assertEqual(w.controls[ident].properties['setEnabled'], (False,))
            self.assertEqual(w.controls[ident].properties['setVisible'], (False,))
        w._playback_ui.request.assert_not_called()
        w._recording_ui.request.assert_not_called()
        w._save_development.assert_not_called()
        w._metadata_loader.request.assert_not_called()

    def test_continue_watching_withdraws_expired_row_without_user_input(self):
        self.w, _, _, config, publish = self.pending_hub_startup('Recordings')
        w = self.w
        recording = Recording('saved', 'Saved episode', 'Show', 1, 1, False, 1000, 900,
                              namespace=config.namespace, provenance='dvr', continue_position=68)
        publish(additional_recordings=(recording,))
        w.process_pending()
        self.click(224)
        self.assertEqual(w.library.selected_recording(), recording)
        self.assertTrue(self.hits('row'))

        w._live_session._clock = lambda: 3901
        w._status_tick = None
        w.process_pending()
        self.assertFalse(self.hits('row'))
        self.assertEqual(w.controls[113].properties['setLabel'], (w.t('recordings_progress_unavailable'),))
        w._playback_ui.request.assert_not_called()

    def test_wheel_scrolls_guide_and_recordings_without_opening_or_moving_focus(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        w._show_event_details = Mock()
        w.focus_id = next(iter(self.hits('cell').values()))
        w.focus_writes.clear()
        selection = w.guide.selection
        self.action(WHEEL_DOWN)
        self.assertNotEqual(w.guide.selection.channel, selection.channel)
        self.assertEqual(w.guide.selection.anchor, selection.anchor)
        self.action(WHEEL_UP)
        self.assertEqual(w.guide.selection, selection)
        self.assertFalse(w.focus_writes)
        w._show_event_details.assert_not_called()

        self.enter('Recordings')
        self.click(223)  # All
        w.library.move(5)
        w.render()
        hit = self.hits('row')[(w.library.selected.id,)]
        w.focus_id = hit
        w.focus_writes.clear()
        self.action(WHEEL_DOWN)
        self.assertEqual((w.library.position, w.library.top), (6, 6))
        self.assertIsNone(w._chrome.capture(hit))
        self.action(WHEEL_UP)  # The native focus ID still refers to the retired hit.
        self.assertEqual((w.library.position, w.library.top), (5, 0))
        self.assertFalse(w.focus_writes)
        self.dialog.textviewer.assert_not_called()

    def test_recordings_reject_queued_and_mid_transition_clicks_and_stale_chooser(self):
        self.seed()
        self.enter('Recordings')
        w = self.w
        old_hit = next(iter(self.hits('row').values()))
        w.focus_id = 220
        render = w.render

        def render_with_input():
            self.assertTrue(w._dispatcher.modal_active)
            render()
            self.post_action(NAV_BACK)
            w.onClick(222)  # Callback during the repaint, even after native publication.

        with patch.object(w, 'render', side_effect=render_with_input):
            w.onClick(220)
            w.onClick(old_hit)
            self.post_action(NAV_BACK)
            w.process_pending()
        w.process_pending()
        self.assertEqual((w.view, w.library.mode, w.library.depth), ('Recordings', 'Recent', 0))
        self.assertNotIn(old_hit, w.controls)
        self.dialog.textviewer.assert_not_called()

        def moved_during_chooser(*args, **kwargs):
            w.library.set_mode('Movies')
            return 2  # Oldest; stale for the new tab.

        self.dialog.select.side_effect = moved_during_chooser
        self.click(SORT)
        self.assertEqual((w.library.mode, w.library.sort_order), ('Movies', 'title'))
        self.dialog.select.side_effect = None
        w.render()
        self.dialog.select.return_value = -1
        self.click(SOURCE)
        self.assertEqual((w.getFocusId(), w.library.provenance_filter), (SOURCE, 'all'))

    def test_recordings_partial_and_removed_row_refresh_never_retarget_mouse(self):
        repo = self.seed()
        self.enter('Recordings')
        w = self.w
        self.click(223)  # All
        self.action(DOWN)
        self.action(PAGE_DOWN)
        self.assertEqual((w.library.position, w.library.top), (6, 6))
        row = w.library.rows()[8]
        hit = self.hits('row')[(row.id,)]
        self.assertEqual(w.controls[hit].args[:4], (80, 475, 1760, 72))
        self.click(hit)
        self.dialog.textviewer.assert_called_once_with(row.label, row.detail)
        self.click(220)
        self.click(223)
        self.assertEqual((w.library.selected.id, w.library.top), (row.id, 6))

        w.data_session.choose('partial')
        w.render()
        self.assertEqual(w.library.selected.id, row.id)  # Retained accepted snapshot, not the partial page.
        self.assertIn(w.t('live_partial'), w._current_data().banner)
        self.assertEqual(w.controls[114].properties['setLabel'], ('',))
        stale = self.hits('row')[(row.id,)]
        repo.recordings = tuple(r for r in repo.recordings if r != w.library.selected_recording())
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.focus_id = CONTENT
        w.focus_writes.clear()
        w.onClick(stale)  # Current data changed but native targets have not been repainted.
        w.process_pending()
        self.dialog.textviewer.assert_called_once()
        w.render()
        self.assertEqual((w.library.position, w.library.top), (7, 5))
        self.assertIsNone(w._chrome.capture(stale))
        self.assertNotIn((row.id,), self.hits('row'))
        self.assertEqual(w.focus_writes, [])
        w.data_session.choose('empty')
        w.render()
        self.assertEqual((w.library.selected, w.library.position, w.library.top), (None, 0, 0))
        self.assertFalse(self.hits('row'))
        self.assertEqual(w.controls[112].properties['setLabel'], (w.library.breadcrumb,))
        self.assertIn(w.t('recordings_all'), w.library.breadcrumb)
        w._playback_ui.request.assert_not_called()

    def test_recordings_disconnect_hides_breadcrumb_while_retirement_is_busy(self):
        self.seed()
        self.enter('Recordings')
        w = self.w
        self.click(CONTENT)  # Synthetic Atlas (DVR)
        self.click(CONTENT)  # Season 1
        library = w.library
        breadcrumb = library.breadcrumb
        self.assertIn('Synthetic Atlas', breadcrumb)
        self.assertTrue(breadcrumb.endswith('Season 1'))
        self.assertEqual(w.controls[112].properties['setLabel'], (breadcrumb,))
        hit = next(iter(self.hits('row').values()))

        with patch.object(w._metadata_loader, 'offer_retirement', return_value=None) as offer:
            w._close_demo()
            w.onClick(hit)  # Old hit arrives before the blocked view has repainted.
            w.process_pending()
        offer.assert_called_once()
        self.assertIs(w.library, library)
        self.assertEqual(w.library.breadcrumb, breadcrumb)
        self.assertEqual(w.controls[112].properties['setLabel'], (
            w.t('empty_view', view=w.t('recordings'), status=w.t('not_connected')),))
        self.assertFalse(self.hits('row'))
        self.dialog.textviewer.assert_not_called()
        w._playback_ui.request.assert_not_called()

    def test_entering_demo_revokes_series_before_live_eligibility_changes(self):
        w = self.w
        config = object()
        w._saved_config = lambda: config
        w._development_config = config
        w._live_session = object()
        w._addon.getSettingBool = lambda _: True
        config_at_close = []
        close = Mock(side_effect=lambda: config_at_close.append(w._recording_ui._current_config()))
        w._series_ui = SimpleNamespace(close=close)

        def enter_demo_mode(kind):
            self.assertEqual(kind, 'normal')
            close.assert_called_once_with()
            self.assertTrue(w.transient_demo_mode)
            self.assertIsNone(w._recording_ui._current_config())

        with patch.object(w._guide_runtime, 'mode', side_effect=enter_demo_mode) as mode, patch.object(self.adapter, 'enter'):
            w._open_demo()
        mode.assert_called_once_with('normal')
        self.assertEqual(config_at_close, [config])
        w._save_development.assert_not_called()

    def test_deferred_live_source_switch_withdraws_old_recordings_and_scheduled_rows(self):
        self.seed()
        w = self.w
        library, repository = w.library, w.repository
        old = SimpleNamespace(loading=False, incarnation=object(), _generation=1, _catalog_epoch=1,
                              jobs=Mock(side_effect=w.data_session.jobs),
                              recordings=Mock(side_effect=w.data_session.recordings))
        w._live_session = old
        w.transient_demo_mode = False
        self.enter('DVR')
        self.assertTrue(self.hits('row'))
        self.enter('Recordings')
        hit = next(iter(self.hits('row').values()))
        w._guide_runtime.result = object()  # Still held by the old source's retirement.
        w._series_ui = SimpleNamespace(close=Mock(), poll=Mock())
        w._series_ui.close.side_effect = lambda: self.assertIsNone(w._guide_runtime._mode)
        w._guide_runtime.mode('live', SimpleNamespace(namespace='different-source'))
        w._series_ui.close.assert_called_once()
        w._series_ui.close.side_effect = None
        old.jobs.reset_mock()
        old.recordings.reset_mock()
        self.click(hit)  # Retired logically even before repaint removes the native hit.
        for view in ('Recordings', 'DVR'):
            with self.subTest(view=view):
                self.enter(view)
                self.assertTrue(w._current_data().loading)
                self.assertFalse(w._current_data().can_browse)
                self.assertEqual(w._rows(), ())
                self.assertIsNone(w._chrome.capture(CONTENT))
                self.assertFalse(self.hits('row'))
        self.assertIs(w._live_session, old)
        self.assertIs(w.library, library)
        self.assertIs(w.repository, repository)
        old.jobs.assert_not_called()
        old.recordings.assert_not_called()
        self.dialog.textviewer.assert_not_called()

    def test_recordings_play_is_explicit_and_stale_or_ineligible_intent_cannot_dispatch(self):
        self.seed()
        w = self.w
        data = w.data_session.recordings()
        w.transient_demo_mode = False
        w._live_session = SimpleNamespace(loading=False, incarnation=object(), _generation=1,
                                          _catalog_epoch=object(), recordings=lambda: data)
        w._development_config = config = SimpleNamespace(namespace='synthetic')
        w._saved_config = lambda: config
        w._addon.getSettingBool = lambda _: True
        w._playback_ui.request = Mock()  # Observation only; never submit to the real worker.
        self.enter('Recordings')
        self.assertIsNone(w._chrome.capture(301))  # A show folder is not playable.
        self.click(220)
        self.assertEqual(w.library.selected_recording().provenance, 'dvr')
        stale = w._chrome.capture(301)
        self.assertIsNotNone(stale)
        self.click(301)
        w._playback_ui.request.assert_called_once()
        w._playback_ui.request.reset_mock()

        w.focus_id = 223
        w.onClick(223)
        w.onClick(301)
        w.process_pending()
        self.assertEqual(w.library.mode, 'All')
        self.assertFalse(w._chrome.click(stale, self.gui))
        self.assertIsNotNone(w._chrome.capture(301))
        data = replace(data, state=DataState.PARTIAL)
        self.click(301)  # A partial refresh disqualifies Play before the repaint.
        w.render()
        self.assertIsNone(w._chrome.capture(301))
        self.assertTrue(self.hits('row'))
        data = replace(data, state=DataState.READY)
        self.dialog.select.return_value = 2  # Imported media: details only.
        self.click(SOURCE)
        self.assertEqual(w.library.selected_recording().provenance, 'import')
        self.assertIsNone(w._chrome.capture(301))
        w._playback_ui.request.assert_not_called()

    def playback_fixture(self, view='Recordings', *, developer=False):
        self.seed()
        w = self.w
        data = w.data_session.recordings()
        w.transient_demo_mode = False
        w._live_session = SimpleNamespace(loading=False, incarnation=object(), _generation=1,
                                          _catalog_epoch=object(), recordings=lambda: data,
                                          guide=w.data_session.guide, jobs=w.data_session.jobs)
        w._development_config = config = SimpleNamespace(namespace='synthetic')
        w._saved_config = lambda: config
        w._addon.getSettingBool = lambda key: (key == 'development_metadata_enabled'
                                             or key == 'ShowDeveloperTools' and developer)
        w._dashboard_ui.poll = Mock(return_value=False)
        worker = Mock(submit=Mock(return_value=True), poll=Mock(return_value=None))
        start = Mock()

        def handoff(descriptor, *, admit, windowed):
            if admit() is not True:
                return False
            start(descriptor)
            self.assertFalse(admit())  # existing final lease cannot be consumed twice
            return True

        player = Mock(handoff=Mock(side_effect=handoff), poll=Mock(return_value=()),
                      recording_readback=Mock(return_value=None))
        w._playback_ui = PlaybackUI(w, worker_factory=lambda binding: worker,
                                   player_factory=lambda assert_owner: player, clock=lambda: 10.0)
        if view == 'Guide':
            w._guide_runtime.presentation = lambda data: data
            ready = patch.object(type(w._guide_runtime), 'ready', True)
            ready.start()
            self.addCleanup(ready.stop)
        self.enter(view)
        if view == 'Recordings':
            self.click(220)  # Recent leaf, not a show folder.
            self.assertEqual(w._chrome.capture(301).command, 'playback.play')
        return worker, player, start

    @staticmethod
    def prepare_playback_result(worker, **changes):
        selection, attempt = worker.submit.call_args.args
        scope = LiveProviderScope('2026.10.24.0621', 'ANY') if selection.kind == 'live' else None
        descriptor = PlaybackDescriptor(selection, 'fixture://' + attempt, 'video/mp2t', attempt, 10.0,
                                        resolved_label='Fixture station', live_scope=scope)
        descriptor = replace(descriptor, **changes)
        worker.poll.return_value = PlaybackResult(selection, attempt, descriptor)
        return descriptor

    def watch_live_fixture(self, *, developer=False):
        worker, player, start = self.playback_fixture('Guide', developer=developer)
        self.click(CONTENT)
        self.assertEqual(self.w.getFocusId(), GUIDE_WATCH)
        self.click(GUIDE_WATCH)
        worker.submit.assert_called_once()
        return worker, player, start

    def guide_pane_fixture(self):
        worker, player, start = self.playback_fixture('Guide')
        w = self.w
        w.utc_now = lambda: w.repository.now
        w._addon.getSettingBool = lambda key: (True if key == 'development_metadata_enabled'
                                                else key == 'guide_ok_watch_live')
        self.publish_search_guide(w.repository)
        w._guide_runtime.selected = type(w._guide_runtime).selected.__get__(w._guide_runtime)
        w._show_event_details = Mock()
        w.render()
        event = w.selected_indexed_event()
        self.assertIsNotNone(event)
        self.assertIn((event.channel, event.id, event.start), self.hits('cell'))
        worker.submit.assert_not_called()
        return worker, player, start

    def test_partial_recording_can_play_but_not_resume_and_refresh_revokes_lease(self):
        w = self.w
        worker, player, start = self.playback_fixture()
        initial = w._live_session.recordings()
        selected = w.library.selected_recording()
        partial = replace(initial, state=DataState.PARTIAL, stale=True, items=tuple(
            replace(row, progress_program='fixture-programme') if row == selected else row
            for row in initial.items))
        w._live_session.recordings = lambda: partial
        w.library.update(partial.items)
        w.render()
        self.assertEqual(w._chrome.capture(301).command, 'playback.play')
        self.assertIsNone(command_label(w, 'playback.resume'))
        w._playback_ui.request(self.gui, resume=True)
        worker.submit.assert_not_called()
        self.click(301)
        self.assertTrue(worker.submit.call_args.args[0].partial)
        descriptor = self.prepare_playback_result(worker)
        w.process_pending()
        start.assert_called_once_with(descriptor)
        worker.poll.return_value = None
        self.click(301)
        self.prepare_playback_result(worker)
        w._live_session.recordings = lambda: replace(partial, state=DataState.OUTAGE)
        w.process_pending()
        start.assert_called_once_with(descriptor)

    def test_playback_windowed_setting_is_read_only_at_single_handoff(self):
        for value in (False, True, 'true', RuntimeError('setting unavailable')):
            with self.subTest(value=value):
                self.w = w = self.window()
                worker, player, start = self.playback_fixture()

                def get_setting(key):
                    if key == 'playback_start_windowed':
                        if isinstance(value, Exception):
                            raise value
                        return value
                    return key == 'development_metadata_enabled'

                w._addon.getSettingBool = Mock(side_effect=get_setting)
                w.render()
                self.click(301)
                self.assertFalse(any(c.args == ('playback_start_windowed',)
                                     for c in w._addon.getSettingBool.call_args_list))
                descriptor = self.prepare_playback_result(worker)
                focus, route = w.getFocusId(), w._route
                w.process_pending()
                w.process_pending()
                start.assert_called_once_with(descriptor)
                self.assertIs(player.handoff.call_args.kwargs['windowed'], value is True)
                self.assertEqual(sum(c.args == ('playback_start_windowed',)
                                     for c in w._addon.getSettingBool.call_args_list), 1)
                self.assertEqual(w.getFocusId(), focus)
                self.assertIs(w._route, route)
                if value is True:
                    w.focus_id = CONTENT
                    w.onInit()
                    w.process_pending()
                    self.assertEqual(w.getFocusId(), CONTENT)

    def test_fullscreen_recording_remembers_play_once_for_the_same_selection(self):
        for intervening in ('none', 'input', 'snapshot'):
            with self.subTest(intervening=intervening):
                self.w = w = self.window()
                worker, player, start = self.playback_fixture()
                row = w.library.selected.id
                self.click(301)
                descriptor = self.prepare_playback_result(worker)
                w.process_pending()
                if intervening == 'input':
                    self.action(LEFT)
                elif intervening == 'snapshot':
                    w._live_session._catalog_epoch = object()

                # Native WindowXML reapplies its default focus before onInit.
                w.focus_id = CONTENT
                w.onInit()
                w.process_pending()
                self.assertEqual(w.library.selected.id, row)
                self.assertEqual(w.getFocusId(), 301 if intervening == 'none' else CONTENT)
                w.focus_id = CONTENT
                w.onInit()
                w.process_pending()
                self.assertEqual(w.getFocusId(), CONTENT)
                start.assert_called_once_with(descriptor)
                player.handoff.assert_called_once()

    def test_fullscreen_live_return_restores_watch_pane_on_same_airing(self):
        worker, player, start = self.watch_live_fixture()
        w = self.w
        airing = w.guide.bookmark()
        self.dialog.yesno.return_value = True
        self.prepare_playback_result(worker)
        w.process_pending()
        self.assertEqual(worker.submit.call_count, 2)
        descriptor = self.prepare_playback_result(worker)
        w.process_pending()
        w.focus_id = CONTENT
        w.onInit()
        w.process_pending()
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (GUIDE_WATCH, airing))
        self.action(NAV_BACK)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, airing))
        start.assert_called_once_with(descriptor)
        player.handoff.assert_called_once()

    def test_recording_method_is_opt_in_on_the_existing_play_button(self):
        valid_root = '/mnt/fixture-recordings'
        cases = (('', valid_root, ''), ('streaming', valid_root, ''),
                 ('unknown', valid_root, ''), ('direct_file', '', ''),
                 ('direct_file', valid_root, valid_root))
        for method, root, expected in cases:
            with self.subTest(method=method, root=root):
                self.w = w = self.window()
                worker, player, start = self.playback_fixture()
                values = {'recording_playback_method': method, 'recordings_root': root}
                w._addon.getSettingString = Mock(side_effect=lambda key: values.get(key, ''))
                w.render()
                self.assertEqual(w._chrome.capture(301).command, 'playback.play')
                worker.submit.assert_not_called()
                self.click(301)
                worker.submit.assert_called_once()
                self.assertEqual(worker.submit.call_args.kwargs, {'recordings_root': expected})
                self.assertEqual(any(call.args == ('recordings_root',)
                                     for call in w._addon.getSettingString.call_args_list),
                                 method == 'direct_file')
                self.assertFalse(worker.submit.call_args.args[0].resume)
                descriptor = self.prepare_playback_result(
                    worker, **({'url': expected + '/TV/fixture.mpg', 'transport': 'native_file'}
                               if expected else {}))
                w.process_pending()
                w.process_pending()
                player.handoff.assert_called_once()
                start.assert_called_once_with(descriptor)
                self.dialog.notification.assert_not_called()

    def test_direct_file_fallback_notifies_once_without_losing_fullscreen_return_focus(self):
        worker, player, start = self.playback_fixture()
        w = self.w
        w._addon.getSettingString = lambda key: {
            'recording_playback_method': 'direct_file', 'recordings_root': '/mnt/fixture'}.get(key, '')
        self.click(301)
        descriptor = self.prepare_playback_result(worker)
        worker.poll.return_value = replace(worker.poll.return_value, direct_fallback=True)
        w.process_pending()
        w.process_pending()
        player.handoff.assert_called_once()
        start.assert_called_once_with(descriptor)
        self.dialog.notification.assert_called_once_with(w.t('playback'), w.t('recording_direct_fallback'),
                                                        time=4500, sound=False)
        w.focus_id = CONTENT  # Kodi resets the default focus on fullscreen return.
        w.onInit()
        w.process_pending()
        self.assertEqual(w.getFocusId(), 301)
        self.dialog.notification.assert_called_once()
        player.handoff.assert_called_once()

    def test_live_play_never_reads_recording_playback_settings(self):
        worker, _, _ = self.playback_fixture('Guide')
        w = self.w
        w._addon.getSettingString = Mock(side_effect=lambda key: {
            'recording_playback_method': 'direct_file', 'recordings_root': '/mnt/fixture'}.get(key, ''))
        self.click(CONTENT)
        self.click(GUIDE_WATCH)
        worker.submit.assert_called_once()
        self.assertEqual(worker.submit.call_args.args[0].kind, 'live')
        self.assertEqual(worker.submit.call_args.kwargs, {'recordings_root': ''})
        self.assertTrue({'recording_playback_method', 'recordings_root'}.isdisjoint(
            call.args[0] for call in w._addon.getSettingString.call_args_list))

    def test_watch_validates_hls_player_only_for_hls(self):
        worker, _, _ = self.playback_fixture('Guide')
        w = self.w
        prefs = {'live_stream_format': 'hls'}
        settings = Mock(side_effect=lambda key: prefs.get(key, ''))
        w._addon.getSettingString = settings
        for value in ('ffmpegdirect', 'Adaptive', True, None):
            with self.subTest(value=value):
                prefs['live_hls_player'] = value
                self.assertIsNone(w._playback_ui.selection(rebind=False))
                w._playback_ui.request(self.gui)
                worker.submit.assert_not_called()
        prefs['live_stream_format'] = 'ts'
        settings.reset_mock()
        self.assertEqual(w._playback_ui.selection(rebind=False).live_format, 'ts')
        self.assertNotIn('live_hls_player', [call.args[0] for call in settings.call_args_list])

    def test_recording_play_ignores_live_player_and_oldest_preferences(self):
        worker, _, start = self.playback_fixture()
        w = self.w
        for getter, settings in (
                ('getSettingString', {'live_stream_format': 'hls', 'live_hls_player': 'standard'}),
                ('getSettingBool', {'development_metadata_enabled': True, 'live_hls_start_oldest': True})):
            setattr(w._addon, getter, Mock(side_effect=lambda key, prefs=settings: prefs.get(key, '')))
        w.render()
        self.click(301)
        descriptor = self.prepare_playback_result(worker)
        w.process_pending()
        start.assert_called_once_with(descriptor)
        self.assertFalse(descriptor.selection.live_hls_start_oldest)
        self.assertTrue({'live_stream_format', 'live_hls_player', 'live_hls_start_oldest'}.isdisjoint(
            call.args[0] for getter in (w._addon.getSettingString, w._addon.getSettingBool)
            for call in getter.call_args_list))

    def test_guide_two_exact_mouse_hits_focus_details_for_the_clicked_airing(self):
        worker, player, _ = self.guide_pane_fixture()
        w = self.w
        original = w.selected_indexed_event()
        cells = self.hits('cell')
        other = next(event for event in w.repository.events
                     if event.channel != original.channel and airing_key(event) in cells)

        for event, exit_key in ((other, DOWN), (original, UP)):
            with self.subTest(airing=airing_key(event)):
                self.click(self.hits('cell')[airing_key(event)])
                self.assertEqual(w.getFocusId(), GUIDE_WATCH)
                self.assertIs(w.selected_indexed_event(), event)
                self.assertEqual(w.controls[TITLE].properties['setLabel'], (event.title,))
                self.assertTrue(any(label.properties.get('setLabel', ('',))[0].startswith('› ')
                                    for _, label in w.pool[:w._visible_count]))
                bookmark = w.guide.bookmark()
                self.action(exit_key)
                self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, bookmark))

        self.dialog.select.assert_not_called()
        self.dialog.ok.assert_not_called()
        self.dialog.yesno.assert_not_called()
        w._show_event_details.assert_not_called()
        w._recording_ui.request.assert_not_called()
        worker.submit.assert_not_called()
        player.handoff.assert_not_called()

    def test_guide_details_info_and_programme_actions_are_deliberate(self):
        worker, _, _ = self.guide_pane_fixture()
        w = self.w
        event = w.selected_indexed_event()
        bookmark = w.guide.bookmark()
        self.action(INFO)
        w._show_event_details.assert_called_once_with(event)
        self.assertEqual(w.getFocusId(), CONTENT)
        self.click(CONTENT)
        self.click(DETAILS)
        self.assertEqual(w._show_event_details.call_count, 2)
        self.assertEqual(w.getFocusId(), DETAILS)
        self.action(RIGHT)
        self.assertEqual(w.getFocusId(), 304)
        self.assertEqual(w.controls[GUIDE_MORE].properties['setLabel'], (w.t('guide_more_button'),))
        self.click(304)
        heading, labels = self.dialog.select.call_args.args
        self.assertEqual(heading, w.t('more'))
        self.assertNotIn(w.t('details'), labels)
        self.assertNotIn(w.t('watch_short'), labels)
        self.assertIn(w.t('search_programmes'), labels)
        self.assertIn(w.t('now'), labels)
        self.assertEqual(w.guide.bookmark(), bookmark)
        self.action(LEFT)
        self.assertEqual(w.getFocusId(), DETAILS)
        worker.submit.assert_not_called()
        w._recording_ui.request.assert_not_called()

    def test_guide_pane_refuses_a_menu_opened_on_the_previous_guide_publication(self):
        worker, _, _ = self.guide_pane_fixture()
        w = self.w
        def replace_publication(heading, labels):
            w._live_session._catalog_epoch = object()
            return labels.index(w.t('search_programmes'))
        self.dialog.select.side_effect = replace_publication
        self.click(CONTENT)
        self.action(RIGHT)
        self.click(304)
        self.assertEqual((w._route, w.getFocusId()), (Route('Guide'), 304))
        worker.submit.assert_not_called()
        w._show_event_details.assert_not_called()

    def test_guide_pane_contextual_search_focuses_search_and_back_restores_airing(self):
        worker, _, _ = self.guide_pane_fixture()
        w = self.w
        w._live_session.jobs = w.data_session.jobs
        w._live_session.accepts_index_origin = lambda product: True
        bookmark = w.guide.bookmark()
        self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('search_programmes'))
        self.click(CONTENT)
        self.action(RIGHT)
        self.click(304)
        self.assertEqual((w._route, w.getFocusId()), (Route('Search', 'Guide'), 306))
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Guide'), 304))
        self.action(NAV_BACK)
        self.assertEqual(w.getFocusId(), CONTENT)
        self.assertEqual(w.guide.bookmark(), bookmark)
        worker.submit.assert_not_called()

    def test_guide_ok_enters_pane_and_returns_without_moving_the_bookmark(self):
        worker, player, _ = self.guide_pane_fixture()
        w = self.w
        self.action(DOWN)
        self.action(RIGHT)
        bookmark = w.guide.bookmark()
        for raw_first, exit_key in ((True, UP), (False, DOWN), (True, BACK), (False, NAV_BACK)):
            with self.subTest(raw_first=raw_first, exit_key=exit_key):
                if raw_first:
                    self.post_action(self.gui.ACTION_SELECT_ITEM)
                w.onClick(CONTENT)
                if not raw_first:
                    self.post_action(self.gui.ACTION_SELECT_ITEM)
                w.process_pending()
                self.assertEqual((w.getFocusId(), w.guide.bookmark()), (GUIDE_WATCH, bookmark))
                self.action(LEFT)
                self.assertEqual((w.getFocusId(), w.guide.bookmark()), (GUIDE_MORE, bookmark))
                self.action(RIGHT)
                self.assertEqual((w.getFocusId(), w.guide.bookmark()), (GUIDE_WATCH, bookmark))
                self.action(exit_key)
                self.assertEqual((w.view, w.getFocusId(), w.guide.bookmark()), ('Guide', CONTENT, bookmark))
        self.dialog.select.assert_not_called()
        self.dialog.ok.assert_not_called()
        self.dialog.yesno.assert_not_called()
        w._show_event_details.assert_not_called()
        w._recording_ui.request.assert_not_called()
        worker.submit.assert_not_called()
        player.handoff.assert_not_called()

    def test_guide_action_rail_keeps_exact_right_to_left_order_and_skips_ineligible_buttons(self):
        worker, player, _ = self.guide_pane_fixture()
        w = self.w
        bookmark = w.guide.bookmark()
        w._guide_input.series_proof = Mock(return_value=object())
        w._guide_input.copy_proof = Mock(return_value=object())
        w._recording_ui.pane_action = Mock(return_value=SimpleNamespace(
            enabled=True, reason=None, job_id=None, label='recording'))
        self.click(CONTENT)
        self.assertEqual(w.getFocusId(), GUIDE_WATCH)
        right_to_left = (GUIDE_MORE, GUIDE_LIBRARY, GUIDE_EPISODES, DETAILS,
                         GUIDE_OTHER_TIMES, GUIDE_RECORD, GUIDE_WATCH)
        for expected in right_to_left:
            self.action(LEFT)
            self.assertEqual(w.getFocusId(), expected)
        for expected in (*reversed(right_to_left[:-1]), GUIDE_WATCH):
            self.action(RIGHT)
            self.assertEqual(w.getFocusId(), expected)
        w._guide_input.copy_proof.return_value = None
        w._recording_ui.pane_action.return_value.enabled = False
        w.render()
        for expected in (GUIDE_MORE, GUIDE_EPISODES, DETAILS, GUIDE_OTHER_TIMES, GUIDE_WATCH):
            self.action(LEFT)
            self.assertEqual(w.getFocusId(), expected)
        self.action(BACK)
        self.assertEqual((w.getFocusId(), w.guide.bookmark()), (CONTENT, bookmark))
        worker.submit.assert_not_called()
        player.handoff.assert_not_called()
        w._show_event_details.assert_not_called()

    def test_raw_activation_cancels_synthetic_traversal_without_onclick(self):
        for raw in (self.gui.ACTION_SELECT_ITEM, self.gui.ACTION_MOUSE_LEFT_CLICK):
            with self.subTest(raw=raw):
                self.w = w = self.window()
                self.seed()
                self.enter('Guide')
                w.focus_id = CONTENT
                w._large_exercise = SimpleNamespace(completed=3)
                with patch.object(self.adapter, 'tick_large'):
                    self.action(raw)
                self.assertIsNone(w._large_exercise)
                self.assertEqual(w.exercise_summary, w.t('traversal_stopped', completed=3, reason='input'))
                w._playback_ui.request.assert_not_called()

    def test_guide_ok_raw_select_cannot_replace_missing_or_stale_onclick(self):
        for captured in (False, True):
            with self.subTest(captured=captured):
                self.w = w = self.window()
                worker, player, _ = self.guide_pane_fixture()
                w.focus_id = CONTENT
                self.post_action(self.gui.ACTION_SELECT_ITEM)
                if captured:
                    w.onClick(CONTENT)
                    w._live_session._catalog_epoch = object()  # captured activation is now stale
                w.process_pending()
                self.assertEqual(w.getFocusId(), CONTENT)
                self.dialog.select.assert_not_called()
                worker.submit.assert_not_called()
                w._show_event_details.assert_not_called()
                self.dialog.yesno.assert_not_called()
                player.handoff.assert_not_called()

    def test_live_review_recheck_revokes_on_raw_activation_without_onclick(self):
        for raw in (self.gui.ACTION_SELECT_ITEM, self.gui.ACTION_MOUSE_LEFT_CLICK):
            with self.subTest(raw=raw):
                self.w = w = self.window()
                worker, player, _ = self.guide_pane_fixture()
                w._addon.getSettingBool = lambda key: key in ('development_metadata_enabled', 'ShowDeveloperTools')
                w.render()
                self.dialog.yesno.reset_mock()
                self.dialog.yesno.return_value = True
                w._playback_ui.request(self.gui)
                self.prepare_playback_result(worker)
                w.process_pending()
                self.dialog.yesno.assert_called_once()
                self.assertEqual(worker.submit.call_count, 2)
                self.post_action(raw)
                self.prepare_playback_result(worker)
                w.process_pending()
                self.assertEqual(w._playback_ui.state, 'selection_changed')
                player.handoff.assert_not_called()

    def test_watch_live_yes_does_not_survive_replaced_snapshot_with_same_airing(self):
        worker, player, _ = self.watch_live_fixture(developer=True)
        w = self.w
        self.dialog.yesno.return_value = True
        self.prepare_playback_result(worker)
        w.process_pending()
        self.assertEqual(worker.submit.call_count, 2)
        self.prepare_playback_result(worker)
        data = w._live_session.guide()
        replacement = tuple(list(data.items))
        self.assertIsNot(replacement, data.items)
        w._live_session.guide = lambda: replace(data, items=replacement)
        w.process_pending()
        self.assertEqual(w._playback_ui.state, 'selection_changed')
        player.handoff.assert_not_called()

    def test_playback_raw_action_before_or_after_click_keeps_one_exact_handoff(self):
        raw_buttons = (self.gui.ACTION_MOUSE_LEFT_CLICK, self.gui.ACTION_SELECT_ITEM)
        for raw, raw_first in ((button, first) for button in raw_buttons for first in (True, False)):
            with self.subTest(raw=raw, raw_first=raw_first):
                self.w = self.window()
                worker, player, start = self.playback_fixture()
                w = self.w
                w.focus_id = 301
                self.action(raw)  # raw action alone is never a Play command
                worker.submit.assert_not_called()
                if raw_first:
                    self.post_action(raw)
                w.onClick(301)
                if not raw_first:
                    self.post_action(raw)
                w.process_pending()
                worker.submit.assert_called_once()
                player.handoff.assert_not_called()
                self.assertEqual(w._playback_ui.state, 'preparing')
                self.post_action(raw)  # same non-command during an already pending read
                descriptor = self.prepare_playback_result(worker)
                self.assertEqual(descriptor.selection.identity.file_id, w.library.selected_recording().id)
                self.assertEqual(descriptor.selection.identity.namespace, w._development_config.namespace)
                w.process_pending()
                w.process_pending()  # even if a late result is returned again
                start.assert_called_once_with(descriptor)
                player.handoff.assert_called_once()
                self.assertEqual(w._playback_ui.state, 'handoff')

    def test_playback_newer_navigation_stop_and_even_stale_click_still_cancel(self):
        for newer in (RIGHT, self.gui.ACTION_STOP, 'stale-click'):
            with self.subTest(newer=newer):
                self.w = self.window()
                worker, player, _ = self.playback_fixture()
                w = self.w
                w.focus_id = 301
                w.onClick(301)
                self.post_action(self.gui.ACTION_MOUSE_LEFT_CLICK)
                if newer == 'stale-click':
                    w.onClick(9999)  # unknown target, but a separate actual click callback
                else:
                    self.post_action(newer)
                w.process_pending()
                worker.submit.assert_called_once()
                self.assertIsNone(w._playback_ui._pending)
                self.prepare_playback_result(worker)
                w.process_pending()
                player.handoff.assert_not_called()

    def test_playback_final_lease_rejects_input_during_item_preparation(self):
        worker, player, start = self.playback_fixture()
        self.click(301)
        self.prepare_playback_result(worker)
        handoff = player.handoff.side_effect

        def prepare_then_admit(descriptor, *, admit, windowed):
            self.post_action(self.gui.ACTION_STOP)
            return handoff(descriptor, admit=admit, windowed=windowed)

        player.handoff.side_effect = prepare_then_admit
        self.w.process_pending()
        player.handoff.assert_called_once()
        start.assert_not_called()
        self.assertEqual(self.w._playback_ui.state, 'handoff_refused')

    def test_playback_raw_only_click_cannot_authorize_after_foreground_loss(self):
        for during_prep in (False, True):
            with self.subTest(during_prep=during_prep):
                self.w = w = self.window()
                worker, player, start = self.playback_fixture()
                self.click(301)
                self.prepare_playback_result(worker)

                def leave_foreground():
                    self.front += 1
                    self.post_action(self.gui.ACTION_MOUSE_LEFT_CLICK)

                if during_prep:
                    handoff = player.handoff.side_effect

                    def prepare_then_admit(descriptor, *, admit, windowed):
                        leave_foreground()
                        return handoff(descriptor, admit=admit, windowed=windowed)

                    player.handoff.side_effect = prepare_then_admit
                else:
                    leave_foreground()
                try:
                    w.process_pending()
                    self.assertEqual(w._playback_ui.state,
                                     'handoff_refused' if during_prep else 'selection_changed')
                    self.assertEqual(player.handoff.call_count, int(during_prep))
                finally:
                    self.front = w._native_window
                w.process_pending()  # recovering foreground does not revive the old request
                start.assert_not_called()

    def test_playback_dialog_read_fails_closed_without_changing_navigation_ownership(self):
        worker, player, _ = self.playback_fixture()
        w = self.w
        for value in (12001, None, '9999', 9999.0, RuntimeError('dialog read failed')):
            with self.subTest(value=value):
                locks_at_read = []

                def dialog_id():
                    locks_at_read.append(w._dispatcher._lock.locked())
                    if isinstance(value, Exception):
                        raise value
                    return value

                with patch.object(self.gui, 'getCurrentWindowDialogId', side_effect=dialog_id) as read:
                    self.assertTrue(w._owns_input())  # the matching base window stays authoritative for navigation
                    read.assert_not_called()
                    self.click(301)
                    read.assert_called_once()
                self.assertEqual(locks_at_read, [False])
                w.process_pending()  # a clear dialog read cannot revive a refused request
                worker.submit.assert_not_called()
                player.handoff.assert_not_called()

    def test_unrelated_modal_blocks_playback_at_final_admission_with_same_base(self):
        worker, player, start = self.playback_fixture()
        w = self.w
        self.click(301)
        self.prepare_playback_result(worker)
        handoff = player.handoff.side_effect

        def prepare_then_admit(descriptor, *, admit, windowed):
            self.native_dialog = 12001
            self.assertEqual(self.front, w._native_window)
            return handoff(descriptor, admit=admit, windowed=windowed)

        player.handoff.side_effect = prepare_then_admit
        w.process_pending()
        self.assertEqual(w._playback_ui.state, 'handoff_refused')
        self.native_dialog = 9999
        w.process_pending()
        player.handoff.assert_called_once()
        start.assert_not_called()

    def test_new_pending_play_does_not_sample_or_publish_the_previous_player(self):
        worker, previous, _ = self.playback_fixture()
        w = self.w
        self.click(301)
        self.prepare_playback_result(worker)
        w.process_pending()
        previous.recording_readback.return_value = SimpleNamespace(value='recording_exact_video')
        self.assertIn('recording_exact_video', w._playback_ui.diagnostic_text())
        previous.recording_readback.reset_mock()
        previous.poll.reset_mock()
        previous.poll.return_value = ('stopped_observed',)

        self.click(301)
        previous.close.assert_called_once()
        self.assertIsNone(w._playback_ui.player)
        diagnostic = w._playback_ui.diagnostic_text()
        self.assertIn('preparing', diagnostic)
        self.assertNotIn('recording_exact_video', diagnostic)
        self.assertNotIn('stopped_observed', diagnostic)
        previous.recording_readback.assert_not_called()
        previous.poll.assert_not_called()

    def test_unknown_send_stays_distinct_from_advisory_callbacks_and_does_not_retry(self):
        worker, player, start = self.playback_fixture()
        handoff = player.handoff.side_effect
        player.handoff.side_effect = lambda descriptor, *, admit, windowed: (
            None if handoff(descriptor, admit=admit, windowed=windowed) is True else False)
        player.poll.return_value = ('error_observed',)
        player.recording_readback.return_value = SimpleNamespace(value='recording_player_idle')
        self.click(301)
        self.prepare_playback_result(worker)
        self.w.process_pending()
        self.w.process_pending()
        self.assertIn('handoff_unknown; recording_player_idle', self.w._playback_ui.diagnostic_text())
        start.assert_called_once()
        player.handoff.assert_called_once()
        self.dialog.ok.assert_not_called()

    def test_playback_pending_selection_keeps_exact_source_snapshot_view_and_position(self):
        for changed in ('source', 'items', 'view', 'position'):
            with self.subTest(changed=changed):
                self.w = w = self.window()
                worker, player, _ = self.playback_fixture()
                self.click(301)
                self.prepare_playback_result(worker)
                if changed == 'source':
                    w._live_session._catalog_epoch = object()
                elif changed == 'items':
                    data = w._current_data()
                    replacement = tuple(list(data.items))
                    self.assertEqual(replacement, data.items)
                    self.assertIsNot(replacement, data.items)
                    w._live_session.recordings = lambda: replace(data, items=replacement)
                elif changed == 'view':
                    self.enter('Settings')
                else:
                    before = w.library.position
                    w.library.move(1)
                    self.assertNotEqual(w.library.position, before)
                w.process_pending()
                player.handoff.assert_not_called()
                self.assertIsNone(w._playback_ui._pending)
                if changed == 'items':
                    self.assertEqual(w._playback_ui.state, 'selection_changed')
                if changed == 'source':
                    worker.close.assert_called_once()

    def test_watch_live_defaults_to_no_and_only_current_yes_gets_fresh_descriptor(self):
        for confirm, mapped_during_modal, replaced in (
                (False, None, False), (True, self.gui.ACTION_STOP, False),
                (True, self.gui.ACTION_MOUSE_LEFT_CLICK, False), (True, None, False), (True, None, True)):
            with self.subTest(confirm=confirm, mapped_during_modal=mapped_during_modal, replaced=replaced):
                self.w = w = self.window()
                worker, player, start = self.playback_fixture('Guide', developer=True)
                self.click(CONTENT)
                self.dialog.yesno.reset_mock()

                def answer(*args, **kwargs):
                    self.assertTrue(w._dispatcher.modal_active)
                    self.native_dialog = 10100  # Hub's own blocking Yes/No is active.
                    try:
                        if mapped_during_modal is not None:
                            self.post_action(mapped_during_modal)
                        return confirm
                    finally:
                        self.native_dialog = 12001 if replaced else 9999

                self.dialog.yesno.side_effect = answer
                w.onClick(GUIDE_WATCH)  # Explicit Watch with the paired native Select.
                self.post_action(self.gui.ACTION_MOUSE_LEFT_CLICK)
                w.process_pending()
                worker.submit.assert_called_once()
                first = self.prepare_playback_result(worker)
                self.assertEqual(first.selection.kind, 'live')
                w.process_pending()
                self.dialog.yesno.assert_called_once()
                self.assertEqual(self.dialog.yesno.call_args.kwargs['defaultbutton'], self.gui.DLG_YESNO_NO_BTN)
                player.handoff.assert_not_called()
                if not confirm or mapped_during_modal or replaced:
                    worker.submit.assert_called_once()
                    self.assertEqual(w._playback_ui.state, 'cancelled')
                    self.native_dialog = 9999
                    w.process_pending()
                    start.assert_not_called()
                else:
                    self.assertEqual(worker.submit.call_count, 2)
                    w.process_pending()  # pre-consent result cannot stand in for fresh read
                    player.handoff.assert_not_called()
                    second = self.prepare_playback_result(worker)
                    self.assertEqual(second.selection, first.selection)
                    self.assertNotEqual(second.attempt, first.attempt)
                    w.process_pending()
                    w.process_pending()
                    start.assert_called_once_with(second)
                    self.assertEqual(w._playback_ui.state, 'handoff')

    def test_default_watch_does_not_need_confirmation_sdk_and_uses_fresh_attempt_once(self):
        worker, player, start = self.watch_live_fixture()
        w = self.w
        with patch.object(self.gui, 'Dialog', side_effect=AssertionError('Unexpected live modal')) as dialog, \
                patch.object(self.gui, 'DLG_YESNO_NO_BTN', None):
            first = self.prepare_playback_result(worker)
            w.process_pending()
            worker.submit.assert_called_with(first.selection, unittest.mock.ANY)
            self.assertEqual(worker.submit.call_count, 2)
            w.process_pending()  # Replay the first metadata response.
            player.handoff.assert_not_called()
            second = self.prepare_playback_result(worker, prepared_at=10.5)
            self.assertNotEqual(first.attempt, second.attempt)
            w._playback_ui._clock = lambda: 10.5
            w.process_pending()
            w.process_pending()  # Replay the second response as well.
            player.handoff.assert_called_once()
            start.assert_called_once_with(second)
            dialog.assert_not_called()

    def test_live_watch_revokes_authority_on_second_read_input_or_developer_setting_change(self):
        for developer, phase in ((False, 'raw'), (False, 'preflight'), (True, 'recheck')):
            with self.subTest(developer=developer, phase=phase):
                self.w = w = self.window()
                worker, player, _ = self.watch_live_fixture(developer=developer)
                self.dialog.yesno.reset_mock()
                self.dialog.yesno.return_value = True
                self.prepare_playback_result(worker)
                if phase != 'preflight':
                    w.process_pending()
                    self.assertEqual(worker.submit.call_count, 2)
                    self.prepare_playback_result(worker)
                if phase == 'raw':
                    self.post_action(self.gui.ACTION_MOUSE_LEFT_CLICK)
                else:
                    w._addon.getSettingBool = lambda key: (key == 'development_metadata_enabled'
                                                         or key == 'ShowDeveloperTools' and not developer)
                w.process_pending()
                self.assertEqual(w._playback_ui.state, 'selection_changed')
                self.assertEqual(worker.submit.call_count, 1 if phase == 'preflight' else 2)
                self.assertEqual(self.dialog.yesno.call_count, int(developer))
                player.handoff.assert_not_called()

    def test_unrelated_modal_blocks_watch_live_consent_at_dialog_boundary(self):
        worker, player, _ = self.watch_live_fixture(developer=True)
        w = self.w
        self.prepare_playback_result(worker)

        def prepare_dialog():
            self.native_dialog = 12001  # Another modal appears after the earlier poll gates.
            self.assertEqual(self.front, w._native_window)
            return self.dialog

        with patch.object(self.gui, 'Dialog', side_effect=prepare_dialog) as create:
            w.process_pending()
            create.assert_called_once()
        self.assertEqual(w._playback_ui.state, 'selection_changed')
        self.native_dialog = 9999
        w.process_pending()
        worker.submit.assert_called_once()
        self.dialog.yesno.assert_not_called()
        player.handoff.assert_not_called()

    def test_watch_live_preflight_failure_has_a_redacted_endpoint_diagnostic(self):
        worker, player, _ = self.watch_live_fixture()
        chosen, attempt = worker.submit.call_args.args
        worker.poll.return_value = PlaybackResult(chosen, attempt, error='live_limit', error_stage='playlist')
        self.w.process_pending()
        self.dialog.yesno.assert_not_called()
        player.handoff.assert_not_called()
        worker.submit.assert_called_once()
        self.assertIn('Live playlist exceeded', self.dialog.ok.call_args.args[1])
        self.assertIn('Initial check · Live playlist · Response limit exceeded',
                      self.w._playback_ui.diagnostic_text())
        self.assertNotIn('Fixture station', self.w._playback_ui.diagnostic_text())

    def test_watch_live_http_stage_is_visible_in_connection_status_after_refresh_starts(self):
        worker, player, _ = self.watch_live_fixture()
        w = self.w
        chosen, attempt = worker.submit.call_args.args
        worker.poll.return_value = PlaybackResult(chosen, attempt, error='live_http', error_stage='channels',
                                                  http_status=503)
        w.process_pending()
        self.assertIn('Initial check · Channel catalog · HTTP 503', self.dialog.ok.call_args.args[1])
        self.dialog.yesno.assert_not_called()
        player.handoff.assert_not_called()
        w._live_session.warning_details = lambda: ''
        w._artwork_ui.diagnostic_text = lambda: ''
        with patch.object(w._live_session, 'loading', True), patch('channels_dvr.pass_ui._programme_scope') as viewer:
            w._playback_ui.poll(self.gui)
            self.settings_group('connection')
            self.click(self.hits('row')[('connection.status',)])
            body = viewer.call_args.args[2]
            self.assertIn('Live preflight: Initial check · Channel catalog · HTTP 503', body)
            self.assertIn('Kodi handoff: Not attempted', body)
            self.assertNotIn('Fixture station', body)

    def test_watch_live_reports_kodi_handoff_after_consent_and_fresh_metadata(self):
        worker, player, start = self.watch_live_fixture(developer=True)
        self.dialog.yesno.return_value = True
        self.prepare_playback_result(worker)
        self.w.process_pending()
        self.assertEqual(worker.submit.call_count, 2)
        self.prepare_playback_result(worker)
        player.handoff.side_effect = RuntimeError('private synthetic SDK error')
        self.w.process_pending()
        player.handoff.assert_called_once()
        start.assert_not_called()
        self.assertIn('handoff to Kodi', self.dialog.ok.call_args.args[1])
        self.assertNotIn('private', self.dialog.ok.call_args.args[1])
        self.assertIn('Kodi handoff: Could not prepare the Kodi handoff', self.w._playback_ui.diagnostic_text())

    def test_watch_live_cannot_use_preflight_when_sdk_cannot_select_default_no(self):
        worker, player, start = self.watch_live_fixture(developer=True)
        self.prepare_playback_result(worker)
        with patch.object(self.gui, 'DLG_YESNO_NO_BTN', None):
            self.w.process_pending()
        self.assertEqual(self.w._playback_ui.state, 'confirmation_failed')
        worker.submit.assert_called_once()
        self.dialog.yesno.assert_not_called()
        player.handoff.assert_not_called()
        start.assert_not_called()

    @contextmanager
    def matrix_confirmation(self, confirm):
        with patch.dict(self.gui.__dict__), patch.dict(self.adapter.xbmc.__dict__,
                getSkinDir=lambda: 'skin.estuary', getInfoLabel=lambda label: '19.5 (19.5.0)'):
            del self.gui.DLG_YESNO_NO_BTN
            with patch.dict(sys.modules, {'channels_dvr.matrix_confirmation_ui':
                                          SimpleNamespace(confirm_matrix=confirm)}):
                yield

    def test_matrix_watch_uses_exact_review_and_preserves_provider_and_dispatch_guards(self):
        with self.matrix_confirmation(confirm := Mock(return_value=False)):
            worker, player, start = self.watch_live_fixture(developer=True)
            first = self.prepare_playback_result(worker)
            self.w.process_pending()
            worker.submit.assert_called_once()
            self.assertIs(confirm.call_args.args[0], self.w)
            self.assertIn('Fixture station', confirm.call_args.args[2])
            self.assertIn(self.w.t('play_source_any'), confirm.call_args.args[2])

            self.click(GUIDE_WATCH)
            self.prepare_playback_result(worker)
            confirm.return_value = True
            self.w.process_pending()
            self.assertEqual(worker.submit.call_count, 3)
            self.assertNotEqual(worker.submit.call_args.args[1], first.attempt)
            self.prepare_playback_result(worker, live_scope=replace(first.live_scope, build='2026.10.25.0100'))
            self.w.process_pending()
            self.assertEqual(self.w._playback_ui.state, 'consent_scope_changed')

            self.click(GUIDE_WATCH)
            self.prepare_playback_result(worker)
            worker.submit.side_effect = RuntimeError('synthetic enqueue failure')
            self.w.process_pending()
            self.w.process_pending()
            self.assertEqual(worker.submit.call_count, 5)
            self.assertEqual(self.w._playback_ui.state, 'recheck_failed')
            self.assertIsNone(self.w._playback_ui._live_consent)
        self.dialog.yesno.assert_not_called()
        player.handoff.assert_not_called()
        start.assert_not_called()

    def test_watch_live_refuses_stale_or_unresolved_review_before_opening(self):
        for changes, state in (({'prepared_at': -20.001}, 'expired'),
                               ({'prepared_at': 10.001}, 'expired'),
                               ({'resolved_label': None}, 'metadata_rejected'),
                               ({'live_scope': None}, 'metadata_rejected'),
                               ({'source_pinned': True}, 'metadata_rejected')):
            with self.subTest(changes=changes):
                self.w = self.window()
                worker, player, _ = self.watch_live_fixture()
                self.prepare_playback_result(worker, **changes)
                self.w.process_pending()
                self.dialog.yesno.assert_not_called()
                player.handoff.assert_not_called()
                self.assertEqual(self.w._playback_ui.state, state)

    def test_watch_live_rechecks_freshness_at_modal_entry(self):
        worker, player, _ = self.watch_live_fixture(developer=True)
        now = [10.0]
        self.w._playback_ui._clock = lambda: now[0]

        def prepare_dialog():
            now[0] = 10.001
            return self.dialog

        self.prepare_playback_result(worker, prepared_at=-20.0)  # age 30 s at poll
        with patch.object(self.gui, 'Dialog', side_effect=prepare_dialog):
            self.w.process_pending()
        self.dialog.yesno.assert_not_called()
        player.handoff.assert_not_called()
        self.assertEqual(self.w._playback_ui.state, 'expired')

    def test_watch_live_yes_cannot_authorize_a_changed_label_provider_scope_or_pin(self):
        for changed in ('label', 'build', 'pin'):
            with self.subTest(changed=changed):
                self.w = self.window()
                worker, player, _ = self.watch_live_fixture(developer=True)
                self.dialog.yesno.return_value = True
                self.dialog.yesno.reset_mock()
                first = self.prepare_playback_result(worker)
                self.w.process_pending()
                self.assertIn('Fixture station', self.dialog.yesno.call_args.args[1])
                self.assertEqual(worker.submit.call_count, 2)
                if changed == 'label':
                    updates = {'resolved_label': 'Fixture Station'}  # exact, not casefolded
                elif changed == 'build':
                    updates = {'live_scope': replace(first.live_scope, build='2026.10.25.0100')}
                else:
                    updates = {'source_pinned': True,
                               'live_scope': replace(first.live_scope,
                                                     advertised_source=first.selection.identity.source_id)}
                second = self.prepare_playback_result(worker, **updates)
                self.assertEqual(second.selection, first.selection)
                self.w.process_pending()
                self.w.process_pending()
                self.dialog.yesno.assert_called_once()  # no implicit re-prompt or retry
                player.handoff.assert_not_called()
                self.assertEqual(self.w._playback_ui.state, 'consent_scope_changed')

    def test_search_drill_in_returns_to_results_and_preserves_primary_guide(self):
        repo = self.seed()
        w = self.w
        self.enter('Guide')
        w.guide.vertical(3)
        primary = w.guide.bookmark()
        self.enter('Search')
        w._set_search_query('synthetic')
        w.render()
        self.action(UP)  # Search action → newly available results
        self.action(PAGE_DOWN)
        result = w._selected_search_event()
        self.assertEqual(w.positions['Search'], 6)
        page_ids = set(self.hits('row'))
        self.click(302)  # Show in Guide
        self.assertEqual(w._route, Route('Guide', 'Search'))
        self.assertEqual(airing_key(w.guide.selected_event()), airing_key(result))
        with patch.object(type(w._guide_runtime), 'ready', False):
            bookmark = w.guide.bookmark()
            w.render()
            self.assertIsNone(w._chrome.capture(308))
            self.assertFalse(execute_command(w, self.gui, 'guide.now'))
            self.assertEqual(w.guide.bookmark(), bookmark)
        # Successful publication can replace the controller even without a
        # source switch. The bookmark must not depend on keeping it alive.
        w.guide = GuideController(repo, strings=w.strings)
        self.assertTrue(w.guide.focus_event(result))
        with patch.object(w, '_live_session', object()), patch.object(type(w._guide_runtime), 'ready', True):
            w._jump_time(repo.horizon[1] + 3600)
        self.assertEqual(w.guide.selection.anchor, repo.horizon[1] - 1)
        w._metadata_loader.request.assert_not_called()
        w.positions['Search'] = 0
        w.search_selection = None
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertEqual(w.view, 'Search')
        self.assertIsInstance(w.search_selection, ProgrammeId)
        ident = w.search_selection
        self.assertEqual((ident.channel, ident.event_id, ident.start), airing_key(result))
        self.assertEqual(w.positions['Search'], 6)
        self.assertEqual(set(self.hits('row')), page_ids)
        self.assertEqual(w.getFocusId(), 302)
        self.enter('Guide')
        self.assertEqual(w.guide.bookmark(), primary)

    def test_guide_more_contains_secondary_navigation_and_contextual_search(self):
        self.search_fixture()
        w = self.w
        self.enter('Guide')
        self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('search_programmes'))
        self.click(CONTENT)
        self.click(304)
        self.assertEqual(self.dialog.select.call_args.args[1], [w.t(key) for key in
            ('now', 'date_time', 'collection', 'search_programmes', 'guide_top_navigation', 'kodi_player_settings')])
        self.assertEqual(w._route, Route('Search', 'Guide'))
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Guide'), 304))

    def test_guide_pane_player_settings_opens_fixed_native_window_and_restores_focus_on_back(self):
        worker, player, _ = self.guide_pane_fixture()
        w = self.w
        hub_id = self.front
        route, airing = w._route, w.guide.bookmark()
        self.click(CONTENT)
        self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('kodi_player_settings'))

        def activate(command, wait):
            self.assertTrue(w._dispatcher.modal_active)
            self.front = 10030

        with patch.object(self.adapter.xbmc, 'executebuiltin', side_effect=activate, create=True) as builtin:
            self.click(GUIDE_MORE)
            builtin.assert_called_once_with('ActivateWindow(playersettings)', True)
            self.assertFalse(w._owns_input())
            self.action(NAV_BACK)  # A callback while Kodi owns the foreground cannot close Hub.
            self.assertFalse(w._closed)

        self.front = hub_id  # Kodi's native Back reactivates the same WindowXML.
        w.focus_id = CONTENT
        w.onInit()
        w.process_pending()
        self.assertEqual((w._route, w.guide.bookmark(), w.getFocusId()), (route, airing, GUIDE_MORE))
        self.assertEqual(w.native_close, 0)
        w._addon.setSettingBool.assert_not_called()
        w._addon.setSettingString.assert_not_called()
        w._addon.openSettings.assert_not_called()
        worker.submit.assert_not_called()
        player.handoff.assert_not_called()

    def test_guide_player_settings_refuses_an_unrelated_native_modal(self):
        self.guide_pane_fixture()
        w = self.w
        self.click(CONTENT)

        def select(_, labels):
            self.native_dialog = 12001
            return labels.index(w.t('kodi_player_settings'))

        self.dialog.select.side_effect = select
        with patch.object(self.adapter.xbmc, 'executebuiltin', create=True) as builtin:
            self.click(GUIDE_MORE)
            builtin.assert_not_called()
        self.assertEqual(w.view, 'Guide')
        self.assertEqual(w.native_close, 0)

    def test_selecting_active_tab_does_not_discard_nested_back_context(self):
        self.search_fixture()
        w = self.w
        self.enter('Guide')
        self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('search_programmes'))
        self.click(CONTENT)
        self.click(304)
        self.assertEqual(w._route, Route('Search', 'Guide'))
        w._set_search_query('sample')
        w.render()
        selected = w.search_selection
        self.click(204)  # Select current Search tab again (not a new route).
        self.assertEqual(w._route, Route('Search', 'Guide'))
        self.assertEqual(w.search_selection, selected)
        self.click(302)
        self.assertEqual(w._route, Route('Guide', 'Search'))
        bookmark = w.guide.bookmark()
        self.action(NAV_BACK)
        self.click(201)  # Resume the nested Guide from its tabs.
        self.assertEqual(w.getFocusId(), CONTENT)
        self.assertEqual(w._route, Route('Guide', 'Search'))
        self.assertEqual(w.guide.bookmark(), bookmark)
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.search_selection, w.getFocusId()),
                         (Route('Search', 'Guide'), selected, 302))
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Guide'), 304))
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Guide'), CONTENT))
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Guide'), 201))
        self.action(NAV_BACK)
        self.assertEqual((w._route, w.getFocusId()), (Route('Dashboard'), 201))
        self.action(NAV_BACK)
        self.assertTrue(w._closed)
        w._playback_ui.request.assert_not_called()

    def test_old_search_result_dialog_also_enters_a_child(self):
        self.seed()
        self.enter('Search')
        w = self.w
        w._set_search_query('special')
        w.render()
        event = w._selected_search_event()
        self.dialog.select.return_value = 1  # legacy result chooser: Show in Guide
        self.click(300)
        self.assertEqual(w._route, Route('Guide', 'Search'))
        self.assertEqual(w.guide.selected_event(), event)
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertEqual(w._selected_search_event(), event)
        self.assertEqual(w.getFocusId(), 300)

    def search_fixture(self):
        repo = self.seed()
        w = self.w
        repo.events = (replace(repo.events[0], title='Sample Café'),)
        repo.recordings = (replace(repo.recordings[0], title='Sample Café'),)
        repo.jobs = (replace(repo.jobs[0], title='Sample Café'),)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.library = LibraryBrowser(repo.recordings, strings=w.strings)
        w.guide = GuideController(repo, strings=w.strings)
        w._dvr._factory = self.forbidden('pass request from Search')
        return repo

    def indexed_search_fixture(self):
        w = self.w
        worker, player, start = self.playback_fixture()
        live, config = w._live_session, w._development_config
        live.actual_version = '2026.10.24.0621'
        w._addon.getSettingBool = lambda key: key in ('development_metadata_enabled', 'show_sync_progress')
        w._recording_ui._programme_profile = lambda: '/tmp/kodi-hub-index-fixture'
        index = Mock(request=Mock(return_value=True), poll=Mock(return_value=None))
        w._search_ui.record_index.factory = Mock(return_value=index)

        # Use the user-visible Recordings Search action and normal text dialog.
        self.click(303)
        self.assertEqual(w.view, 'Search')
        self.assertEqual(w._search_ui.category, SearchCategory.RECORDINGS)
        self.dialog.input.return_value = 'Archive Compass'
        self.click(306)
        self.assertEqual(w.search_query, 'Archive Compass')
        index.request.assert_called_once_with(config, live.actual_version, 'Archive Compass', refresh=False)
        self.assertEqual(w.getFocusId(), 306)
        row = replace(w.repository.recordings[0], id='archive-5250', title='Archive Compass',
                      namespace=config.namespace, progress_program='archive-program')
        result = SimpleNamespace(query='archive compass', indexed=5251, total=9000, building=True,
                                 complete=False, stale=False, limited=False, truncated=False,
                                 status='building', items=(row,))
        return index, result, worker, player, start

    def publish_recording_index(self, index, result):
        prior_focus = self.w.getFocusId()
        index.poll.return_value = result
        self.w._status_tick = None
        self.w.process_pending()
        index.poll.return_value = None
        self.assertEqual(self.w.getFocusId(), prior_focus)

    def test_recordings_index_ui_async_play_details_without_resume_or_focus_jump(self):
        w = self.w
        index, result, worker, _, start = self.indexed_search_fixture()
        self.assertIn('Indexing recordings', w.controls[114].properties['setLabel'][0])
        self.assertNotIn(result.items[0], w.repository.recordings)
        self.publish_recording_index(index, result)
        self.assertIn('5251 of 9000', w.controls[114].properties['setLabel'][0])
        self.assertIn('Indexing', w.controls[114].properties['setLabel'][0])
        self.assertIn('Local recordings index', w.controls[115].properties['setLabel'][0])
        self.assertIsNone(w.search_selection)
        self.assertIsNone(w._chrome.capture(301))
        self.click(100)
        self.assertIn('Archive Compass', self.dialog.textviewer.call_args.args[0])
        self.assertIsNone(command_label(w, 'playback.resume'))
        self.assertIsNone(command_label(w, 'search.reveal'))
        self.assertEqual(w._chrome.capture(301).command, 'playback.play')
        self.click(301)
        selection = worker.submit.call_args.args[0]
        self.assertTrue(selection.partial)
        self.assertEqual(selection.identity.file_id, 'archive-5250')
        self.assertEqual(selection.expected_build, w._live_session.actual_version)
        self.assertFalse(selection.resume)
        descriptor = self.prepare_playback_result(worker)
        w.process_pending()
        start.assert_called_once_with(descriptor)

    def test_index_progress_can_hide_updates_without_hiding_index_limit_or_stale(self):
        w = self.w
        index, result, _, _, _ = self.indexed_search_fixture()
        w._addon.getSettingBool = lambda key: key == 'development_metadata_enabled'
        w.render()
        self.assertNotIn('Indexing recordings', w.controls[114].properties['setLabel'][0])
        self.publish_recording_index(index, result)
        self.assertNotIn('5251 of 9000', w.controls[114].properties['setLabel'][0])
        self.assertIn('Index incomplete', w.controls[114].properties['setLabel'][0])
        limited = SimpleNamespace(**dict(vars(result), building=False, stale=True, status='limit', limited=True))
        self.publish_recording_index(index, limited)
        status = w.controls[114].properties['setLabel'][0]
        self.assertIn('Index at limit', status)
        self.assertIn('Showing older results', status)

    def test_recordings_index_discards_stale_wrong_query_and_invalidates_preparing_play(self):
        w = self.w
        index, result, worker, _, start = self.indexed_search_fixture()
        self.publish_recording_index(index, SimpleNamespace(**dict(vars(result), query='not our query')))
        self.assertFalse(self.hits('row'))
        self.publish_recording_index(index, result)
        self.click(100)
        self.click(301)
        # A later publication for this query is a different receipt even if
        # the same recording ID is still present. It revokes pending handoff.
        newer = SimpleNamespace(**dict(vars(result), indexed=9000, building=False, complete=True, status='ready'))
        self.prepare_playback_result(worker)
        self.publish_recording_index(index, newer)
        start.assert_not_called()
        self.click(308)
        self.assertTrue(index.request.call_args.kwargs['refresh'])
        self.assertIsNone(w.search_selection)
        self.assertIsNone(w._chrome.capture(301))

    def test_index_is_opt_in_recordings_only_and_can_report_a_healthy_no_match(self):
        w = self.w
        index, result, _, _, _ = self.indexed_search_fixture()
        self.click(220)  # All categories deliberately keep the existing local scope.
        self.assertEqual(w._search_ui.category, SearchCategory.ALL)
        index.request.assert_called_once()
        self.assertNotIn('recordings index', w.controls[115].properties['setLabel'][0])
        self.click(222)
        self.assertEqual(w._search_ui.category, SearchCategory.RECORDINGS)
        done = SimpleNamespace(**dict(vars(result), indexed=9000, building=False, complete=True,
                                      status='ready', items=()))
        self.publish_recording_index(index, done)
        self.assertFalse(self.hits('row'))
        self.assertIn('9000 of 9000', w.controls[114].properties['setLabel'][0])
        self.assertIn('No', w.controls[113].properties['setLabel'][0])
        w._reset_search()
        index.close.assert_called_once()

    def test_blank_search_enters_keyboard_directly_and_empty_results_keep_search_focused(self):
        w = self.w
        self.click(204)
        self.assertEqual((w.view, w.getFocusId()), ('Search', 306))
        self.dialog.select.reset_mock()
        self.dialog.input.return_value = ''
        self.click(306)
        self.assertEqual((w.search_query, w.getFocusId()), ('', 306))
        self.dialog.select.assert_not_called()
        self.dialog.input.return_value = 'Nobody will match this'
        self.click(306)
        self.dialog.select.assert_not_called()
        self.assertEqual((w.search_query, w.getFocusId()), ('Nobody will match this', 306))

    def test_explicit_search_result_submission_moves_remote_to_result(self):
        self.search_fixture()
        w = self.w
        self.click(204)
        self.dialog.select.return_value = 0
        self.dialog.input.return_value = 'sample'
        self.click(306)
        self.assertTrue(w._search_ui.actionable())
        self.assertEqual(w.getFocusId(), CONTENT)
        self.click(CONTENT)
        self.assertEqual(self.dialog.select.call_args.args[0], w.t('search_result'))

    def test_unified_search_disconnected_keeps_all_categories_and_honest_empty(self):
        w = self.w
        self.enter('Search')
        self.assertEqual(tuple(w._chrome.capture(i).command for i in range(220, 225)),
                         tuple('search.tab.' + c.value for c in SearchCategory))
        self.assertEqual(w.controls[113].properties['setLabel'], (w.t('search_query_prompt'),))
        self.click(224)
        self.assertEqual((w._search_ui.category, w.getFocusId()), (SearchCategory.PASSES, 224))
        self.dialog.select.return_value = 0
        self.dialog.input.return_value = 'sample'
        self.click(306)
        group, = w._search_ui.page().groups
        self.assertFalse(group.has_snapshot)
        self.assertTrue(group.coverage.unavailable)
        self.assertNotIn(w.t('search_no_matches'), w.controls[113].properties['setLabel'][0])
        self.click(304)
        body = self.dialog.textviewer.call_args.args[1]
        self.assertIn(w.t('search_local'), body)
        self.assertIn(w.t('cache_none'), body)
        self.assertIn(w.t('unavailable'), body)
        w._metadata_loader.request.assert_not_called()
        w._playback_ui.request.assert_not_called()

    def test_all_search_mixed_scope_and_status_then_exact_recording_open(self):
        self.search_fixture()
        w = self.w
        recordings = w.data_session.recordings()
        with patch.object(w.data_session, 'recordings', return_value=replace(
                recordings, stale=True, state=DataState.PARTIAL)):
            self.enter('Search')
            w._set_search_query('sample')
            w.render()
            guide, recordings_group, jobs, passes = w._search_ui.page().groups
            self.assertEqual(tuple(type(g.hits[0].id) for g in (guide, recordings_group, jobs, passes)),
                             (ProgrammeId, RecordingId, ScheduledId, PassId))
            self.assertTrue(recordings_group.coverage.stale and recordings_group.coverage.partial)
            self.assertIn(w.t('search_partial'), w.controls[114].properties['setLabel'][0])
            self.assertEqual(w._search_ui.page().guide_scope.horizon, w.repository.horizon)
            self.click(self.hits('row')[(recordings_group.hits[0].id,)])
            self.dialog.textviewer.assert_not_called()
            self.assertEqual(w.search_selection, recordings_group.hits[0].id)
            self.assertFalse(w._search_ui.actionable())
        w.render()
        self.assertEqual(w._chrome.capture(300).label_key, 'search_open_recording')
        self.click(300)
        self.assertIn('Sample Café', self.dialog.textviewer.call_args.args[0])
        self.assertEqual(w.view, 'Search')
        w._dvr._factory.assert_not_called()
        w._metadata_loader.request.assert_not_called()
        w._playback_ui.request.assert_not_called()

    def test_contextual_dvr_search_uses_local_reveal_and_two_back_levels(self):
        self.search_fixture()
        w = self.w
        self.enter('DVR')
        self.click(231)
        origin = w._dvr.bookmark()
        self.click(306)
        self.assertEqual(w._route, Route('Search', 'DVR'))
        self.assertIs(w._search_ui.category, SearchCategory.PASSES)
        w._set_search_query('sample')
        w.render()
        target = next(key[0] for key in self.hits('row') if key[0].pass_id == 'demo-pass-2')
        self.assertTrue(w._search_ui.select_hit(target))
        w.render()
        self.click(302)
        self.assertEqual(w._route, Route('DVR', 'Search'))
        self.assertEqual(w._dvr.selected().key, target.pass_id)
        self.assertIsNone(command_label(w, 'dvr.refresh'))
        self.assertIsNone(command_label(w, 'dvr.manage'))
        self.action(NAV_BACK)
        self.assertEqual(w._route, Route('Search', 'DVR'))
        self.assertEqual((w._search_ui.category, w.search_query, w.search_selection, w.getFocusId()),
                         (SearchCategory.PASSES, 'sample', target, 302))
        self.action(NAV_BACK)
        self.assertEqual((w._route, w._dvr.bookmark(), w.getFocusId()), (Route('DVR'), origin, 306))
        w._dvr._factory.assert_not_called()
        w._recording_ui.request.assert_not_called()

    def test_scheduled_search_back_restores_row_and_page_after_reveal(self):
        self.search_fixture()
        w = self.w
        job = w.repository.jobs[0]
        w.repository.jobs = tuple(replace(job, id=f'fixture-job-{i}', title=f'Fixture job {i:02}')
                                  for i in range(14))
        w.data_session = OfflineDataSession(w.repository)
        self.enter('DVR')
        self.action(PAGE_DOWN)
        self.action(DOWN)
        original = w._dvr.bookmark(), self.hits('row').keys()
        self.click(306)
        self.assertIs(w._search_ui.category, SearchCategory.SCHEDULED)
        w._set_search_query('Fixture job')
        w.render()
        self.assertTrue(w._search_ui.select_hit(ScheduledId(w.search_selection.source, 'fixture-job-12')))
        w.render()
        search = w.search_selection, w.positions['Search']
        self.click(302)
        self.assertEqual(w._dvr_selected, 'fixture-job-12')
        self.action(NAV_BACK)
        self.assertEqual((w.search_selection, w.positions['Search']), search)
        self.assertEqual(w.getFocusId(), 302)
        self.action(NAV_BACK)
        self.assertEqual((w._dvr.bookmark(), self.hits('row').keys()), original)
        self.assertEqual(w.getFocusId(), 306)

    def test_scheduled_selection_and_remote_focus_follow_job_id_through_refresh(self):
        from channels_dvr.metadata_models import scheduled_jobs

        self.w, _, _, config, publish = self.pending_hub_startup('DVR')
        w = self.w
        now = w._live_session._horizon[0]
        rows = [dict(id=f'job-{i}', name=f'Job {i}', start_time=now + 60, end_time=now + 900)
                for i in range(14)]
        publish(jobs=scheduled_jobs(rows, config.namespace))
        w.process_pending()
        self.action(PAGE_DOWN)
        self.action(DOWN)
        selected = w._dvr_selected
        self.assertEqual((selected, w.getFocusId()), ('job-7', CONTENT))
        self.assertIn((selected,), self.hits('row'))

        w._live_session.begin(2, now, guide_windows=1)
        w.render()
        publish(jobs=scheduled_jobs(rows[7:] + rows[:7], config.namespace))
        w.render()
        self.assertEqual((w._dvr_selected, w.positions['DVR'], w.getFocusId()),
                         (selected, 0, CONTENT))
        self.assertIn((selected,), self.hits('row'))

        w._live_session.begin(3, now, guide_windows=1)
        publish(jobs=MetadataBatch((), DataState.OUTAGE))
        w.render()
        self.assertTrue(w._current_data().stale)
        self.assertEqual((w._current_data().state, w._dvr_selected, w.getFocusId()),
                         (DataState.OUTAGE, selected, CONTENT))
        self.assertIn((selected,), self.hits('row'))
        w._live_session.begin(4, now, guide_windows=1)
        publish()
        w.render()
        self.assertEqual((w._current_data().state, tuple(w._rows())), (DataState.EMPTY, ()))
        w._recording_ui.request.assert_not_called()

    def test_scheduled_cancel_rechecks_receipt_row_and_permission_and_defaults_to_no(self):
        self.search_fixture()
        w = self.w
        config = self.connect_search_fixture()
        w.utc_now = lambda: w.repository.now - 3600
        w._addon.getSettingBool = lambda key: key in ('development_metadata_enabled', 'dvr_allow_record_cancel')
        self.enter('DVR')
        job = w.repository.jobs[0]
        self.click(self.hits('row')[(job.id,)])
        receipt = RecordingResult('status', 'owned', 12, can_cancel=True,
                                  owned_job_id=job.id, owned_start=job.start)
        worker = SimpleNamespace(config=config, submit=Mock(return_value=True), poll=Mock(return_value=None), close=Mock())
        w._recording_ui.worker = worker
        w._recording_ui._owned_result = receipt
        w.render()
        self.assertEqual(w._chrome.capture(304).label_key, 'guide_cancel_rec')
        self.click(304)
        worker.submit.assert_called_once_with('status')
        worker.poll.return_value = replace(receipt, owned_job_id='another-fixture-job')
        w.process_pending()
        self.dialog.yesno.assert_not_called()
        worker.submit.assert_called_once_with('status')

        def revoke_cancel(*args, **kwargs):
            w._addon.getSettingBool = lambda key: key == 'development_metadata_enabled'
            return True

        for confirm, revoke in ((False, False), (True, True), (True, False)):
            w._addon.getSettingBool = lambda key: key in ('development_metadata_enabled', 'dvr_allow_record_cancel')
            worker.poll.return_value = None
            w._recording_ui._owned_result = receipt
            w.render()
            worker.submit.reset_mock()
            self.click(304)
            self.dialog.yesno.return_value = confirm
            self.dialog.yesno.side_effect = revoke_cancel if revoke else None
            worker.poll.return_value = receipt
            w.process_pending()
            self.assertEqual(self.dialog.yesno.call_args.kwargs['defaultbutton'], 10)
            if confirm and not revoke:
                worker.submit.assert_called_with('cancel', token=12, confirmed=True,
                                                 job_id=job.id, job_start=job.start)
            else:
                worker.submit.assert_called_once_with('status')
                self.assertEqual(w._dvr_selected, job.id)

    def test_guide_and_recordings_context_keep_origin_focus(self):
        self.search_fixture()
        w = self.w
        for view, key, category in (('Guide', 'search_programmes', SearchCategory.GUIDE),
                                    ('Recordings', 'search', SearchCategory.RECORDINGS)):
            with self.subTest(view=view):
                self.enter(view)
                self.dialog.select.side_effect = lambda _, labels: labels.index(w.t(key))
                if view == 'Guide':
                    self.click(CONTENT)
                    self.click(304)
                    origin = 304
                else:
                    self.assertFalse({300, 304, 305} & w._chrome.available().keys())
                    origin = 303
                    self.click(origin)
                self.assertEqual(w._route, Route('Search', view))
                self.assertIs(w._search_ui.category, category)
                self.action(NAV_BACK)
                self.assertEqual((w._route, w.getFocusId()), (Route(view), origin))
        w._dvr._factory.assert_not_called()
        w._metadata_loader.request.assert_not_called()

    def test_live_pass_search_reads_only_accepted_browse_and_fences_generation(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        w._live_session.guide = w.data_session.guide
        w._live_session.recordings = w.data_session.recordings
        self.pass_result(workers[0], rows)
        self.assertEqual(len(workers), 1)
        self.click(306)
        w._set_search_query('fake')
        w.render()
        self.assertEqual({identity[0].pass_id for identity in self.hits('row')}, {row.key for row in rows})
        self.click(302)
        self.assertEqual(w._route, Route('DVR', 'Search'))
        self.action(NAV_BACK)
        old = w._chrome.capture(302)
        w._live_session._generation += 1
        w._dispatcher.post(('chrome', old))
        w.process_pending()
        self.assertEqual(w._route, Route('Search', 'DVR'))
        self.assertFalse(w._search_ui.page().groups[0].has_snapshot)
        self.assertEqual(len(workers), 1)
        workers[0].submit.assert_called_once_with('browse')
        w._metadata_loader.request.assert_not_called()

    def test_pass_browse_on_newer_build_is_not_search_coverage_for_current_build(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        w._live_session.guide = w.data_session.guide
        w._live_session.recordings = w.data_session.recordings
        self.pass_result(workers[0], rows, version='2026.10.24.0622')
        self.assertEqual(w._current_data().items, rows)  # Independent DVR browse is unchanged.
        self.click(306)
        w._set_search_query('fake')
        w.render()
        group, = w._search_ui.page().groups
        self.assertFalse(group.has_snapshot)
        self.assertTrue(group.coverage.unavailable)
        self.assertFalse(self.hits('row'))
        self.assertIsNone(w._chrome.capture(302))
        self.assertEqual(len(workers), 1)

    def connect_search_fixture(self, *, guide_product=None):
        w = self.w
        w.transient_demo_mode = False
        config = SimpleNamespace(namespace=w.repository.channels[0].key.namespace)
        w._development_config = config
        w._saved_config = Mock(return_value=config)
        w._addon.getSettingBool = lambda key: key == 'development_metadata_enabled'
        w._dashboard_ui.poll = Mock(return_value=False)
        w._live_session = SimpleNamespace(guide=w.data_session.guide, recordings=w.data_session.recordings,
            jobs=w.data_session.jobs, incarnation=object(), _generation=1, _catalog_epoch=1, loading=False,
            actual_version=PASS_BUILD, accepts_index_origin=lambda product: product is guide_product)
        return config

    def test_scheduled_reveal_rechecks_saved_config_generation_and_snapshot(self):
        self.search_fixture()
        w = self.w
        config = self.connect_search_fixture()
        jobs = w.data_session.jobs()
        for reason in ('saved address', 'generation', 'replaced snapshot', 'stale'):
            with self.subTest(reason=reason):
                w._saved_config.return_value = config
                w._live_session.jobs = lambda: jobs
                self.enter('Search')
                w._set_search_query('sample')
                w.render()
                self.click(223)
                self.click(302)
                self.assertEqual(w._route, Route('DVR', 'Search'))
                self.assertEqual(w._rows()[0].id, jobs.items[0].id)
                self.action(INFO)
                self.dialog.textviewer.assert_called_once()
                self.dialog.textviewer.reset_mock()
                if reason == 'saved address':
                    w._saved_config.return_value = SimpleNamespace(namespace='other-dvr')
                elif reason == 'generation':
                    w._live_session._generation += 1
                elif reason == 'replaced snapshot':
                    w._live_session.jobs = lambda: replace(jobs, items=(replace(jobs.items[0]),))
                else:
                    w._live_session.jobs = lambda: replace(jobs, stale=True)
                self.action(INFO)
                self.dialog.textviewer.assert_not_called()
                self.assertFalse(self.hits('row'))
                self.assertFalse(w._rows())
                self.action(NAV_BACK)
        w._metadata_loader.request.assert_not_called()
        w._recording_ui.request.assert_not_called()

    def test_first_stale_pointer_withdraws_rows_in_same_owner_turn(self):
        self.search_fixture()
        self.enter('Search')
        w = self.w
        w._set_search_query('sample')
        w.render()
        self.click(223)
        self.assertEqual(w.controls[223].properties['setLabel'],
                         (w.t('recordings_active_tab', tab=w.t('scheduled')),))
        self.assertIn(w.t('search_category_scheduled'), w.controls[112].properties['setLabel'][0])
        ident = next(iter(self.hits('row').values()))
        w.data_session.choose('empty')
        w.focus_writes.clear()
        self.click(ident)
        self.assertIsNone(w._chrome.capture(ident))
        self.assertFalse(self.hits('row'))
        self.assertFalse(w.focus_writes)
        self.dialog.select.assert_not_called()
        self.dialog.textviewer.assert_not_called()

    def publish_search_guide(self, repo):
        w = self.w
        w.guide = GuideController(repo, deferred=True, strings=w.strings)
        source = IndexInput(repo.events, repo.channels, repo.channels[0].key.namespace, PASS_BUILD,
                            repo.horizon, w.data_session.guide().updated_at, 1, object(),
                            w._guide_runtime.synthetic_owner)
        product = build_index(source)
        self.assertTrue(w.guide.adopt_prepared(product, source))
        return product

    def test_same_source_guide_rebuild_restores_exact_selected_airing(self):
        repo = self.search_fixture()
        w = self.w
        self.publish_search_guide(repo)
        self.enter('Search')
        w._set_search_query('sample')
        w.render()
        airing = w.search_selection
        self.assertIsInstance(airing, ProgrammeId)
        repo.events = w.data_session._events = (replace(repo.events[0], description='New description'),)
        w.data_session.choose('healthy')
        w._clear_search_cache()
        w.render()  # Metadata applied; Guide index is still for the old event tuple.
        self.assertTrue(w._search_ui.page().groups[0].coverage.loading)
        self.assertIsInstance(w.search_selection, RecordingId)
        self.publish_search_guide(repo)
        w._clear_search_cache()
        w.render()
        self.assertEqual(w.search_selection, airing)
        self.assertIn((airing,), self.hits('row'))
        self.assertIs(w._selected_search_event(), repo.events[0])

        # Changing only action eligibility keeps the identity revealable and
        # retires playback even when Search still has complete display coverage.
        repo.events = w.data_session._events = (replace(repo.events[0], action_qualified=False),)
        w.data_session.choose('healthy')
        self.publish_search_guide(repo)
        w._clear_search_cache()
        w.render()
        self.assertEqual(w._search_ui._target(complete=True), airing)
        self.assertIs(w._search_ui._entity(airing), repo.events[0])
        self.assertIsNone(w._selected_search_event())

    def test_stale_search_content_can_reach_fresh_sibling_without_activating(self):
        self.search_fixture()
        w = self.w
        guide = w.data_session.guide()
        with patch.object(w.data_session, 'guide', return_value=replace(guide, stale=True)):
            self.enter('Search')
            w._set_search_query('sample')
            w.render()
            self.click(220)
            self.action(DOWN)
            self.assertEqual(w.getFocusId(), CONTENT)
            self.assertEqual(w._chrome.capture(CONTENT).command, 'selection.focus')
            self.click(CONTENT)
            self.action(INFO)
            self.dialog.textviewer.assert_not_called()
            self.action(DOWN)
            self.assertIsInstance(w.search_selection, RecordingId)
            self.assertEqual(w._chrome.capture(CONTENT).command, 'selection.activate')
            self.action(INFO)
            self.dialog.textviewer.assert_called_once()
        w._playback_ui.request.assert_not_called()

    def test_search_watch_uses_existing_live_confirmation_only_on_explicit_click(self):
        repo = self.search_fixture()
        w = self.w
        product = self.publish_search_guide(repo)
        self.connect_search_fixture(guide_product=product)
        w._addon.getSettingBool = lambda key: key in ('development_metadata_enabled', 'ShowDeveloperTools', 'guide_ok_watch_live')
        w._show_event_details = Mock()
        ui = w._playback_ui
        ui.request = type(ui).request.__get__(ui)
        worker = Mock()
        worker.poll.return_value = None
        worker.submit.return_value = True
        ui._factory = Mock(return_value=worker)
        ui._clock = lambda: 10.0
        ui._player_factory = self.forbidden('native playback after No')
        self.gui.DLG_YESNO_NO_BTN = 10
        self.dialog.yesno = Mock(return_value=False)
        with patch.object(type(w._guide_runtime), 'ready', True):
            self.enter('Search')
            w._set_search_query('sample')
            w.render()
            self.action(INFO)
            w._show_event_details.assert_called_once_with(repo.events[0])
            self.click(CONTENT)
            ui._factory.assert_not_called()
            self.assertEqual(w._chrome.capture(301).label_key, 'watch_short')
            self.click(301)
            selection, _ = worker.submit.call_args.args
            self.assertEqual((selection.kind, selection.identity), ('live', repo.events[0].channel))
            self.prepare_playback_result(worker, source_pinned=True, resolved_label='Station',
                                         live_scope=LiveProviderScope(PASS_BUILD, selection.identity.source_id))
            w.process_pending()
            self.assertEqual(self.dialog.yesno.call_args.kwargs['defaultbutton'], self.gui.DLG_YESNO_NO_BTN)
            self.assertEqual(worker.submit.call_count, 1)
            ui._player_factory.assert_not_called()

    def test_search_reports_empty_collection_with_channels_and_other_guide_airings(self):
        repo = self.search_fixture()
        w = self.w
        non_favorite = next(c for c in repo.channels if 'Favorites' not in c.groups)
        repo.events = (replace(repo.events[0], channel=non_favorite.key),)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.guide = GuideController(repo, strings=w.strings)
        w.guide.set_group('Favorites')
        self.enter('Search')
        self.click(221)
        w._set_search_query('sample')
        w.render()
        self.assertTrue(w._search_ui.page().guide_scope.channels)
        self.assertFalse(self.hits('row'))
        self.assertEqual(w.controls[113].properties['setLabel'], (w.t('live_empty'),))

    def test_search_rejects_old_pointer_and_does_not_retarget_modal(self):
        self.search_fixture()
        w = self.w
        self.enter('Search')
        w._set_search_query('sample')
        w.render()
        self.click(223)  # Scheduled category
        old = next(w._chrome.capture(i) for i in self.hits('row').values())
        self.assertIsInstance(old.target[1], ScheduledId)

        def stale_after_modal(*args):
            w.data_session.choose('empty')
            return 1

        self.dialog.select.side_effect = stale_after_modal
        self.click(300)
        self.assertEqual(w._route, Route('Search'))
        self.dialog.textviewer.assert_not_called()
        self.dialog.select.reset_mock(side_effect=True)
        w._dispatcher.post(('chrome', old))
        w.process_pending()
        self.dialog.select.assert_not_called()
        self.assertFalse(w._rows())
        self.assertTrue(w._search_ui.page().groups[0].has_snapshot)
        w._metadata_loader.request.assert_not_called()
        w._recording_ui.request.assert_not_called()

    def test_list_mouse_hit_is_identity_bound_and_data_never_steals_focus(self):
        repo = self.seed()
        self.enter('DVR')
        w = self.w
        old_hit = self.hits('row')[('job-2',)]
        stale = w._chrome.capture(old_hit)
        self.assertEqual(w.controls[old_hit].args[:4], (80, 345, 1760, 85))
        self.click(old_hit)
        self.assertEqual(w._dvr_selected, 'job-2')
        self.dialog.textviewer.assert_called_once()
        self.assertIn('Ambiguous source', self.dialog.textviewer.call_args.args[0])

        self.enter('Settings')
        repo.jobs = tuple(reversed(repo.jobs))
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        self.enter('DVR')
        self.assertEqual(w._dvr_selected, 'job-2')
        self.assertEqual(w.positions['DVR'], 2)
        fresh_hit = self.hits('row')[('job-2',)]
        self.assertNotEqual(fresh_hit, old_hit)
        w.focus_id = 306
        w.focus_writes.clear()
        w.onClick(old_hit)  # late native callback after replacement
        w._dispatcher.post(('chrome', stale))  # already captured activation
        w.process_pending()
        self.assertEqual(self.dialog.textviewer.call_count, 1)

        repo.jobs = tuple(job for job in repo.jobs if job.id != 'job-2')
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        # The owner has not yet repainted the replacement data: reject the
        # displayed ID by current data proof, not only by SDK control removal.
        w.onClick(fresh_hit)
        w.process_pending()
        self.assertEqual(self.dialog.textviewer.call_count, 1)
        w.render()
        self.assertEqual(w.positions['DVR'], 2)
        self.assertEqual(w._dvr_selected, repo.jobs[2].id)
        self.assertEqual(w.getFocusId(), 306)
        self.assertEqual(w.focus_writes, [])

    def test_guide_hit_selects_other_source_by_airing_not_the_current_cursor(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        w._show_event_details = Mock()
        initial = w.guide.selected_event()
        key, ident = next((key, ident) for key, ident in self.hits('cell').items()
                          if key[1] is not None and key[0] != initial.channel)
        self.click(ident)
        self.assertEqual(airing_key(w.guide.selected_event()), (key[0], key[1], key[2]))
        self.assertEqual(w.getFocusId(), DETAILS)
        w._show_event_details.assert_not_called()

    def test_single_second_selection_never_paints_over_adjacent_pointer_hit(self):
        repo = self.seed()
        w = self.w
        start = repo.horizon[0]
        repo.now = start + 900  # Keep the unrelated Now marker out of the shared x.
        key = repo.channels[0].key
        short = Event('short', key, start, start + 1, 'One second')
        next_event = Event('next', key, start + 1, start + 61, 'Next')
        repo.events = (short, next_event)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.guide = GuideController(repo, strings=w.strings)
        w.guide.jump(next_event.start)
        self.enter('Guide')
        self.action(LEFT)
        self.assertIs(w.guide.selected_event(), short)
        self.assertEqual(w.controls[TITLE].properties['setLabel'], (short.title,))
        self.assertTrue(w.controls[120].properties['setLabel'][0].startswith('› '))
        self.assertNotIn(airing_key(short), self.hits('cell'))
        hit = self.hits('cell')[airing_key(next_event)]
        self.assertEqual(w.controls[hit].args[:2], (GRID_LEFT, ROW_TOP))
        images = [image for image, _ in w.pool[:w._visible_count]
                  if image.properties['setPosition'] == (GRID_LEFT, ROW_TOP)]
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0].properties['setImage'][0].endswith('cell.png'))
        w._show_event_details = Mock()
        self.click(hit)
        self.assertEqual((w.getFocusId(), w.guide.selected_event()), (DETAILS, next_event))
        w._show_event_details.assert_not_called()
        self.click(DETAILS)
        w._show_event_details.assert_called_once_with(next_event)

    def test_overlarge_accepted_end_renders_localized_unavailable_and_owner_survives(self):
        repo = self.seed()
        w = self.w
        event = Event('overlarge', repo.channels[0].key, repo.now, 253402300800, 'Still selectable')
        repo.events = (event,)
        w.data_session = OfflineDataSession(repo, strings=w.strings)
        w.guide = GuideController(repo, strings=w.strings)
        self.enter('Guide')
        self.assertEqual(w.controls[TITLE].properties['setLabel'], (event.title,))
        self.assertIn(w.t('time_unavailable'), w.controls[METADATA].properties['setLabel'][0])
        self.assertIn(airing_key(event), self.hits('cell'))
        self.action(NAV_BACK)
        self.action(NAV_BACK)
        self.assertEqual(w.view, 'Dashboard')
        self.assertFalse(w._closed)

    def test_guide_hit_matches_painted_clip_and_cannot_survive_an_unpainted_jump(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        w._show_event_details = Mock()
        key, ident = next((key, ident) for key, ident in self.hits('cell').items() if key[1] is not None)
        x, y, width, height = w.controls[ident].args[:4]
        self.assertTrue(any(image.properties.get('setPosition') == (x, y)
                            and image.properties.get('setWidth') == (width,)
                            and image.properties.get('setHeight') == (height,) for image, _ in w.pool))
        old = w._chrome.capture(ident)
        w.guide.jump(w.repository.horizon[0])
        w._dispatcher.post(('chrome', old))
        w.process_pending()
        self.assertEqual(w.getFocusId(), CONTENT)
        w._show_event_details.assert_not_called()
        w.render()
        self.assertNotIn(ident, self.hits('cell').values())
        key, ident = next((key, ident) for key, ident in self.hits('cell').items() if key[1] is not None)

        def details(event):
            self.assertEqual(airing_key(event), key)
            self.assertEqual(w.controls[TITLE].properties['setLabel'], (event.title,))

        w._show_event_details.side_effect = details
        self.click(ident)
        w._show_event_details.assert_not_called()
        self.click(DETAILS)
        w._show_event_details.assert_called_once()
        w._playback_ui.request.assert_not_called()

    def test_shortcut_intent_and_read_only_navigation(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        w._show_event_details = Mock()
        old = w.guide.selection
        self.post_action(PAGE_DOWN)
        self.post_action(INFO)  # captured the pre-page event; must not open its replacement
        w.process_pending()
        self.assertNotEqual(w.guide.selection.channel, old.channel)
        w._show_event_details.assert_not_called()
        self.action(INFO)
        if w.guide.selected_event() is not None:
            w._show_event_details.assert_called_once_with(w.guide.selected_event())
        self.action(CONTEXT)
        self.dialog.select.assert_called_once()
        labels = self.dialog.select.call_args.args[1]
        self.assertIn(w.t('search_programmes'), labels)
        self.assertIn(w.t('collection'), labels)
        self.assertNotIn(w.t('dashboard'), labels)
        self.assertNotIn(w.t('connection'), labels)
        self.assertNotIn(w.t('watch_short'), labels)
        self.assertNotIn(w.t('schedule_short'), labels)
        w._playback_ui.request.assert_not_called()
        w._recording_ui.request.assert_not_called()
        w._save_development.assert_not_called()
        w._metadata_loader.request.assert_not_called()

    def connected_guide_fixture(self):
        self.seed()
        self.enter('Guide')
        w = self.w
        # An admitted presentation with the real registry and a fake worker.
        w._live_session = SimpleNamespace(loading=False, incarnation=object(), _generation=1, _catalog_epoch=1,
                                          guide=w.data_session.guide, jobs=w.data_session.jobs)
        config = SimpleNamespace(namespace='synthetic')
        w.transient_demo_mode = False
        w._development_config = config
        w._saved_config = lambda: config
        w._addon.getSettingBool = lambda _: True
        w._guide_runtime.presentation = lambda data: data
        w._recording_ui._current_config = Mock(return_value=config)

    def recording_pane_fixture(self):
        self.guide_pane_fixture()
        w = self.w
        event = next(event for event in w.repository.events if event.end and
                     3600 <= event.start - w.utc_now() <= 48 * 3600)
        self.assertTrue(w.guide.focus_event(event))
        jobs = replace(w.data_session.jobs(), items=(), state=DataState.EMPTY, stale=False)
        w._live_session.jobs = Mock(return_value=jobs)
        w._addon.getSettingBool = lambda key: key in ('development_metadata_enabled',
                                                      'dvr_allow_record_create', 'dvr_allow_record_cancel')
        w._refresh_dvr_permissions()
        worker = Mock(config=w._development_config, submit=Mock(return_value=True), _closed=False)
        worker.poll.return_value = None
        w._recording_ui.worker = worker
        w.render()
        self.click(CONTENT)
        self.assertEqual(w.getFocusId(), GUIDE_WATCH)
        worker.submit.assert_not_called()
        return event, worker, jobs

    def test_matrix_timed_recording_dispatches_one_fake_write_only_after_current_yes(self):
        from channels_dvr.dvr_write_controls import RECORD_CREATE, WRITE_KEYS
        from channels_dvr.manual_timer_ui import show
        from channels_dvr.recording_commands import RecordingError
        from channels_dvr.recording_worker import RecordingWorker

        confirm = Mock(return_value=False)
        with self.matrix_confirmation(confirm):
            self.w = w = self.window()
            self.connected_guide_fixture()
            w.repository.channels = w.repository.channels[:1]
            w.guide = GuideController(w.repository, strings=w.strings)
            channel = w.repository.channels[0]
            w.utc_now = lambda: w.repository.now
            w._addon.getSettingBool = lambda key: key == RECORD_CREATE
            self.dialog.select.side_effect = lambda *args, preselect: preselect
            metadata = Mock(public_channels=Mock(return_value=[{
                'source_id': channel.key.source_id, 'id': channel.key.channel_id,
                'number': channel.number, 'name': channel.name}]))
            journal = Mock(load=Mock(return_value=None))
            row = {}
            client = Mock(server_binding_sha256='1' * 64, jobs=lambda: [row] if row else [],
                          job_detail=Mock(side_effect=lambda job_id: row if row['ID'] == job_id else None),
                          public_jobs=Mock(side_effect=lambda: [dict(id=row['ID'], start_time=row['Time'],
                                                                    end_time=row['Time'] + row['Duration'])] if row else []))

            def fake_post(plan, *, confirmed):
                self.assertIs(confirmed, True)
                self.assertEqual(plan.channel, channel.number)
                self.assertEqual(plan.duration, 1800)
                row.update(plan.payload(), ID=plan.job_id)
                return dict(row)

            client.create_manual_job.side_effect = fake_post
            worker = RecordingWorker(w._development_config, '/unused-fixture',
                metadata_factory=lambda cfg: metadata, recording_factory=lambda cfg: client,
                journal_factory=lambda profile: journal, clock=w.utc_now, write_allowed=w._dvr_write_policy.allows)
            outcomes = []

            def submit(operation, **values):
                outcomes.append(worker._execute(operation, None, 0, **values))
                return True

            worker.submit = Mock(side_effect=submit)
            w._recording_ui.worker = worker
            self.assertFalse(any(w.dvr_write_allowed(key) for key in WRITE_KEYS))
            for operation in ('schedule', 'cancel'):
                with self.assertRaisesRegex(RecordingError, 'write_disabled'):
                    worker._execute(operation, None, 0, True)
            journal.load.assert_not_called()

            show(w, self.gui)
            self.assertIn(channel.name, confirm.call_args.args[2])
            self.assertIn(w.t('manual_timer_confirm'), confirm.call_args.args[2])
            worker.submit.assert_not_called()
            client.create_manual_job.assert_not_called()

            def stale(*args):
                w._live_session._catalog_epoch += 1
                return True

            confirm.side_effect = stale
            show(w, self.gui)
            worker.submit.assert_not_called()
            client.create_manual_job.assert_not_called()

            def revoked(*args):
                w._addon.getSettingBool = lambda key: False
                return True

            confirm.side_effect = revoked
            show(w, self.gui)
            worker.submit.assert_not_called()
            client.create_manual_job.assert_not_called()

            w._addon.getSettingBool = lambda key: key == RECORD_CREATE
            confirm.side_effect = None
            confirm.return_value = True
            show(w, self.gui)
            worker.submit.assert_called_once()
            client.create_manual_job.assert_called_once()
            client.create_job.assert_not_called()
            client.cancel_job.assert_not_called()
            metadata.public_channels.assert_called_once()
            client.require_manual_build.assert_called_once()
            client.job_detail.assert_any_call(row['ID'])
            self.assertEqual(outcomes[0].state, 'owned')
            self.assertEqual(outcomes[0].owned_job_id, row['ID'])
        self.dialog.yesno.assert_not_called()

    def test_future_guide_watch_submits_only_the_selected_live_channel(self):
        event, _, _ = self.recording_pane_fixture()
        w = self.w
        self.assertGreater(event.start, w.utc_now())
        self.assertEqual(w.controls[GUIDE_WATCH].properties['setLabel'], ('Watch',))
        self.click(GUIDE_WATCH)
        selection, _ = w._playback_ui.worker.submit.call_args.args
        self.assertEqual((selection.kind, selection.identity), ('live', event.channel))
        self.dialog.yesno.assert_not_called()

    def test_matrix_guide_record_button_retains_its_exact_activation_through_review(self):
        from test_kodi_compat import MatrixConfirmationTests

        modal = MatrixConfirmationTests()
        modal.setUp()

        def yes(dialog):
            modal.arm(dialog)
            modal.select(dialog)

        modal.on_modal.side_effect = yes
        with self.matrix_confirmation(modal.adapter.confirm_matrix):
            self.w = w = self.window()
            w.path = modal.owner.path
            event, worker, _ = self.recording_pane_fixture()
            self.click(GUIDE_RECORD)
            operation, = worker.submit.call_args.args
            self.assertEqual(operation, 'prepare')
            current = worker.submit.call_args.kwargs['guide_current']
            self.assertIs(worker.submit.call_args.kwargs['event'], event)
            w.onAction(SimpleNamespace(getId=lambda: self.gui.ACTION_SELECT_ITEM))
            self.assertTrue(current())  # Companion to the one accepted button click.
            worker.poll.side_effect = [RecordingResult('prepare', 'prepared', 17, event), None]
            w.process_pending()
            worker.submit.assert_called_with('schedule', event=event, token=17, confirmed=True, guide_current=current)
            modal.on_modal.assert_called_once()
            self.dialog.yesno.assert_not_called()

    def test_pane_record_prepare_is_revoked_on_collapse_and_jobs_publication_change(self):
        event, worker, jobs = self.recording_pane_fixture()
        w = self.w
        self.click(GUIDE_RECORD)
        worker.submit.assert_called_once_with('prepare', event=event)
        worker.poll.side_effect = [RecordingResult('prepare', 'prepared', 10, event), None]
        self.action(BACK)
        worker.submit.assert_called_with('abort')
        self.dialog.yesno.assert_not_called()
        worker.poll.side_effect = None

        self.click(CONTENT)
        self.click(GUIDE_RECORD)
        worker.poll.side_effect = [RecordingResult('prepare', 'prepared', 11, event,
                                                   reviewed_channel=w.guide.channel(event.channel)), None]
        job = Job('new-job', event.title, event.start, event.end, (event.channel,), (event.id,))

        def confirm(*args, **kwargs):
            w._live_session.jobs.return_value = replace(jobs, items=(job,), state=DataState.READY, updated_at=jobs.updated_at + 1)
            return True

        self.dialog.yesno.side_effect = confirm
        with patch('channels_dvr.recording_ui.recording_scope', return_value=True):
            w.process_pending()
        worker.submit.assert_called_with('abort')
        self.assertNotIn('schedule', [call.args[0] for call in worker.submit.call_args_list])
        self.assertEqual(w.controls[GUIDE_RECORD].properties['setLabel'], ('Cancel Rec.',))
        worker.close.assert_not_called()
        self.dialog.yesno.assert_called_once()

    def test_pane_record_confirms_and_submits_only_the_prepared_token(self):
        event, worker, _ = self.recording_pane_fixture()
        self.click(GUIDE_RECORD)
        worker.submit.assert_called_once_with('prepare', event=event)
        worker.poll.return_value = RecordingResult('prepare', 'prepared', 22, event,
                                                   reviewed_channel=self.w.guide.channel(event.channel))
        self.dialog.yesno.return_value = True
        with patch('channels_dvr.recording_ui.recording_scope', return_value=True) as scope:
            self.w.process_pending()
        scope.assert_called_once_with(self.w, event)
        worker.submit.assert_called_with('schedule', event=event, token=22, confirmed=True)
        self.dialog.yesno.assert_called_once()
        worker.close.assert_not_called()
        worker.poll.return_value = None

    def test_pane_cancel_rejects_other_owned_job_and_needs_fresh_scoped_status(self):
        event, worker, jobs = self.recording_pane_fixture()
        w = self.w
        job = Job('selected-job', event.title, event.start, event.end, (), (event.id,))
        w._live_session.jobs.return_value = replace(jobs, items=(job,), state=DataState.READY)
        w.render()
        self.assertEqual(w.controls[GUIDE_RECORD].properties['setVisible'], (False,))
        owned = RecordingResult('status', 'owned', 21, event, True, owned_job_id=job.id,
                                owned_airing=(event.id, event.start))

        self.click(GUIDE_RECORD)
        worker.submit.assert_not_called()
        self.dialog.yesno.assert_not_called()

        # Even with exact source/channel publication, another owned job must
        # never be substituted for the selected job.
        scoped = replace(job, candidates=(event.channel,))
        w._live_session.jobs.return_value = replace(jobs, items=(scoped,), state=DataState.READY)
        w.render()
        worker.poll.side_effect = [replace(owned, owned_job_id='different-job'), None]
        self.click(GUIDE_RECORD)
        self.dialog.yesno.assert_not_called()
        self.assertEqual(worker.submit.call_count, 1)
        self.assertIn('could not be verified', self.dialog.ok.call_args.args[1])

        def revoke(*args, **kwargs):
            w._addon.getSettingBool = lambda key: key != 'dvr_allow_record_cancel'
            return True

        worker.poll.side_effect = [owned, None]
        self.dialog.yesno.side_effect = revoke
        self.click(GUIDE_RECORD)
        self.assertEqual(worker.submit.call_count, 2)
        self.dialog.yesno.assert_called_once()

        w._addon.getSettingBool = lambda _: True
        self.dialog.yesno.side_effect = None
        self.dialog.yesno.return_value = True
        w.render()  # Republish the rail after settings grant cancellation again.
        worker.poll.side_effect = [owned, None]
        self.click(GUIDE_RECORD)
        worker.submit.assert_called_with('cancel', token=21, confirmed=True, event=event, job_id=job.id)
        worker.close.assert_not_called()

    def test_check_series_pass_reports_unverified_without_offering_or_dispatching_cancellation(self):
        from channels_dvr.dvr_write_controls import PASS_REMOVE
        from channels_dvr.guide_recording import RecordingAction
        from channels_dvr.recording_ui import RecordingUI
        event = SimpleNamespace(facts=SimpleNamespace(kind='series'))
        anchor, config = object(), object()
        owner = SimpleNamespace(selected_indexed_event=lambda: event,
            _chrome=SimpleNamespace(selection=anchor, selection_current=lambda candidate: candidate is anchor),
            _dispatcher=SimpleNamespace(assert_owner=Mock()), _owns_playback_foreground=lambda: True,
            dvr_write_allowed=lambda key: key == PASS_REMOVE)
        ui = RecordingUI(owner)
        ui._current_config = lambda: config
        ui.pane_action = lambda _: RecordingAction('guide_cancel_rec', True, 'job')
        ui._get_worker = Mock()
        with patch('channels_dvr.recording_ui.review_pass_cancellation') as review, \
                patch('channels_dvr.recording_ui.dialog_for') as dialog:
            review.return_value = False
            ui.request_pass_check()
            review.assert_called_once()
            self.assertIn('Nothing changed', dialog.return_value.ok.call_args.args[1])
            ui._get_worker.assert_not_called()
            dialog.reset_mock()
            review.reset_mock()
            review.return_value = True
            ui.request_pass_check()
            review.assert_called_once()
            dialog.return_value.ok.assert_not_called()
            ui._get_worker.assert_not_called()
            owner.dvr_write_allowed = lambda key: False
            review.reset_mock()
            ui.request_pass_check()
            review.assert_not_called()


    def test_guide_context_revalidates_programme_tools_after_native_dropdown(self):
        self.connected_guide_fixture()
        w = self.w
        w._recording_ui.preview.request = Mock()
        first, second = w.repository.events[:2]
        w.guide.focus_event(first)
        w.render()

        def change_context(_heading, labels):
            w.guide.focus_event(second)
            return labels.index(w.t('programme_tools'))

        self.dialog.select.side_effect = change_context
        self.action(CONTEXT)
        w._recording_ui.preview.request.assert_not_called()
        self.assertEqual(w.view, 'Guide')
        w.render()
        self.dialog.select.side_effect = lambda _, labels: labels.index(w.t('programme_tools'))
        self.action(CONTEXT)
        w._recording_ui.preview.request.assert_called_once_with()

    def test_eligible_guide_pane_dispatches_schedule_and_series_only_to_review(self):
        self.connected_guide_fixture()
        w = self.w
        event = w.repository.events[0]
        self.assertTrue(w.guide.focus_event(event))
        w.utc_now = lambda: event.start - 3600
        jobs = w.data_session.jobs()
        w._live_session.jobs = lambda: replace(jobs, items=(), state=DataState.EMPTY, stale=False)
        w._recording_ui.request_pane = Mock()
        w._series_manager = self.forbidden('duplicate Series manager')
        w._addon.getSettingBool = lambda key: not key.startswith('dvr_allow_')
        self.assertFalse(w.dvr_write_allowed('dvr_allow_record_create'))
        w.render()
        self.assertIsNone(command_label(w, 'recording.schedule'))
        self.assertIsNone(command_label(w, 'recording.status'))
        saved = w._addon.getSettingBool
        w._addon.getSettingBool = lambda key: key == 'dvr_allow_record_create' or saved(key)
        self.assertTrue(w.dvr_write_allowed('dvr_allow_record_create'))
        self.assertFalse(w.dvr_write_allowed('dvr_allow_record_cancel'))
        w.render()
        self.assertIs(w.selected_indexed_event(), event)
        self.click(CONTENT)
        self.assertEqual(w.getFocusId(), DETAILS)
        w._recording_ui.request_pane.assert_not_called()
        self.dialog.select.assert_not_called()
        self.click(GUIDE_RECORD)
        w._recording_ui.request_pane.assert_called_once_with()
        self.action(CONTEXT)
        self.assertNotIn(w.t('series_manager'), self.dialog.select.call_args.args[1])
        w._series_manager.assert_not_called()
        w._metadata_loader.request.assert_not_called()
        w._playback_ui.request.assert_not_called()
        w._save_development.assert_not_called()

    def test_storage_poll_fences_only_when_native_dialog_runs(self):
        from channels_dvr.storage_ui import StorageResult

        self.enter('Settings')
        w = self.w
        worker = Mock()
        w._storage_ui.worker = worker
        w._storage_ui._presentation = w._chrome.layout
        worker.poll.return_value = None
        self.post_action(NAV_BACK)
        w._storage_ui.poll()
        w.process_pending()
        self.assertEqual(w.view, 'Dashboard')

        self.enter('Settings')
        w._storage_ui._presentation = w._chrome.layout
        worker.poll.side_effect = [StorageResult('status'), None]
        w.onClick(CONTENT)
        self.post_action(NAV_BACK)

        def cancel(*args):
            self.assertTrue(w._dispatcher.modal_active)
            self.post_action(NAV_BACK)
            w.onClick(CONTENT)
            return -1

        self.dialog.select.side_effect = cancel
        w._storage_ui.poll()
        w.process_pending()
        self.assertEqual(w.view, 'Settings')
        self.assertEqual(w.getFocusId(), CONTENT)
        worker.submit.assert_not_called()
        w._save_development.assert_not_called()

    def test_hit_cap_and_removal_failure_quarantines_until_cleanup(self):
        from channels_dvr.ui_hits import ContentHits, Hit

        native = WindowXML()
        hits = ContentHits(native)
        plan = tuple(Hit((0, i, 1, 1), ('row', str(i))) for i in range(GuideController.max_cells + 1))
        targets = hits.sync(self.gui, 'first', plan)
        self.assertEqual(len(targets), GuideController.max_cells)
        original_remove = native.removeControl
        first = native.controls[targets[0][0]]

        def remove_once(control):
            if control is first:
                raise RuntimeError('retire was refused')
            original_remove(control)

        with patch.object(native, 'removeControl', side_effect=remove_once):
            self.assertEqual(hits.sync(self.gui, 'second', plan), ())
            self.assertEqual(first.properties['setEnabled'], (False,))
            self.assertEqual(first.properties['setVisible'], (False,))
            self.assertEqual(hits.sync(self.gui, 'third', plan), ())
        hits.clear()
        self.assertNotIn(first.ident, native.controls)

    def test_guide_batch_replaces_pointer_ids_and_leaves_unchanged_targets_alone(self):
        from channels_dvr.ui_hits import ContentHits, Hit

        native = WindowXML()
        native.addControls = Mock(wraps=native.addControls)
        native.removeControls = Mock(side_effect=lambda controls: [native.removeControl(c) for c in controls])
        hits = ContentHits(native)
        plan = tuple(Hit((0, i, 40, 1), ('cell', str(i))) for i in range(3))
        first = hits.sync(self.gui, 'first', plan, batch=True)
        self.assertEqual(len(first), 3)
        self.assertEqual(first, hits.sync(self.gui, 'first', plan, batch=True))
        self.assertEqual(native.addControls.call_count, 1)
        native.removeControls.assert_not_called()

        second = hits.sync(self.gui, 'second', plan, batch=True)
        self.assertEqual([hit for _, hit in second], list(plan))
        self.assertTrue(set(dict(first)).isdisjoint(dict(second)))
        self.assertTrue(set(dict(first)).isdisjoint(native.controls))
        self.assertEqual(native.addControls.call_count, 2)
        native.removeControls.assert_called_once()

    def test_failed_guide_batch_removal_retires_remaining_targets(self):
        from channels_dvr.ui_hits import ContentHits, Hit

        native = WindowXML()
        static_controls = set(native.controls)
        def fail_after_one(controls):
            native.removeControl(controls[0])
            raise RuntimeError('partially detached')
        native.removeControls = fail_after_one
        hits = ContentHits(native)
        plan = tuple(Hit((0, i, 40, 1), ('cell', str(i))) for i in range(3))
        first = hits.sync(self.gui, 'a', plan, batch=True)
        self.assertEqual(len(first), 3)
        self.assertEqual(hits.sync(self.gui, 'b', plan, batch=True), ())
        self.assertTrue(hits.disabled)
        self.assertEqual(set(native.controls), static_controls)

    def test_failed_guide_batch_does_not_publish_partial_native_targets(self):
        from channels_dvr.ui_hits import ContentHits, Hit

        native = WindowXML()
        static_controls = set(native.controls)
        def fail_after_one(controls):
            native.addControl(controls[0])
            raise RuntimeError('partially attached')
        native.addControls = fail_after_one
        hits = ContentHits(native)
        plan = tuple(Hit((0, i, 40, 1), ('cell', str(i))) for i in range(3))
        self.assertEqual(hits.sync(self.gui, 'a', plan, batch=True), ())
        self.assertEqual(hits.sync(self.gui, 'b', plan, batch=True), ())
        self.assertTrue(hits.disabled)
        self.assertEqual(set(native.controls), static_controls)

    def test_hit_setup_failure_retires_native_control(self):
        from channels_dvr.ui_hits import ContentHits, Hit

        native = WindowXML()
        hits = ContentHits(native)
        button = Control()
        button.setNavigation = Mock(side_effect=RuntimeError('native setter refused'))
        gui = SimpleNamespace(ControlButton=lambda *args, **kwargs: button)
        self.assertEqual(hits.sync(gui, 'scope', (Hit((0, 0, 1, 1), ('row', 'r')),)), ())
        self.assertNotIn(button.ident, native.controls)

    def test_theme_preview_saves_only_an_explicit_current_choice(self):
        from channels_dvr import theme_picker
        w = self.w
        w._addon.getSettingString = lambda key: 'default' if key == 'hub_theme' else ''
        w._addon.setSettingString.return_value = True
        self.settings_group('appearance')
        row = self.hits('row')[('appearance.theme',)]
        with patch.object(theme_picker, 'choose', return_value=None) as chooser:
            self.click(row)
            chooser.assert_called_once_with(w, 'default')
            w._addon.setSettingString.assert_not_called()
        with patch.object(theme_picker, 'choose', return_value='../../theme'):
            self.click(row)
            w._addon.setSettingString.assert_not_called()
        with patch.object(theme_picker, 'choose', return_value='rose'):
            self.click(row)
            w._addon.setSettingString.assert_called_once_with('hub_theme', 'rose')

    def test_disconnected_tabs_and_settings_do_not_open_operation_workflows(self):
        w = self.w
        w._series_manager = self.forbidden('Series control')
        self.enter('DVR')
        for ident, key in ((230, 'scheduled'), (231, 'dvr_passes')):
            self.assertEqual(w.controls[ident].properties['setVisible'], (True,))
            self.assertEqual(w.controls[ident].properties['setEnabled'], (True,))
            label = ('> ' if ident == 230 else '') + w.t(key)
            self.assertEqual(w.controls[ident].properties['setLabel'], (label,))
        self.assertEqual(w._dvr.tab, 'dvr.scheduled')
        self.action(RIGHT)
        self.assertEqual((w.getFocusId(), w._dvr.tab), (231, 'dvr.scheduled'))
        w.onClick(w.getFocusId())
        w.process_pending()
        self.assertEqual(w.getFocusId(), 231)
        self.assertEqual(w.controls[230].properties['setLabel'], (w.t('scheduled'),))
        self.assertEqual(w.controls[231].properties['setLabel'], ('> ' + w.t('dvr_passes'),))
        self.click(303)
        w._series_manager.assert_not_called()
        self.assertEqual(w._dvr.tab, 'dvr.passes')
        self.assertFalse(w._current_data().can_browse)
        self.settings_group('connection')
        self.assertEqual([row.id for row in w._rows()], [
            'connection.configure', 'connection.connect', 'connection.status',
            'connection.export_guide_sync', 'connection.disconnect',
        ])
        self.assertEqual(w.controls[113].properties['setLabel'], (w.t('connection_prompt'),))
        for ident in (*DVR_TABS, *RECORDINGS_TABS):
            self.assertEqual(w.controls[ident].properties['setVisible'], (False,))
            self.assertEqual(w.controls[ident].properties['setEnabled'], (False,))
        w._addon.openSettings.assert_not_called()
        w._hub_session.arm_startup(object())
        w._series_ui = SimpleNamespace(close=Mock(), poll=Mock())

        def native_preferences():
            self.assertTrue(w._dispatcher.modal_active)
            self.assertIsNone(w._hub_session._startup)
            w._series_ui.close.assert_called_once_with()
            self.post_action(NAV_BACK)  # Native modal input cannot replay in the parent.

        w._addon.openSettings.side_effect = native_preferences
        self.assertIsNone(command_label(w, 'settings.preferences'))
        self.action(NAV_BACK)
        self.click(self.hits('row')[('settings.preferences',)])
        w._addon.openSettings.assert_called_once()
        self.assertEqual((w._route, w.getFocusId()), (Route('Settings'), CONTENT))
        self.assertEqual(w._rows()[w._selected_position(w._rows())].id, 'settings.preferences')
        w._addon.setSettingString.assert_not_called()
        w._addon.setSettingBool.assert_not_called()

    def test_tabs_are_view_local_and_queued_clicks_do_not_cross_views(self):
        self.seed()
        w = self.w
        self.assertFalse(DVR_TABS.keys() & RECORDINGS_TABS.keys())
        self.enter('Recordings')
        recording_tab = w._chrome.capture(222)
        self.assertEqual(recording_tab.command, 'recording.tab.movies')
        self.assertFalse(DVR_TABS.keys() & w._chrome.presented.keys())
        self.enter('DVR')
        for ident in (*RECORDINGS_TABS, SOURCE, SORT, 224):
            self.assertIsNone(w._chrome.capture(ident))
            self.assertEqual(w.controls[ident].properties['setEnabled'], (False,))
        passes_tab = w._chrome.capture(231)
        self.assertEqual(passes_tab.command, 'dvr.passes')
        self.assertFalse(execute_command(w, self.gui, recording_tab.command))
        w._dispatcher.post(('chrome', recording_tab))
        w.process_pending()
        self.assertEqual((w._dvr.tab, w.library.mode), ('dvr.scheduled', 'Shows'))
        self.enter('Recordings')
        self.assertFalse(execute_command(w, self.gui, passes_tab.command))
        w._dispatcher.post(('chrome', passes_tab))
        w.process_pending()
        self.assertEqual((w._dvr.tab, w.library.mode), ('dvr.scheduled', 'Shows'))

    def test_demo_tabs_restore_both_ids_and_child_back_keeps_the_pass_parent(self):
        self.seed()
        w = self.w
        w._dvr._factory = self.forbidden('DVR read in demo')
        self.enter('DVR')
        self.click(self.hits('row')[('job-2',)])
        self.click(231)
        self.assertEqual(w.getFocusId(), 231)
        self.action(DOWN)
        self.assertEqual(w.getFocusId(), CONTENT)
        self.action(UP)
        self.assertEqual(w.getFocusId(), 231)
        self.dialog.textviewer.side_effect = lambda *_: self.post_action(NAV_BACK)
        self.click(self.hits('row')[('demo-pass-2',)])
        self.assertEqual(w.view, 'DVR')
        self.assertEqual(w._dvr.selected().key, 'demo-pass-2')
        body = self.dialog.textviewer.call_args.args[1]
        self.assertIn(w.t('dvr_pass_readonly'), body)
        self.assertIn(w.t('unknown'), body)
        self.assertIsNone(command_label(w, 'dvr.manage'))
        self.assertIsNone(command_label(w, 'dvr.status'))
        w.data_session.choose('partial')
        w.render()
        self.assertEqual(w._current_data().state, DataState.PARTIAL)
        self.assertTrue(w._current_data().stale)
        self.assertEqual(w._dvr.selected().key, 'demo-pass-2')
        w.data_session.choose('healthy')
        self.click(230)
        self.assertEqual(w._dvr_selected, 'job-2')
        self.click(231)
        self.enter('Settings')
        self.click(self.hits('row')[('settings.preferences',)])
        self.assertEqual(w._route, Route('Settings'))
        self.action(NAV_BACK)
        self.assertEqual(w.view, 'Dashboard')
        self.enter('DVR')
        self.assertEqual((w._dvr.tab, w._dvr.selected().key), ('dvr.passes', 'demo-pass-2'))
        w._dvr._factory.assert_not_called()
        w._recording_ui.request.assert_not_called()

    def connected_pass_fixture(self):
        self.seed()
        w = self.w
        w.transient_demo_mode = False
        config = SimpleNamespace(namespace='fake-dvr-source')
        w._development_config = config
        w._live_session = SimpleNamespace(jobs=w.data_session.jobs, incarnation=object(), _generation=1,
                                         _catalog_epoch=1, loading=False, actual_version=PASS_BUILD)
        w._dashboard_ui.poll = Mock(return_value=False)
        w._recording_ui._current_config = Mock(return_value=config)
        w._saved_config = lambda: config
        w._activate = Mock()
        w._refresh_live = Mock()
        workers = []

        def factory(binding, profile):
            self.assertIs(binding, config)
            self.assertIsNone(profile)
            worker = SimpleNamespace(close=Mock(), poll=Mock(return_value=None), submit=Mock(return_value=True),
                                     finished=True)
            workers.append(worker)
            return worker

        w._dvr._factory = factory
        rows = rule_rows([dict(ID='test-series', Paused=False, NumJobs=0, Priority=0, UpdatedAt=1,
                               **GeneralSeriesPlan('SH00000001', 'Fake Series').body()),
                          dict(ID='test-advanced', Name='Fake advanced')])
        self.enter('DVR')
        self.click(231)
        return workers, rows

    def pass_result(self, worker, rows, *, version=PASS_BUILD):
        worker.poll.return_value = ManagerView('browse', rows=rows, observed_at=self.w.utc_now(),
                                               browse_version=version)
        self.w.process_pending()

    def test_passes_selection_and_remote_focus_follow_rule_id_through_refresh(self):
        workers, _ = self.connected_pass_fixture()
        w = self.w
        rows = rule_rows([dict(ID=f'rule-{i}', Name=f'Rule {i:02d}') for i in range(14)])
        self.pass_result(workers[-1], rows)
        self.action(DOWN)
        self.action(PAGE_DOWN)
        self.action(DOWN)
        selected = w._dvr.selected().key
        self.assertEqual((w._dvr.position, w.getFocusId()), (7, CONTENT))
        self.assertIn((selected,), self.hits('row'))

        w._dvr.request_refresh()
        w.process_pending()
        self.assertTrue(w._dvr.data().loading)
        self.pass_result(workers[-1], rows[7:] + rows[:7])
        self.assertEqual((w._dvr.selected().key, w._dvr.position, w.getFocusId()),
                         (selected, 0, CONTENT))
        self.assertIn((selected,), self.hits('row'))
        for worker in workers:
            worker.submit.assert_called_once_with('browse')

    def test_edit_return_restores_the_action_after_refresh_until_the_user_moves(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        w.dvr_write_allowed = lambda key: key == 'dvr_allow_pass_changes'
        self.pass_result(workers[-1], rows)
        manager = Mock()
        with patch.object(w, '_series_manager', return_value=manager):
            self.click(303)
            row, _, finished = manager.request_dvr.call_args.args
            finished(ManagerView('scope'))
            w.process_pending()
            self.assertEqual(w.getFocusId(), 231)
            self.pass_result(workers[-1], rows[::-1])
            self.assertEqual((w._dvr.selected().key, w.getFocusId()), (row.key, 303))

            self.click(303)
            _, _, finished = manager.request_dvr.call_args.args
            finished(ManagerView('scope'))
            w.process_pending()
            self.action(LEFT)
            self.assertEqual(w.getFocusId(), 230)
            self.pass_result(workers[-1], rows)
            self.assertEqual((w._dvr.selected().key, w.getFocusId()), (row.key, 230))

            self.click(303)
            _, _, finished = manager.request_dvr.call_args.args
            w.focus_id = CONTENT  # Kodi may apply the XML default after closing a child.
            finished(ManagerView('scope', error='pending'))
            w.process_pending()
            self.assertEqual((w._dvr.selected().key, w.getFocusId()), (row.key, 231))
            self.assertNotIn(303, w._chrome.presented)

    def pass_studio_fixture(self, drive):
        from test_pass_studio import NOW, origin, snapshot
        from channels_dvr.pass_studio import LoadedGuide

        w = self.w
        w.path = str(ADDON)
        w._recording_ui._programme_profile = lambda: '/fake-pass-studio-profile'
        channels, events = snapshot()
        guide = LoadedGuide.capture(origin(channels.items, events.items), NOW + 1)
        if w._live_session is not None:
            w._live_session.pass_guide_snapshot = lambda now: guide
        instances = []
        failures = []
        self.addCleanup(self.assertEqual, failures, [])

        class StudioWindow(WindowXML):
            def __init__(self, xml, path, skin, res):
                super().__init__()
                self.layout = ET.parse(Path(path) / 'resources' / 'skins' / skin / res / xml).getroot()
                def mock_control(node):
                    control = Control()
                    if node.get('type') == 'textbox':
                        control.setLabel = Mock(side_effect=AttributeError('Kodi textbox requires setText'))
                    return control
                self.controls = {int(node.get('id')): mock_control(node) for node in self.layout.findall('./controls/control')
                                 if node.get('id') is not None}
                instances.append(self)

            def move(self, direction):
                def visible(test):
                    ident = int(test.split('(')[1].rstrip(')'))
                    state, = self.controls[ident].properties.get('setVisible', (True,))
                    return not state if test.startswith('!') else state
                button = self.layout.find(f"./controls/control[@id='{self.focus_id}']")
                for link in button.findall('on' + direction):
                    if not link.get('condition') or all(visible(test) for test in link.get('condition').split(' + ')):
                        self.focus_id = int(link.text)
                        break

            def doModal(self):
                self.onInit()
                try:
                    drive(self)
                except AssertionError as error:
                    failures.append(str(error))
                    raise

        with patch.object(self.gui, 'WindowXMLDialog', StudioWindow), patch.multiple(
                self.gui, create=True, ACTION_PREVIOUS_MENU=BACK, ACTION_NAV_BACK=NAV_BACK):
            spec = spec_from_file_location('channels_dvr.pass_studio_ui', ADAPTER.with_name('pass_studio_ui.py'))
            module = module_from_spec(spec)
            spec.loader.exec_module(module)
        fakes = patch.dict(sys.modules, {'channels_dvr.pass_studio_ui': module})
        fakes.start()
        actions = patch.multiple(self.gui, create=True, ACTION_PREVIOUS_MENU=BACK, ACTION_NAV_BACK=NAV_BACK)
        actions.start()
        self.addCleanup(actions.stop)
        self.addCleanup(fakes.stop)
        return instances

    def test_dvr_toolbar_create_opens_studio_then_reviews_exact_worker_plan(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        self.pass_result(workers[0], rows)
        worker = Mock()
        worker.poll.return_value = None
        w.dvr_write_allowed = lambda key: key == 'dvr_allow_pass_create'
        self.dialog.select.return_value = 1
        w.render()
        self.assertEqual(w._chrome.presented[308].command, 'dvr.new_pass')
        self.dialog.input.return_value = 'Fixture games'

        def drive(owner, gui, form):
            from channels_dvr.pass_workspace_ui import PassWorkspace, SAVE
            model = PassWorkspace(Mock(), owner, gui, None, lambda: True, form)
            model.initialize()
            self.assertIsNone(model.proposal())
            model.value = 'Fixture games'
            model.click(104)
            self.assertEqual(model.proposal().effective_name, 'Fixture games')
            model._change_draft(model.draft.options(PaddingStart=30))
            self.assertIsNone(model.proposal())
            model._change_draft(model.draft.options(PaddingStart=0))
            model.post(SAVE)
            model.tick()
            self.assertTrue(model.finished)
            return model.result

        self.pass_studio_fixture(lambda _: self.fail('Legacy form must not open for exact title'))
        studio = sys.modules['channels_dvr.pass_studio_ui']
        with patch.object(studio, 'open_workspace', side_effect=drive) as open_workspace, \
             patch('channels_dvr.series_manager_worker.SeriesManagerWorker', return_value=worker):
            w.onClick(308)
            w.process_pending()
        open_workspace.assert_called_once()
        worker.submit.assert_called_once_with('prepare_scoped', family='advanced', name='Fixture games',
                                             match='Fixture games', new_only=True, channel='', team_token=None)
        self.dialog.yesno.assert_not_called()
        worker.poll.return_value = ManagerView('prepare_scoped', token='sealed-create', preview='2',
                                              plan=ScopedCreatePlan('advanced', 'Fixture games', 'Fixture games', True))
        self.dialog.yesno.return_value = True
        w.process_pending()
        self.dialog.yesno.assert_called_once()
        self.assertEqual(self.dialog.yesno.call_args.kwargs['defaultbutton'], 10)
        self.assertEqual(worker.submit.call_args.args, ('create',))
        self.assertEqual(worker.submit.call_args.kwargs, dict(token='sealed-create', confirmed=True))
        worker.submit.reset_mock()
        worker.poll.return_value = ManagerView('create')
        with patch.object(w._series_ui, '_show', return_value=True) as show:
            w.process_pending()
        show.assert_called_once_with(w._series_ui._generation, w.t('dvr_series_verified'))
        worker.submit.assert_not_called()  # Stay on Passes, without opening the manager list.
        self.assertEqual((w._route, w.getFocusId()), (Route('DVR'), 308))
        self.assertEqual(w._dvr.notice, 'dvr_series_verified')
        w.process_pending()
        self.assertNotIn(308, w._chrome.presented)
        self.pass_result(workers[-1], rows)
        self.assertEqual(w.getFocusId(), 308)

    def test_dvr_edit_pass_one_toggle_updates_preview_and_worker_owns_confirmation(self):
        workers, rows = self.connected_pass_fixture()
        self.w.dvr_write_allowed = lambda key: key == 'dvr_allow_pass_changes'
        w = self.w
        row = rule_rows([dict(rows[0].payload(), EQ={'SeriesID': 'SH-FIXTURE'})])[0]
        self.pass_result(workers[0], (row,))
        worker = Mock()
        worker.poll.return_value = None

        def drive(window):
            self.assertEqual(window.focus_id, 100)
            self.assertEqual(window.controls[205].properties['setText'], ('3 matches in the loaded listings',))
            window.onClick(100)
            self.assertEqual(window.controls[205].properties['setText'], ('1 match in the loaded listings',))
            window.onClick(100)
            window.onClick(100)
            self.assertEqual(window.focus_writes, [100])
            window.move('right')
            self.assertEqual(window.focus_id, 120)
            window.move('left')
            self.assertEqual(window.focus_id, 101)
            window.move('down')
            self.assertEqual(window.focus_id, 110)
            window.onClick(110)

        instances = self.pass_studio_fixture(drive)
        with patch('channels_dvr.series_manager_worker.SeriesManagerWorker', return_value=worker):
            self.click(303)
        worker.submit.assert_called_once_with('details', key=row.key)
        worker.poll.return_value = ManagerView('details', row=row, token='observed', actions=('scope',))
        w.process_pending()
        self.assertEqual(len(instances), 1)
        self.dialog.select.assert_not_called()
        self.dialog.input.assert_not_called()
        self.assertEqual(worker.submit.call_args.args, ('scope_preview',))
        self.assertEqual(worker.submit.call_args.kwargs, dict(token='observed', new_only=True, channel=''))
        self.dialog.yesno.assert_not_called()
        worker.poll.return_value = ManagerView('scope_preview', row=row, token='sealed-edit', scope=(True, '', 1))
        w.process_pending()
        self.assertEqual(worker.submit.call_args.args, ('abort',))
        self.assertEqual(self.dialog.yesno.call_args.kwargs['defaultbutton'], 10)

    def test_single_window_pass_trial_cancel_only_prompts_for_applied_changes(self):
        from channels_dvr.pass_workspace_ui import CANCEL, SAVE, PassWorkspace
        w = self.w
        window = Mock()
        model = PassWorkspace(window, w, self.gui, None, lambda: True)
        model.initialize()
        model.click(CANCEL)
        self.assertTrue(model.finished)
        self.dialog.yesno.assert_not_called()

        model = PassWorkspace(window, w, self.gui, None, lambda: True)
        model.initialize()
        model.value = 'Copper'
        model.click(104)
        self.assertEqual(model.draft.preview_conditions(), {'EQ': {}, 'IN': {'Title': 'Copper'}})
        model.click(SAVE)  # Even a synthetic click cannot authorize a draft write.
        self.assertFalse(model.finished)
        self.dialog.yesno.side_effect = [False, True]
        model.click(CANCEL)
        self.assertFalse(model.finished)
        model.click(CANCEL)
        self.assertTrue(model.finished)
        self.assertTrue(all(c.kwargs['defaultbutton'] == 10 for c in self.dialog.yesno.call_args_list))
        w._addon.setSettingBool.assert_not_called()
        w._addon.setSettingString.assert_not_called()

    def test_single_window_condition_edit_replaces_selected_and_clears_preview(self):
        from channels_dvr.pass_workspace_ui import PassWorkspace
        model = PassWorkspace(Mock(), self.w, self.gui, None, lambda: True)
        model.initialize()
        model.value = 'Copper'
        model.click(104)
        self.assertEqual(model.active_rule(), [('Title', 'IN', 'Copper')])
        model.matches = (('Old preview', '101'),)
        model.op, model.value = 'EQ', 'Copper Road'
        model.click(104)
        self.assertEqual(model.active_rule(), [('Title', 'EQ', 'Copper Road')])
        self.assertEqual(model.matches, ())
        model.click(105)
        self.assertEqual(model.active_rule(), [])

    def test_pass_workspace_back_offers_discard_for_unapplied_condition(self):
        from channels_dvr.pass_workspace_ui import CANCEL, PassWorkspace

        model = PassWorkspace(Mock(), self.w, self.gui, None, lambda: True)
        model.initialize()
        self.dialog.input.return_value = 'Typed but unapplied'
        model.post(103)
        model.tick()
        self.assertEqual(model.draft, model.initial)
        self.dialog.yesno.side_effect = [False, True]
        model.post(CANCEL)
        model.tick()
        self.assertFalse(model.finished)
        self.assertEqual(model.value, 'Typed but unapplied')
        model.post(CANCEL)
        model.tick()
        self.assertTrue(model.finished)
        self.assertIsNone(model.result)
        self.assertTrue(all(c.kwargs['defaultbutton'] == 10 for c in self.dialog.yesno.call_args_list))

    def test_pass_workspace_save_consumes_only_current_displayed_draft(self):
        from channels_dvr.pass_studio import PassForm
        from channels_dvr.pass_workspace_ui import CANCEL, SAVE, PassWorkspace

        w = self.w
        allowed = True
        w.dvr_write_allowed = lambda key: allowed and key == 'dvr_allow_pass_create'
        model = PassWorkspace(Mock(), w, self.gui, object(), lambda: True, PassForm('advanced', 'create'))
        model.initialize()
        model.value = 'Fixture Games'
        model.click(104)
        self.assertTrue(model.proposal().new_only)

        # A picker needs a new activation for any row whose meaning has changed.
        model.post(101)
        model.post(104)
        model.post(SAVE)
        model.tick()
        model.tick()
        self.assertEqual(model.section, 'fields')
        self.assertIsNone(model.result)
        self.assertCountEqual(model.active_rule(), [('Title', 'EQ', 'Fixture Games'), ('Tags', 'EQ', 'New')])
        model.click(100)
        self.assertIsNone(model.proposal())  # A chosen but unapplied condition is pending.
        model.click(106)
        self.assertIsNotNone(model.proposal())

        # Back wins over a queued review and only offers to discard local changes.
        model.post(SAVE)
        model.post(CANCEL)
        model.tick()
        self.assertFalse(model.finished)
        self.assertIsNone(model.result)
        self.assertEqual(self.dialog.yesno.call_args.kwargs['defaultbutton'], 10)

        model.post(SAVE)
        allowed = False
        model.tick()
        self.assertFalse(model.finished)
        self.assertIsNone(model.result)

    def test_pass_workspace_option_samples_survive_fast_focus_changes_and_block_review(self):
        from channels_dvr.pass_studio import PassForm
        from channels_dvr.pass_workspace_ui import OPTIONS, RERECORD, RULES, SAVE, SLIDERS, PassWorkspace

        w = self.w
        w.dvr_write_allowed = lambda key: key == 'dvr_allow_pass_create'
        window = Mock()
        controls = {ident: Mock() for ident in (*SLIDERS, RERECORD)}
        for ident, (_, values) in SLIDERS.items():
            controls[ident].getInt.return_value = values.index(0)
        controls[RERECORD].isSelected.return_value = False
        window.getControl.side_effect = lambda ident: controls[ident] if ident in controls else Mock()
        window.getFocusId.return_value = RULES  # Remote has already left both changed controls.
        model = PassWorkspace(window, w, self.gui, object(), lambda: True, PassForm('advanced', 'create'))
        model.initialize()
        model.value = 'Fixture Games'
        model.click(104)
        model.post(OPTIONS)
        model.post(SAVE)
        model.tick()
        self.assertEqual(model.section, 'options')
        controls[140].getInt.return_value = SLIDERS[140][1].index(30)
        controls[141].getInt.return_value = SLIDERS[141][1].index(-30)
        model.post(RULES)
        model.tick()
        self.assertEqual((model.draft.payload()['PaddingStart'], model.draft.payload()['PaddingEnd']),
                         (30, -30))
        self.assertEqual(model.section, 'rules')
        model.post(SAVE)
        model.tick()
        self.assertIsNone(model.result)

    def test_pass_workspace_explains_how_to_recover_the_same_title(self):
        from channels_dvr.pass_studio import PassForm
        from channels_dvr.pass_workspace_ui import PassWorkspace

        w = self.w
        w.dvr_write_allowed = lambda key: key == 'dvr_allow_pass_create'
        model = PassWorkspace(Mock(), w, self.gui, object(), lambda: True, PassForm('advanced', 'create'))
        model.initialize()
        model.value = 'Fixture Games'
        model.click(104)
        original = model.draft
        self.assertIsNotNone(model.proposal())
        model.draft = original.options(PaddingStart=30)
        self.assertIsNone(model.proposal())
        self.assertEqual(model._save_hint(), 'pass_workspace_restore_options')
        model.draft = original
        self.assertEqual(model.proposal().match, 'Fixture Games')
        model.op = 'IN'
        model.click(104)
        self.assertIsNone(model.proposal())
        self.assertEqual(model._save_hint(), 'pass_workspace_not_qualified')
        model.draft = original
        self.assertEqual(model.proposal().match, 'Fixture Games')

    def test_pass_workspace_editing_operator_replaces_original_title_only(self):
        from channels_dvr.pass_studio import PassForm
        from channels_dvr.pass_workspace_ui import PassWorkspace

        w = self.w
        w.dvr_write_allowed = lambda key: True
        form = PassForm('advanced', 'edit', match='Fixture Games', new_only=True)
        model = PassWorkspace(Mock(), w, self.gui, object(), lambda: True, form)
        model.initialize()
        self.assertEqual(model.active_rule()[model.chosen], ('Title', 'EQ', 'Fixture Games'))
        model.click(102)
        while model.op != 'IN':
            model.click(102)
        model.click(104)
        conditions = model.draft.preview_conditions()
        self.assertEqual(conditions['EQ'], {'Tags': 'New'})
        self.assertEqual(conditions['IN'], {'Title': 'Fixture Games'})
        self.assertIsNone(model.proposal())
        self.assertEqual(model._save_hint(), 'pass_workspace_not_qualified')

    def test_pass_workspace_duplicate_condition_keeps_the_existing_rule(self):
        from channels_dvr.pass_studio import PassForm
        from channels_dvr.pass_workspace_ui import PassWorkspace

        w = self.w
        w.dvr_write_allowed = lambda _: True
        window = Mock()
        model = PassWorkspace(window, w, self.gui, object(), lambda: True, PassForm('advanced', 'create'))
        model.initialize()
        model.value = 'Original fixture title'
        model.click(104)
        initial = model.draft
        model.click(106)
        self.dialog.input.return_value = 'Different fixture title'
        model.click(103)
        model.click(104)
        self.assertEqual(model.draft, initial)
        self.assertEqual(model.notice, w.t('pass_workspace_duplicate'))
        self.assertIsNone(model.proposal())
        for _ in model.active_rule():
            model.click(100)
            if model.field == 'Title':
                break
        self.assertEqual(model.proposal().match, 'Original fixture title')

    def test_pass_workspace_overflow_drops_queued_review(self):
        from channels_dvr.pass_studio import PassForm
        from channels_dvr.pass_workspace_ui import SAVE, PassWorkspace

        w = self.w
        w.dvr_write_allowed = lambda key: key == 'dvr_allow_pass_create'
        model = PassWorkspace(Mock(), w, self.gui, object(), lambda: True, PassForm('advanced', 'create'))
        model.initialize()
        model.value = 'Fixture Games'
        model.click(104)
        model.post(SAVE)
        for _ in range(20):
            model.post(106)
        model.tick()
        self.assertFalse(model.finished)
        self.assertEqual(model.notice, w.t('pass_workspace_input_retry'))
        model.post(SAVE)
        model.tick()
        self.assertTrue(model.finished)

    def test_pass_workspace_debounces_preview_and_distinguishes_unavailable_guide(self):
        from channels_dvr.pass_studio import LoadedGuide, MatchPreview
        from channels_dvr.pass_workspace_ui import MATCH, RESULTS, PassWorkspace

        w = self.w
        window = Mock()
        self.gui.ListItem = Mock()
        window.getFocusId.return_value = RESULTS
        clock = [0.0]
        guide = Mock(wraps=LoadedGuide('loading'))
        model = PassWorkspace(window, w, self.gui, object(), lambda: True, guide=guide, clock=lambda: clock[0])
        model.initialize()
        model.matches = (('Prior match', '9:00'),)
        model.paint_preview()
        model.value = 'First title'
        model.click(104)
        window.setFocusId.assert_called_with(MATCH)
        clock[0] = .2
        model.value = 'Second title'
        model.click(104)
        clock[0] = .3
        model.tick()
        guide.preview.assert_not_called()
        clock[0] = .5
        model.tick()
        guide.preview.assert_called_once()
        self.assertEqual(guide.preview.call_args.args[0].match, 'Second title')
        self.assertIn(w.t('pass_studio_guide_loading'), model.status)
        for state, label in (('unavailable', 'guide_unavailable'), ('partial', 'guide_partial_empty'),
                             ('ready', 'guide_zero')):
            with self.subTest(state=state):
                guide.preview.return_value = MatchPreview(state)
                model.post(MATCH)
                model.tick()
                self.assertIn(w.t('pass_studio_' + label), model.status)
        self.assertIsNone(model.result)
        w._metadata_loader.request.assert_not_called()
        w._recording_ui.request.assert_not_called()

    def draft_preview_settings(self):
        w = self.w
        self.settings_group('maintenance')
        config = DevelopmentConfig.from_address('192.0.2.50')
        w._development_config = config
        w._live_session = SimpleNamespace(incarnation=object(), _catalog_epoch=1, loading=False, close=Mock())
        w._addon.getSettingBool = lambda key: key == 'development_metadata_enabled'
        w._addon.getSettingString = Mock(side_effect=lambda key: config.origin if key == 'server_origin' else '')
        w._dashboard_ui.poll = Mock(return_value=False)
        w._series_manager = self.forbidden('Series control')
        w.render()
        self.assertEqual(w._recording_ui._current_config(), config)
        progress = SimpleNamespace(create=Mock(), iscanceled=Mock(return_value=False), close=Mock())
        self.gui.DialogProgress = Mock(return_value=progress)
        return progress

    def choose_draft_commands(self, *keys):
        selections = iter(keys)

        def choose(title, options):
            key = next(selections)
            return options.index(self.w.t(key)) if key in self.w.strings else options.index(key)

        self.dialog.select.side_effect = choose

    def test_settings_native_draft_reads_on_explicit_preview_and_preserves_local_edits(self):
        from test_metadata_http import FakeOpener, FakeResponse, status_response

        w = self.w
        self.assertIsNone(command_label(w, 'pass.rules_draft'))
        progress = self.draft_preview_settings()
        row = dict(Title='Matched airing', Time=2000000900, Duration=1800, Channel='29.1', OriginalDate='2026-12-10')
        opener = FakeOpener(status_response('2026.12.10.1340'), FakeResponse(json.dumps([row]).encode()))
        transport_threads = []
        opener.on_open = lambda: transport_threads.append(get_ident())
        progress.create.side_effect = lambda *_: self.assertTrue(w._dispatcher.modal_active)
        self.choose_draft_commands('pass_draft_advanced', 'pass_draft_condition', 'Title',
                                   'pass_rule_contains', 'pass_draft_condition', 'pass_draft_retention',
                                   'pass_draft_last', '5', 'pass_draft_review', 'pass_draft_preview',
                                   'pass_draft_review', 'close')

        def value(*args, **kwargs):
            self.assertEqual(opener.calls, [])
            return 'Copper'

        def viewer(title, body):
            self.assertEqual(get_ident(), owner)
            if title == w.t('pass_draft_review') and self.dialog.textviewer.call_count == 1:
                self.assertEqual(opener.calls, [])

        owner = get_ident()
        self.dialog.input.side_effect = value
        self.dialog.textviewer.side_effect = viewer
        with patch('channels_dvr.pass_http.build_opener', return_value=opener):
            open_draft(w, self.gui)
        self.assertEqual([(req.method, req.full_url) for req, _ in opener.calls],
                         [('GET', 'http://192.0.2.50:8089/status'), ('POST', 'http://192.0.2.50:8089/dvr/rules/test')])
        self.assertEqual(json.loads(opener.calls[1][0].data), {'EQ': {}, 'IN': {'Title': 'Copper'}})
        self.assertEqual(len(transport_threads), 2)
        self.assertTrue(all(thread != owner for thread in transport_threads))
        before, result, after = (call.args[1] for call in self.dialog.textviewer.call_args_list)
        self.assertEqual(before, after)
        self.assertIn('last / 5', after)
        self.assertIn('Matched airing', result)
        self.assertIn('29.1', result)
        self.assertIn('2026-12-10', result)
        progress.create.assert_called_once_with(w.t('pass_draft_preview'), w.t('pass_draft_preview_loading'))
        progress.close.assert_called_once()
        self.dialog.ok.assert_not_called()
        self.dialog.yesno.assert_not_called()
        w._addon.setSettingBool.assert_not_called()
        w._addon.setSettingString.assert_not_called()
        w._series_manager.assert_not_called()
        self.assertEqual(w.view, 'Settings')

    def test_settings_draft_empty_rule_and_failed_native_response_do_not_show_matches(self):
        from test_metadata_http import FakeOpener, FakeResponse, status_response

        w = self.w
        progress = self.draft_preview_settings()
        opener = FakeOpener(status_response('2026.12.10.1340'), FakeResponse(b'{"private":"error"}'))
        self.choose_draft_commands('pass_draft_advanced', 'pass_draft_preview',
                                   'pass_draft_channel', 'pass_draft_channel',
                                   'pass_draft_preview', 'pass_draft_review', 'close')
        self.dialog.input.return_value = '29.1'
        with patch('channels_dvr.pass_http.build_opener', return_value=opener):
            open_draft(w, self.gui)
        self.assertEqual(len(opener.calls), 2)
        self.assertEqual([c.args[1] for c in self.dialog.ok.call_args_list],
                         [w.t('pass_draft_preview_invalid'), w.t('pass_draft_preview_error')])
        progress.create.assert_called_once()
        self.dialog.textviewer.assert_called_once()
        self.assertIn('Channel is 29.1', self.dialog.textviewer.call_args.args[1])

    def test_settings_draft_rejects_late_result_and_rebind_after_connection_change(self):
        from test_metadata_http import FakeOpener, FakeResponse, status_response

        w = self.w
        progress = self.draft_preview_settings()
        opener = FakeOpener(status_response('2026.12.10.1340'), FakeResponse())
        progress.close.side_effect = lambda: setattr(w._addon.getSettingString, 'side_effect',
                                                     lambda _: '192.0.2.51')
        self.choose_draft_commands('pass_draft_team', 'pass_draft_preview', 'pass_draft_preview', 'close')
        self.dialog.input.return_value = 'TEAM-fixture'
        with patch('channels_dvr.pass_http.build_opener', return_value=opener):
            open_draft(w, self.gui)
        self.assertEqual([req.selector for req, _ in opener.calls], ['/status', '/dvr/rules/test'])
        self.dialog.textviewer.assert_not_called()
        self.assertEqual([c.args[1] for c in self.dialog.ok.call_args_list], [w.t('pass_draft_preview_stale')] * 2)

    def test_settings_draft_cancel_during_status_prevents_matcher_post_and_overlap(self):
        from test_metadata_http import FakeOpener, status_response

        w = self.w
        progress = self.draft_preview_settings()
        entered, release = Signal(), Signal()

        def hold_status():
            entered.set()
            if not release.wait(2):
                raise AssertionError('test did not release the fake status response')

        opener = FakeOpener(status_response('2026.12.10.1340'))
        opener.on_open = hold_status
        progress.iscanceled.side_effect = lambda: entered.is_set()
        self.choose_draft_commands('pass_draft_series', 'pass_draft_preview', 'pass_draft_preview', 'close')
        self.dialog.input.return_value = 'SH-fixture'
        try:
            with patch('channels_dvr.pass_http.build_opener', return_value=opener):
                open_draft(w, self.gui)
            run = w._draft_preview_run
            self.assertTrue(run.stop.is_set())
            self.assertFalse(run.done.is_set())
        finally:
            release.set()
        self.assertTrue(run.done.wait(1))
        self.assertEqual([req.selector for req, _ in opener.calls], ['/status'])
        progress.close.assert_called_once()
        self.dialog.ok.assert_called_once_with(w.t('pass_draft_preview'), w.t('preview_pending'))
        self.dialog.textviewer.assert_not_called()

    def test_late_pass_reads_do_not_publish_or_replay_and_refresh_restores_exact_id(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        w._series_manager = self.forbidden('Series control')
        self.assertTrue(w._current_data().loading)
        w._dvr.request_refresh()  # A pending DVR read coalesces.
        self.assertEqual(len(workers), 1)
        workers[0].finished = False
        self.click(230)
        workers[0].close.assert_called_once()
        workers[0].poll.return_value = ManagerView('browse', rows=(rows[0],))
        self.click(231)
        self.assertTrue(w._current_data().loading)
        self.assertEqual(self.hits('row'), {})
        self.assertEqual(len(workers), 1)
        workers[0].finished = True
        w.process_pending()
        self.pass_result(workers[1], rows)
        self.click(self.hits('row')[('test-advanced',)])
        self.assertIsNone(command_label(w, 'dvr.manage'))
        self.settings_refresh()
        self.pass_result(workers[2], tuple(reversed(rows)))
        self.assertEqual((w._dvr.selected().key, w._dvr.position), ('test-advanced', 0))
        self.settings_refresh()
        self.pass_result(workers[3], rows[:1])
        self.assertEqual((w._dvr.selected().key, w._dvr.position), ('test-series', 0))
        stale = w._chrome.capture(304)
        self.click(230)
        w._dispatcher.post(('chrome', stale))
        w.process_pending()
        w._series_manager.assert_not_called()
        for worker in workers:
            worker.submit.assert_called_once_with('browse')

    def test_series_entry_routes_exact_selected_row_and_explicit_status_only(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        manager = Mock()
        w._series_manager = Mock(return_value=manager)
        self.pass_result(workers[0], rows)
        self.click(CONTENT)
        manager.request_dvr.assert_not_called()
        self.assertEqual(w.controls[304].properties['setLabel'], (w.t('dvr_manage'),))
        self.assertEqual(w.controls[306].properties['setLabel'], (w.t('search'),))
        previous_right = 0
        self.assertNotIn(305, w._chrome.presented)  # Remote Back stays available.
        for ident in (230, 231, 300, 304, 306):
            props = w.controls[ident].properties
            x, y = props['setPosition']
            right = (x + props.get('setWidth', (280,))[0]) / 3
            self.assertLess(previous_right, x/3)
            self.assertLessEqual(right, 640)
            self.assertEqual(y, 242)
            previous_right = right
        w._dvr.notice = 'dvr_series_verified'
        self.click(304)
        subject, current, finish = manager.request_dvr.call_args.args
        self.assertIs(subject, rows[0])
        self.assertTrue(current())
        self.assertIsNone(w._dvr.notice)
        self.click(self.hits('row')[('test-advanced',)])
        self.assertFalse(current())
        self.assertTrue(manager.request_dvr.call_args.kwargs['source_current']())
        finish(ManagerView('rename', error='pending'))
        w.process_pending()
        self.assertEqual(w._dvr.notice, 'dvr_series_pending')
        self.assertEqual(w.controls[115].properties['setLabel'], (w.t('dvr_series_pending'),))
        self.click(self.hits('row')[('test-series',)])
        self.assertIsNone(command_label(w, 'dvr.manage'))
        self.settings_group('maintenance')
        self.click(self.hits('row')[('dvr.status',)])
        subject, status_current, _ = manager.request_dvr.call_args.args
        self.assertIsNone(subject)
        self.assertTrue(status_current())
        self.enter('DVR')
        self.click(230)
        self.assertFalse(current())
        self.assertFalse(status_current())
        self.assertIsNone(command_label(w, 'recording.status'))

    def test_passes_status_finishes_on_scheduled_only_for_the_same_source(self):
        for same_source in (True, False):
            with self.subTest(same_source=same_source):
                if not same_source:
                    self.w = self.window()
                workers, rows = self.connected_pass_fixture()
                w = self.w
                self.pass_result(workers[0], rows)
                w._dvr.notice = 'dvr_series_pending'
                w.render()
                self.assertIsNone(w._chrome.capture(303))

                self.gui.DLG_YESNO_NO_BTN = 10  # Inert SDK stub; no confirmation is expected.
                manager = w._series_manager(self.gui)
                worker = SimpleNamespace(submit=Mock(return_value=True), poll=Mock(return_value=None), close=Mock())
                manager._profile = lambda: '/unused-test-profile'
                manager._factory = Mock(return_value=worker)
                manager._viewer = self.forbidden('cross-route Series result dialog')
                self.settings_group('maintenance')
                self.click(self.hits('row')[('dvr.status',)])
                worker.submit.assert_called_once_with('status')

                self.enter('DVR')
                self.click(230)
                self.assertEqual(w._dvr.tab, 'dvr.scheduled')
                if not same_source:
                    w._live_session.incarnation = object()
                worker.poll.return_value = ManagerView('status', status_outcome='verified')
                w.process_pending()
                self.assertEqual(w._dvr.notice, 'dvr_series_verified' if same_source else 'dvr_series_pending')
                self.assertEqual(w._dvr.tab, 'dvr.scheduled')
                manager._viewer.assert_not_called()
                worker.submit.assert_called_once_with('status')

                w.render()  # Publish fresh tab input after the simulated incarnation change.
                self.click(231)
                self.assertEqual(w._dvr.tab, 'dvr.passes')
                self.assertEqual(len(workers), 2)
                self.pass_result(workers[-1], rows)
                self.assertEqual(command_label(w, 'dvr.manage') is not None, same_source)

    def test_confirmed_series_success_refreshes_without_moving_the_other_selection(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        manager = Mock()
        w._series_manager = Mock(return_value=manager)
        self.pass_result(workers[0], rows)
        self.click(304)
        _, review_current, finish = manager.request_dvr.call_args.args
        self.click(self.hits('row')[('test-advanced',)])
        self.assertFalse(review_current())
        finish(ManagerView('pause'))
        w.process_pending()
        self.assertTrue(w._current_data().loading)
        workers[1].submit.assert_called_once_with('browse')
        paused = rule_rows([dict(rows[0].payload(), Paused=True)])[0]
        self.pass_result(workers[1], (paused, rows[1]))
        self.assertEqual(w._dvr.selected().key, 'test-advanced')
        self.assertIs(w._current_data().items[0].payload()['Paused'], True)
        self.assertEqual(w.controls[115].properties['setLabel'], (w.t('dvr_series_verified'),))

    def test_pass_read_states_never_offer_controls_from_unsupported_or_old_data(self):
        workers, rows = self.connected_pass_fixture()
        w = self.w
        w.dvr_write_allowed = lambda _: True
        for index, (error, state) in enumerate((('network', DataState.OUTAGE), ('source', DataState.UNSUPPORTED),
                                               ('schema', DataState.MALFORMED), (None, DataState.EMPTY))):
            workers[index].poll.return_value = ManagerView('browse', error=error, observed_at=w.utc_now())
            w.process_pending()
            self.assertEqual(w._current_data().state, state)
            self.assertFalse(self.hits('row'))
            self.assertIsNone(command_label(w, 'dvr.manage'))
            self.assertIsNone(command_label(w, 'dvr.new_pass'))
            self.assertIsNone(command_label(w, 'dvr.edit_pass'))
            self.settings_refresh()
            self.assertTrue(w._current_data().loading)
        self.pass_result(workers[4], rows)
        stamp = w._current_data().updated_at
        self.assertIsNotNone(command_label(w, 'dvr.manage'))
        self.assertIsNotNone(command_label(w, 'dvr.new_pass'))
        self.assertIsNotNone(command_label(w, 'dvr.edit_pass'))
        w.focus_writes.clear()
        w.utc_now = lambda: stamp + 61
        w.process_pending()
        self.assertTrue(w._current_data().stale)
        self.assertTrue(self.hits('row'))
        self.assertIsNone(command_label(w, 'dvr.manage'))
        self.assertIsNone(command_label(w, 'dvr.new_pass'))
        self.assertIsNone(command_label(w, 'dvr.edit_pass'))
        self.assertEqual(w.focus_writes, [])

    def test_guide_more_never_offers_series_when_disconnected_or_in_demo(self):
        w = self.w
        w._series_manager = self.forbidden('Series control')
        for demo in (False, True):
            with self.subTest(demo=demo):
                self.enter('Dashboard')
                if demo:
                    self.seed()
                self.enter('Guide')
                self.dialog.select.reset_mock()
                self.action(CONTEXT)  # Also reachable from the disconnected grid.
                self.dialog.select.assert_called_once()
                self.assertNotIn(w.t('series_manager'), self.dialog.select.call_args.args[1])
                self.assertFalse(execute_command(w, self.gui, 'series.manager'))
        w._series_manager.assert_not_called()


class HubBookmarkTests(unittest.TestCase):
    def setUp(self):
        self.a = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.10'))
        self.b = BookmarkScope.from_config(DevelopmentConfig.from_address('192.0.2.11'))
        self.channel = ChannelKey(self.a.namespace, 'antenna', '001')
        self.saved = HubBookmarks(
            self.a, guide_group='Favorites', guide_channel=self.channel,
            recordings_category='All', recordings_filter='dvr', recordings_sort='oldest',
            recording_selection=(self.a.namespace, 'dvr', '001'),
            dvr_tab='passes', recent_terms=('Café', 'Weather'), last_view='Recordings',
        )
        self.raw = encode_bookmarks(self.saved)

    def test_round_trip_is_closed_and_does_not_include_server_address(self):
        root = json.loads(self.raw)
        self.assertEqual(set(root), {
            'version', 'source', 'guide_group', 'guide_channel', 'last_live_channel', 'recordings_category',
            'recordings_filter', 'recordings_sort', 'recording_selection', 'dvr_tab',
            'recent_terms', 'last_view',
        })
        self.assertEqual(decode_bookmarks(self.a, self.raw), self.saved)
        self.assertNotIn(b'192.0.2.', self.raw)
        root.update(guide_time=123, programme={'title': 'not navigation'},
                    draft={'term': 'never keep'}, url='http://example.invalid/', password='not a bookmark')
        projected = decode_bookmarks(self.a, json.dumps(root).encode())
        assert projected is not None
        self.assertEqual(encode_bookmarks(projected), self.raw)

    def test_canonical_reconnect_and_distinct_servers_with_same_metadata_namespace(self):
        self.assertEqual(self.a.namespace, self.b.namespace)
        self.assertNotEqual(self.a.server_key, self.b.server_key)
        alias = DevelopmentConfig.from_address(' HTTP://192.0.2.10:8089/ ')
        self.assertEqual(BookmarkScope.from_config(alias), self.a)
        self.assertEqual(BookmarkScope.from_config(replace(alias, expected_version='test-build')), self.a)
        self.assertNotEqual(BookmarkScope.from_config(replace(alias, namespace='different')), self.a)
        self.assertIsNone(decode_bookmarks(self.b, self.raw))
        saved_b = HubBookmarks(self.b, last_view='DVR')
        raw_b = encode_bookmarks(saved_b)
        self.assertEqual(decode_bookmarks(self.b, raw_b), saved_b)
        self.assertIsNone(decode_bookmarks(self.a, raw_b))
        self.assertEqual(decode_bookmarks(BookmarkScope.from_config(alias), self.raw), self.saved)

    def test_missing_corrupt_and_unsupported_envelopes_are_not_snapshots(self):
        root = json.loads(self.raw)
        invalid = [None, b'', self.raw[:-1], b'\xff', b'[]', b'{}',
                   b'[' * 2000 + b']' * 2000, b' ' * (MAX_BOOKMARK_BYTES + 1),
                   self.raw.replace(b'"version":1', b'"version":1,"version":1'),
                   self.raw.replace(b'"version":1', b'"version":NaN')]
        for version in (0, 2, True, '1', 1.0):
            invalid.append(json.dumps(dict(root, version=version)).encode())
        for raw in invalid:
            with self.subTest(size=len(raw) if raw else 0):
                self.assertIsNone(decode_bookmarks(self.a, raw))

    def test_invalid_fields_drop_without_rebinding_selection_or_truncating_identity(self):
        root = json.loads(self.raw)
        root.update(guide_group={}, guide_channel=['antenna', '001' + 'x' * 128],
                    recordings_category='unknown', recordings_filter='cable',
                    recordings_sort=['title'], dvr_tab='https:example.invalid',
                    recent_terms=[{}, 'https://example.invalid/', 'one\u0000two', 'data:text/plain,x'], last_view='Search')
        self.assertEqual(decode_bookmarks(self.a, json.dumps(root).encode()), HubBookmarks(self.a))
        self.assertIsNone(replace(self.saved, recordings_filter='import').recording_selection)
        self.assertIsNone(replace(self.saved, recordings_category='Search').recording_selection)
        self.assertIsNone(replace(self.saved, recording_selection=('other', 'dvr', '001')).recording_selection)
        self.assertIsNone(replace(self.saved, guide_channel=ChannelKey('other', 'antenna', '001')).guide_channel)

    def test_recent_terms_are_bounded_cleaned_and_deduplicated_newest_first(self):
        candidate_terms = ('  Café  ', 'ＣＡＦÉ', '', 'x' * 129, 'file:///private',
                           *(str(i) for i in range(100)))
        model = replace(self.saved, recent_terms=candidate_terms)
        self.assertEqual(model.recent_terms, ('Café', *(str(i) for i in range(MAX_RECENT_TERMS - 1))))
        self.assertEqual(decode_bookmarks(self.a, encode_bookmarks(model)), model)
        largest = replace(self.saved, recent_terms=tuple('😀' * 127 + str(i) for i in range(MAX_RECENT_TERMS)))
        raw = encode_bookmarks(largest)
        self.assertLessEqual(len(raw), MAX_BOOKMARK_BYTES)
        self.assertEqual(decode_bookmarks(self.a, raw), largest)

    def test_guide_restore_uses_full_channel_key_and_current_group_membership(self):
        other = ChannelKey(self.a.namespace, 'cable', '001')
        groups = {'All': (other, self.channel), 'Favorites': (other, self.channel)}
        self.assertEqual(self.saved.guide_target(self.a, groups), ('Favorites', self.channel))
        self.assertEqual(self.saved.guide_target(self.a, {'All': (other,)}), ('All', other))
        self.assertEqual(self.saved.guide_target(self.a, {'Favorites': (other,)}), ('Favorites', other))
        self.assertEqual(self.saved.guide_target(self.b, groups), ('All', other))
        self.assertEqual(self.saved.guide_target(self.a, {}), (None, None))

    def test_dvr_restore_uses_available_stable_tab_keys(self):
        self.assertEqual(self.saved.dvr_target(self.a, ('scheduled', 'passes')), 'passes')
        self.assertEqual(self.saved.dvr_target(self.a, ('scheduled',)), 'scheduled')
        self.assertEqual(self.saved.dvr_target(self.b, ('scheduled', 'passes')), 'scheduled')
        self.assertIsNone(self.saved.dvr_target(self.a, ()))

    def test_recording_restore_matches_only_current_unambiguous_qualified_leaf(self):
        recording = Recording('001', 'Example', None, None, None, False, 100, 1800,
                              namespace=self.a.namespace, provenance='dvr')
        browser = LibraryBrowser((replace(recording, provenance='import'), recording))
        browser.set_mode('All')
        browser.set_provenance_filter('dvr')
        row_ids = tuple(row.id for row in browser.rows())
        self.assertEqual(self.saved.matching_recording_row(self.a, row_ids), repr(self.saved.recording_selection))
        self.assertIsNone(self.saved.matching_recording_row(self.b, row_ids))
        self.assertIsNone(self.saved.matching_recording_row(self.a, row_ids * 2))
        browser.set_provenance_filter('import')
        self.assertIsNone(self.saved.matching_recording_row(self.a, (row.id for row in browser.rows())))

    def test_startup_defaults_and_last_use_only_current_admitted_server(self):
        choose = partial(startup_destination, admission=StartupAdmission.ADMITTED, intent_current=True)
        for view in ('Dashboard', 'Guide', 'Recordings', 'DVR'):
            self.assertEqual(choose(view), view)
        for invalid in (None, '', 3, True, 'Scheduled', 'Search', 'Settings', 'guide', []):
            self.assertEqual(choose(invalid), 'Dashboard')
        self.assertEqual(choose(), 'Dashboard')
        self.assertEqual(choose('Last', source=self.a, bookmarks=self.saved), 'Recordings')
        self.assertEqual(choose('Last', source=self.b, bookmarks=self.saved), 'Dashboard')
        self.assertEqual(choose('Last', source=self.a), 'Dashboard')
        for preference in ('Guide', 'Last'):
            self.assertEqual(startup_destination(preference, admission=StartupAdmission.UNAVAILABLE, intent_current=True,
                                                 source=self.a, bookmarks=self.saved), 'Dashboard')

    def test_pending_and_superseded_launch_intent_do_not_select_automatic_route(self):
        self.assertIsNone(startup_destination('Guide', admission=StartupAdmission.PENDING, intent_current=True))
        for admission in StartupAdmission:
            self.assertIsNone(startup_destination('Guide', admission=admission, intent_current=False))
            self.assertIsNone(startup_destination('Guide', admission=admission, intent_current=True, launch_override=True))


if __name__ == '__main__':
    unittest.main()

class SourcesInspectTests(unittest.TestCase):
    def setUp(self):
        from channels_dvr.ui_text import FALLBACK, text
        from channels_dvr.models import Channel, ChannelKey
        self.config = object()
        self.rows = (
            Channel(ChannelKey('s','a','0'), '10.1', '[B]One[/B]', ('Guide station present',)),
            Channel(ChannelKey('s','b','0'), '10.1', 'Two', ('Guide station missing',)),
            Channel(ChannelKey('s','b','1'), '22.1', 'Three', ('Guide station unqualified',)),
        )
        session = SimpleNamespace(channel_inventory=Mock(return_value=(self.rows, 4, True)))
        self.window = SimpleNamespace(_dispatcher=SimpleNamespace(assert_owner=Mock()),
            _live_session=session, _closed=False, transient_demo_mode=False,
            _development_blocked=None, _development_config=self.config,
            _saved_config=lambda: self.config, get_setting=lambda key: key=='development_metadata_enabled',
            strings=FALLBACK, t=lambda key, **kwargs: text(FALLBACK, key, **kwargs))
        self.dialog = Mock()
        self.gui = SimpleNamespace(Dialog=lambda: self.dialog)

    def test_inventory_preserves_visibility_and_reported_station_status_without_exposing_ids(self):
        from channels_dvr.sources_ui import show
        self.dialog.select.side_effect = (2, -1)
        show(self.window, self.gui)
        self.assertEqual(self.dialog.select.call_args.args[1],
                         ['Overview and coverage', 'Source 1 | 1 listed', 'Source 2 | 2 listed'])
        title, body = self.dialog.textviewer.call_args.args
        self.assertEqual(title, 'Source 2 | 2 listed')
        self.assertIn('Hidden reported: 4', body)
        self.assertIn('may be out of date', body)
        self.assertIn('No guide station assigned', body)
        self.assertIn('Guide station unknown', body)
        self.assertNotIn('One', body)
        self.dialog.select.side_effect = (1, -1)
        show(self.window, self.gui)
        self.assertIn('［B］One［/B］', self.dialog.textviewer.call_args.args[1])
        self.assertNotIn('[B]', self.dialog.textviewer.call_args.args[1])
        self.dialog.yesno.assert_not_called()

    def test_inventory_labels_verified_source_names_without_changing_groups(self):
        from channels_dvr.sources_ui import show
        rows = (replace(self.rows[0], source_name="Roof [A]"), *self.rows[1:])
        self.window._live_session.channel_inventory.return_value = (rows, 4, False)
        self.dialog.select.side_effect = (1, -1)
        show(self.window, self.gui)
        self.assertEqual(self.dialog.select.call_args.args[1],
                         ['Overview and coverage', 'Roof (A) | 1 listed', 'Source 2 | 2 listed'])
        self.assertEqual(self.dialog.textviewer.call_args.args[0], 'Roof (A) | 1 listed')

    def test_snapshot_change_and_different_config_abort_browsing(self):
        from channels_dvr.sources_ui import show
        self.dialog.select.return_value = 1
        self.window._live_session.channel_inventory.side_effect = [
            (self.rows, 4, False), (self.rows[1:], 4, False)]
        show(self.window, self.gui)
        self.dialog.textviewer.assert_not_called()
        self.assertIn('channel list changed', self.dialog.ok.call_args.args[1])
        self.window._saved_config = lambda: object()
        show(self.window, self.gui)
        self.assertIn('No DVR channel list', self.dialog.ok.call_args.args[1])

    def _long_lineup(self):
        from channels_dvr.models import Channel, ChannelKey
        rows = tuple(Channel(ChannelKey('s', 'a', str(i)), str(i), f'Test station #{i}')
                     for i in range(1, 156))
        self.window._live_session.channel_inventory.return_value = (rows, None, False)
        return rows

    def test_long_lineup_can_open_the_last_page_without_a_network_read(self):
        from channels_dvr.sources_ui import show
        self._long_lineup()
        self.dialog.select.side_effect = (1, 3, -1, -1)
        show(self.window, self.gui)
        self.assertEqual(self.dialog.select.call_args_list[1].args[1], [
            'Channels 1–50 of 155', 'Channels 51–100 of 155',
            'Channels 101–150 of 155', 'Channels 151–155 of 155'])
        body = self.dialog.textviewer.call_args.args[1]
        self.assertIn('Test station #155', body)
        self.assertNotIn('Test station #150', body)
        self.dialog.yesno.assert_not_called()

    def test_changed_snapshot_at_page_selection_does_not_show_stale_channels(self):
        from channels_dvr.sources_ui import show
        rows = self._long_lineup()
        self.window._live_session.channel_inventory.side_effect = [
            (rows, None, False), (rows, None, False), (rows[1:], None, False)]
        self.dialog.select.side_effect = (1, 3)
        show(self.window, self.gui)
        self.dialog.textviewer.assert_not_called()
        self.assertIn('channel list changed', self.dialog.ok.call_args.args[1])

    def test_back_returns_to_the_same_page_then_source(self):
        from channels_dvr.sources_ui import show
        self._long_lineup()
        self.dialog.select.side_effect = (1, 3, -1, -1)
        show(self.window, self.gui)
        calls = self.dialog.select.call_args_list
        self.assertEqual([c.kwargs['preselect'] for c in calls], [0, 0, 3, 1])
        self.assertEqual(calls[2].args[0], 'Source 1 | 155 listed')
        self.assertEqual(calls[3].args[0], 'Sources & channels')
        self.dialog.textviewer.assert_called_once()


class DvrNativeRowTests(unittest.TestCase):
    def test_native_dvr_observations_are_not_playable_or_folder_items(self):
        from channels_dvr.browser import Row
        from channels_dvr.dvr_list_ui import item
        gui = Mock()
        row = Row('internal-id', 'Combined', 'Read-only detail', headline='Example', caption='6:00 PM')
        native = item(gui, row, True)
        gui.ListItem.assert_called_once_with(label='Example', label2='6:00 PM', offscreen=True)
        native.setProperty.assert_any_call('IsPlayable', 'false')
        native.setProperty.assert_any_call('HubSelected', '1')
        native.getVideoInfoTag.assert_not_called()


class DisplayLayoutChoicesTests(unittest.TestCase):
    def test_only_each_surfaces_whitelisted_alternative_is_accepted(self):
        from channels_dvr.list_layouts import decode
        self.assertEqual(decode('posters|compact|details'),
                         {'library': 'posters', 'scheduled': 'compact', 'passes': 'details'})
        self.assertEqual(decode('compact|posters|unknown'),
                         {'library': 'details', 'scheduled': 'details', 'passes': 'details'})
        self.assertEqual(decode(None), decode(''))
