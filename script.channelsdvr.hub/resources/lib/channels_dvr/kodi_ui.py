"""Kodi WindowXML adapter. Callbacks enqueue; the owner renders."""

from __future__ import annotations

import os
from collections.abc import Sequence
from time import monotonic, perf_counter, time
from typing import Protocol

import xbmc
import xbmcgui

from .cache_maintenance_ui import CacheMaintenance
from .browser import Row, scheduled_rows
from .dvr_ui import DvrUI, PassRows
from .dvr_write_controls import WRITE_KEYS, gui_policy
from .kodi_compat import connection_host, default_no_button, matrix_confirmation_available, no_native_modal
from .event_details_ui import show_event_details
from .guide import GuideController, Selection
from .guide_runtime import GuideRuntime, display_repository
from .guide_response_ui import can_scroll_retained
from .guide_fixture_data import FixtureMode as FixtureMode
from .guide_gap import selected_delivery_gap, show_station_gap, slot_scope
from .guide_render import RenderMemo, draw, ensure_pool
from .guide_screen import (
    hide_guide, paint_empty_guide, paint_guide, paint_guide_notice, paint_source_notice,
    prepare_guide, station_rows,
)
from .guide_interaction import GuideInteraction
from .guide_library_match import IdleLibraryMatch
from .guide_library_actions import LibraryActions
from .guide_fixtures import cancel_large, install_fixture, tick_large
from .hub_session_ui import HubSessionUI
from .library import LibraryBrowser, PAGE_ROWS
from .metrics import GuiMetrics
from .live_loader import DevelopmentConfig, MetadataLoader
from .live_session import DevelopmentRepository, LiveDataSession
from .metadata_http import MetadataError
from .newbuild_compatibility import BASE_MINIMUM_DVR_BUILD
from .models import Channel, ChannelKey, Event, Job, Recording
from .normalization import DataState
from .repository import MockRepository as MockRepository
from .recording_ui import RecordingUI
from .storage_ui import StorageUI
from .search import ProgrammeSearchIndex, normalize_query
from .search_projection import SearchId
from .session import OfflineDataSession, Presentation
from .series_manager_models import RuleRow
from .ui_dispatch import UiDispatcher
from .ui_text import capture, text
from .kodi_favourites import add_shortcut
from .ui_navigation import execute_command
from .ui_routes import Route, SearchOrigin, SearchReturn, VIEW_KEYS, enter, launch_view, presentation_scope
from .ui_hits import Hit
from .ui_modal import ModalGui, dialog_for, modal_call, modal_input
from . import dvr_list_ui, library_list_ui, list_layouts, settings_grid
from .ui_search import SearchUI
from .ui_status import STATUS_KEYS
from .ui_recordings import progress_notice
from .sync_status import recordings_line, status_tick
from .artwork_ui import ArtworkUI, show_media_details
from .playback_ui import PlaybackUI
from . import live_inputstreams
from .dashboard_ui import DashboardUI
from .time_display import DEFAULT as DEFAULT_TIME, TimeDisplay
from .hub_theme import DEFAULT as DEFAULT_THEME, select_theme
from .ui_chrome import CONTENT, BACK, CONTEXT, DOWN, LEFT, NAV_BACK, RIGHT, UP, WindowChrome


class SettingsProtocol(Protocol):
    def getAddonInfo(self, key: str, /) -> str: ...
    def getSettingString(self, key: str, /) -> str: ...
    def getSettingBool(self, key: str, /) -> bool: ...
    def setSettingString(self, key: str, value: str, /) -> bool: ...
    def setSettingBool(self, key: str, value: bool, /) -> bool: ...
    def openSettings(self) -> None: ...


class ChannelsWindow(xbmcgui.WindowXML):
    def __init__(self, *args, **kwargs):
        requested_view = kwargs.pop('start_view', None)
        self.theme = kwargs.pop('theme', DEFAULT_THEME)
        self.time_display = kwargs.pop('time_display', DEFAULT_TIME)
        start_view = launch_view(requested_view or 'Dashboard')
        super().__init__(*args, **kwargs)
        self._dispatcher = UiDispatcher(guide_directions=(LEFT, RIGHT, UP, DOWN), back_actions=(BACK, NAV_BACK))
        self._closed = False
        self._paint_pending = False
        self._addon: SettingsProtocol | None = None
        self.strings = capture()
        self._strings_bound = False
        self.transient_demo_mode = False
        self._metadata_loader = MetadataLoader()
        self._live_session: LiveDataSession | None = None
        self._development_config: DevelopmentConfig | None = None
        self._development_blocked: str | None = None
        self._config_save_failed = False
        self._intended_anchor: int | None = None
        self._status_tick: float | None = None
        self._continue_notice = ''
        self.repository: MockRepository = DevelopmentRepository(0, (0, 7200))
        self.guide = GuideController(display_repository(self.repository), deferred=True)
        self._route = Route(start_view)
        self._automatic_launch = requested_view is None
        self._hub_session = HubSessionUI(self)
        self._guide_return: tuple[str, Selection, int, int] | None = None
        self._search_return: SearchReturn | None = None
        self._search_origin: SearchOrigin | None = None
        self._dvr_return: tuple | None = None
        self._native_window: int | None = None
        self.positions: dict[str, int] = {}
        self._dvr_selected: str | None = None
        self._dvr_rows_key: tuple | None = None
        self._dvr_rows: tuple[Row, ...] = ()
        self._hit_plan: list[Hit] = []
        self.pool: list[tuple[xbmcgui.ControlImage, xbmcgui.ControlLabel]] = []
        self._guide_ticks: list[xbmcgui.ControlImage] = []
        self._guide_job_icons: list[xbmcgui.ControlImage] = []
        self.initialized = False
        self.path = ""
        self.metrics = GuiMetrics()
        self._visible_count = 0
        self._render_memo = RenderMemo()
        self.stress_fixture = False
        self._large_fixture = False
        self._large_exercise = None
        self.exercise_summary = ''
        self.data_session = OfflineDataSession(self.repository)
        self.library = LibraryBrowser(self.repository.recordings, stamp=self.time_display.stamp)
        self.search_query = ""
        self.search_selection: SearchId | None = None
        self._search_index: ProgrammeSearchIndex | None = None
        self._search_snapshot: tuple[Event, ...] | None = None
        self._search_channels: tuple[Channel, ...] | None = None
        self._search_ui = SearchUI(self)
        self._dvr_write_policy = gui_policy(xbmcgui, matrix_timer=self._matrix_confirmation)
        self._dvr_permissions_tick = 0.0
        self._recording_ui = RecordingUI(self)
        self._storage_ui = StorageUI(self)
        self._series_ui = None
        self._dvr = DvrUI(self)
        self._guide_runtime = GuideRuntime(self, standard_cache=True)
        self._cache_maintenance = CacheMaintenance(self, xbmcgui)
        self._artwork_ui = ArtworkUI(self)
        self._guide_input = GuideInteraction(self, xbmcgui, IdleLibraryMatch(getattr(xbmc, "executeJSONRPC", None)))
        self._library_actions = LibraryActions(getattr(xbmc, "executeJSONRPC", None), host=xbmc)
        self._playback_ui = PlaybackUI(self)
        self._dashboard_ui = DashboardUI(self, timestamp=self._dashboard_timestamp)
        self._chrome = WindowChrome(self, theme=self.theme)

    def add_kodi_favourite(self, view, title):
        self._dispatcher.assert_owner()
        return add_shortcut(xbmc.executeJSONRPC, view, title)

    def onInit(self):
        self._dispatcher.post(("initialize", None))

    def onAction(self, action):
        ident = action.getId()
        if (ident in (xbmcgui.ACTION_MOUSE_LEFT_CLICK, xbmcgui.ACTION_SELECT_ITEM)
                and self._large_exercise is None):
            # onClick owns activation. Raw companions can still revoke live
            # review authority, which begins after the activation is dispatched.
            self._dispatcher.note_raw_activation()
            return
        self._dispatcher.post(("action", self._chrome.capture_action(ident)))

    def onClick(self, control_id):
        self._dispatcher.post(('chrome', self._chrome.capture(control_id)))

    def onFocus(self, control_id):
        if not self._chrome.capture_grid_focus(control_id):
            self._dispatcher.leave_guide_grid()

    @property
    def view(self) -> str:
        return self._route.view

    @property
    def _matrix_confirmation(self):
        return matrix_confirmation_available(xbmc, xbmcgui)

    def _owns_input(self):
        if not self.initialized or self._native_window is None or self._dispatcher.modal_active:
            return False
        try:
            return xbmcgui.getCurrentWindowId() == self._native_window
        except (RuntimeError, TypeError, ValueError):
            return False

    def _owns_playback_foreground(self) -> bool:
        """Require the Hub and no native modal."""
        self._dispatcher.assert_owner()
        try:
            if self._closed or not self._owns_input():
                return False
            return no_native_modal(xbmcgui)
        except Exception:
            return False

    def process_pending(self) -> None:
        self._dispatcher.assert_owner()
        if self._closed or self._dispatcher.modal_active:
            return
        if monotonic() >= self._dvr_permissions_tick:
            self._refresh_dvr_permissions()
        self._revoke_demo()
        self._guide_input.publish_grid()
        for kind, value in self._dispatcher.dispatch():
            if self._closed:
                break
            if kind != 'guide_direction':
                self._guide_input.flush_grid()  # Publish hit/command state before any ordinary input or modal.
            if kind == "initialize":
                with modal_input(self):
                    self._initialize()
            elif not self._owns_input():
                continue
            else:
                self._chrome.playback_return = None
                if self.view == 'DVR':
                    self._dvr.note_input()
                self._guide_runtime.note_input()
                previous = self._hub_session.input_state()
                if kind == 'guide_direction':
                    self._guide_input.direction(value)
                elif kind == "action":
                    self._handle_action(value)
                elif kind == 'chrome' and not self._guide_input.picker.pending:
                    cancel_large(self, 'click')
                    self._chrome.click(value, xbmcgui)
                self._hub_session.note_input(previous)
                self._guide_input.publish_grid()
        if not self._closed:
            self._guide_input.picker.open_pending()
        # Wait for onInit before painting.
        if not self.initialized:
            return
        if not self._closed:
            self._guide_input.flush_grid()
            self._cache_maintenance.poll()
            changed = self._guide_runtime.poll()
            if self.initialized:
                changed = self._hub_session.poll() or changed
                self._guide_runtime.automatic_refresh()
            changed = self._dvr.poll() or changed
            changed = self._artwork_ui.poll() or changed
            changed = self._dashboard_ui.poll() or changed
            if not self._closed and (changed or self._paint_pending):
                self.render()
            self._guide_input.poll()
        status_tick(self)
        if not self._closed:
            self._recording_ui.poll()
            self._storage_ui.poll()
            self._playback_ui.poll(ModalGui(self, xbmcgui))
            if self._series_ui is not None:
                self._series_ui.poll()
            tick_large(self)

    def shutdown(self, *, close_native=True) -> None:
        self._dispatcher.assert_owner()
        if self._closed:
            return
        if self._series_ui is not None:
            self._series_ui.close()  # Revoke Series admission before other teardown.
        self._hub_session.close()
        self._closed = True
        self._dvr_write_policy.revoke()
        self._dashboard_ui.close()
        self._search_ui.close()
        self._playback_ui.close()
        self._artwork_ui.close()
        self._guide_input.match.close()
        cancel_large(self, "window closed")
        self._recording_ui.close()
        self._storage_ui.close()
        self._dvr.refresh()
        self._guide_runtime.close()
        self._dispatcher.close()
        self._chrome.reset()
        if close_native:
            super().close()
        self._artwork_ui.detached()

    def close(self):
        self.shutdown()

    def _series_manager(self, gui):
        from .series_manager_ui import SeriesManagerUI
        from .series_manager_worker import SeriesManagerWorker
        from .pass_ui import _programme_scope
        from .pass_studio_ui import open_editor
        self._dispatcher.assert_owner()
        if self._series_ui is None:
            self._series_ui = SeriesManagerUI(assert_owner=self._dispatcher.assert_owner,
                dialog=ModalGui(self, gui).Dialog, profile=self._recording_ui._programme_profile,
                write_allowed=self.dvr_write_allowed,
                worker_factory=lambda config, profile: SeriesManagerWorker(
                    config, profile, write_allowed=self._dvr_write_policy.allows),
                config=lambda: None if self._guide_runtime._mode is not None else self._recording_ui._current_config(),
                selection=self._series_selection,
                viewer=lambda heading, body: _programme_scope(self.path, heading, body, self.strings, modal_owner=self),
                source_scope=lambda: self._recording_ui.preview._control_context()[0],
                strings=self.strings, default_no=default_no_button(gui),
                editor=lambda form: open_editor(self, gui, form),
                presentation_scope=lambda: presentation_scope(self), status_finished=self._dvr.status_finished,
                timestamp=lambda stamp: self.time_display.stamp(stamp, seconds=True))
        return self._series_ui

    def _series_selection(self):
        self._dispatcher.assert_owner()
        if (self.view != 'Guide' or self._live_session is None or self._live_session.loading
                or not self._current_data().can_browse):
            return None
        event = self.selected_indexed_event()
        return event if self.guide.event_action_allowed(event) else None

    def _initialize(self) -> None:
        self._dispatcher.fence_input()
        self.guide.set_channel_order(self.get_setting('guide_channel_order'))
        self._native_window = xbmcgui.getCurrentWindowId()
        if not self._strings_bound:
            self.strings = capture(getattr(self._addon, 'getLocalizedString', None))
            self._strings_bound = self._addon is not None
            self.guide.strings = self.strings
            self.guide.projection.strings = self.strings
            self.guide.projection.snapshot = None
            self.guide.projection.update(self.guide.repository.channels)
            self.data_session.strings = self.strings
            self.library.bind_strings(self.strings)
            if self._live_session is not None:
                self._live_session.strings = self.strings
                self._live_session.channel_projection.strings = self.strings
                self._live_session.channel_projection.snapshot = None
        cancel_large(self, "window initialized")
        self._render_memo.reset()
        resume = self._chrome.reset(resume=True)
        self._artwork_ui.reset()
        self.metrics.initialized()
        first_setup = (not self.initialized and self._automatic_launch and self.view == 'Dashboard'
                       and self._addon is not None and self._saved_config() is None)
        if not self.initialized:
            self.initialized = True
            if self.get_setting("development_metadata_enabled") is True:
                config = self._saved_config()
                if config is not None:
                    if self._automatic_launch:
                        self._hub_session.open_guide_shell()
                    self._activate(config)
                    if self._automatic_launch and self.view != 'Guide':
                        self._hub_session.arm_startup(config)
                    self._request_live(int(time()))
                else:
                    self._suspend_development()
        self.render()
        self._chrome.initialize_focus(308 if first_setup else resume)

    def get_setting(self, key: str) -> str | bool:
        toggles = ('development_metadata_enabled', 'ShowDeveloperTools',
                   'playback_start_windowed', 'live_timeshift', 'live_hls_start_oldest', 'guide_local_library_match',
                   'hub_header_clock', 'hub_header_temperature', 'guide_match_sources', 'show_sync_progress', *WRITE_KEYS)
        if key not in (*toggles, 'server_origin', 'server_expected_version', 'recording_playback_method', 'live_stream_format',
                       'live_hls_player', 'recordings_root', 'dashboard_refresh_minutes', 'guide_refresh_hours', 'guide_cache_days',
                       'guide_response_limit', 'guide_channel_order', 'guide_cache_storage',
                       'hub_startup_view', 'hub_channel_preferences', 'hub_theme', 'hub_guide_source', 'hub_guide_origin_labels'):
            raise ValueError("Unknown owned setting")
        if self._addon is None:
            return key in ('hub_header_clock', 'guide_match_sources', 'show_sync_progress') if key in toggles else ""
        if key in toggles:
            return self._addon.getSettingBool(key)
        return self._addon.getSettingString(key)

    def _inputstream_status(self, addon_id):
        self._dispatcher.assert_owner()
        return live_inputstreams.availability(getattr(xbmc, 'executeJSONRPC', None), addon_id)

    def _kodi_major(self):
        self._dispatcher.assert_owner()
        return live_inputstreams.kodi_major(getattr(xbmc, 'executeJSONRPC', None))

    def _activate_kodi_player_settings(self):
        xbmc.executebuiltin('ActivateWindow(playersettings)', True)

    def _setup_inputstream(self, gui, addon_id):
        self._dispatcher.assert_owner()
        route, layout = self._route, self._chrome.layout
        live_inputstreams.setup(addon_id, dialog_for(self, gui), lambda: self._inputstream_status(addon_id), self.strings,
            current=lambda: self._route is route and self._chrome.layout is layout and self._owns_playback_foreground(),
            execute=lambda builtin: modal_call(self, xbmc.executebuiltin, builtin, True))

    def _refresh_dvr_permissions(self):
        self._dispatcher.assert_owner()
        self._dvr_permissions_tick = monotonic() + 0.5
        if not self._closed and self._dvr_write_policy.refresh(self.get_setting, self._matrix_confirmation):
            self._paint_pending = True

    def dvr_write_allowed(self, key):
        self._refresh_dvr_permissions()  # Recheck on owner, including after every consent dialog.
        return not self._closed and self._dvr_write_policy.allows(key)

    def save_theme(self, value):
        from .hub_theme import THEME_CHOICES
        self._dispatcher.assert_owner()
        return (not self._closed and self._addon is not None and type(value) is str
                and value in THEME_CHOICES and self._addon.setSettingString('hub_theme', value) is True)

    def save_startup_view(self, value):
        self._dispatcher.assert_owner()
        return (not self._closed and self._addon is not None
                and value in ('Dashboard', 'Guide', 'Recordings', 'DVR', 'Last')
                and self._addon.setSettingString('hub_startup_view', value) is True)

    def save_channel_preferences(self, value):
        self._dispatcher.assert_owner()
        return (not self._closed and self._addon is not None
                and self._addon.setSettingString('hub_channel_preferences', value) is True)

    def save_guide_source(self, value):
        self._dispatcher.assert_owner()
        return (not self._closed and self._addon is not None
                and self._addon.setSettingString('hub_guide_source', value) is True)

    def save_guide_origin_labels(self, value):
        self._dispatcher.assert_owner()
        return (not self._closed and self._addon is not None
                and self._addon.setSettingString('hub_guide_origin_labels', value) is True)

    def t(self, key: str, **values: object) -> str:
        return text(self.strings, key, **values)

    @staticmethod
    def utc_now() -> int:
        return int(time())

    def _dashboard_timestamp(self, stamp):
        return self.time_display.stamp(stamp)

    def developer_enabled(self) -> bool:
        try:
            return self.get_setting('ShowDeveloperTools') is True
        except (RuntimeError, AttributeError, TypeError, ValueError):
            return False

    def demo_allowed(self) -> bool:
        return (self.transient_demo_mode is True and self.developer_enabled()
                and not self._closed and self._live_session is None)

    def _open_demo(self, *, navigate=True) -> None:
        self._dispatcher.assert_owner()
        if not self.developer_enabled() or self._closed:
            return
        if self._series_ui is not None:
            self._series_ui.close()  # Revoke before the flag invalidates the live source.
        self.transient_demo_mode = True
        self._development_blocked = None
        cancel_large(self, 'demo opened')
        self._guide_runtime.mode('normal')
        if navigate:
            enter(self, 'Guide')

    def _close_demo(self) -> None:
        self._dispatcher.assert_owner()
        self._hub_session.source_changed()
        self.transient_demo_mode = False
        self._development_blocked = 'metadata disabled'
        cancel_large(self, 'demo closed')
        self._guide_runtime.mode('no_connection')

    def _revoke_demo(self) -> None:
        if self.transient_demo_mode and not self.developer_enabled():
            self._close_demo()

    def _saved_config(self) -> DevelopmentConfig | None:
        try:
            if self._config_save_failed:
                return None
            origin = self.get_setting("server_origin")
            if type(origin) is not str:
                return None
            # Normalize only in memory; ignore legacy build pins.
            return DevelopmentConfig.from_address(origin)
        except (MetadataError, ValueError, RuntimeError, AttributeError, TypeError):
            return None

    @staticmethod
    def _config_host(config: DevelopmentConfig) -> str:
        return connection_host(config.origin)

    def _configure_development(self) -> None:
        config = self._saved_config()
        try:
            host = dialog_for(self, xbmcgui).input(self.t('address_ip'),
                                         defaultt=self._config_host(config) if config else "")
        except (RuntimeError, AttributeError, TypeError, ValueError):
            dialog_for(self, xbmcgui).ok(self.t('connection'), self.t('address_dialog_failed'))
            return
        if not host or self._addon is None:
            return
        try:
            address = DevelopmentConfig.from_address(host)
            config = DevelopmentConfig(address.origin, config.namespace if config else address.namespace,
                                       BASE_MINIMUM_DVR_BUILD)
        except MetadataError:
            dialog_for(self, xbmcgui).ok(self.t('connection'), self.t('address_invalid'))
            return
        if not self._save_development(config=config):
            return
        if (self._live_session is not None and self._development_blocked is None
                and config != self._development_config):
            self._activate(config)

    def _save_development(self, config: DevelopmentConfig | None = None,
                          enabled: bool | None = None) -> bool:
        series = getattr(self, '_series_ui', None)
        if series is not None and (enabled is False or (config is not None and config != self._development_config)):
            series.close()  # Revoke before changing the saved source/opt-in.
        try:
            if self._addon is None:
                raise ValueError
            if config is not None:
                if self._addon.setSettingString("server_origin", config.origin) is not True:
                    raise ValueError
                self._config_save_failed = False
            if enabled is not None:
                if self._addon.setSettingBool("development_metadata_enabled", enabled) is not True:
                    raise ValueError
            return True
        except (RuntimeError, AttributeError, TypeError, ValueError):
            if config is not None:
                self._config_save_failed = True
            if self._live_session is not None:
                self._suspend_development()
            dialog_for(self, xbmcgui).ok(self.t('connection'), self.t('connection_save_failed'))
            return False

    def _activate(self, config: DevelopmentConfig) -> None:
        self._dispatcher.assert_owner()
        self.transient_demo_mode = False
        pending = self._guide_runtime._mode
        if self._development_blocked is None and (pending == ('live', config) or (
                pending is None and self._live_session is not None and config == self._development_config)):
            return
        self._replace_live(config)
        self._development_blocked = None

    def _suspend_development(self, disabled: bool = False) -> None:
        self._replace_live(None)
        self._development_blocked = "metadata disabled" if disabled else "configuration required"

    def _replace_live(self, config: DevelopmentConfig | None) -> None:
        self._dispatcher.assert_owner()
        self._hub_session.source_changed()
        self._playback_ui.cancel()
        cancel_large(self, "mode changed")
        self._guide_runtime.mode("live", config)

    def _reset_search(self) -> None:
        self._search_return = None
        self._dvr_return = None
        if self._search_origin is not None:
            origin = self._search_origin
            self._search_origin = SearchOrigin(origin.view, origin.focus, None)
        self.positions.pop('Search', None)
        self.search_query = ""
        self.search_selection = None
        self._search_ui.reset()
        self._clear_search_cache()

    def _reset_dvr(self) -> None:
        self.positions.pop('DVR', None)
        self._dvr_selected = self._dvr_rows_key = None
        self._dvr_rows = ()
        self._dvr.reset()

    def _clear_search_cache(self) -> None:
        # Refresh preserves the query and Guide bookmark.
        self._search_index = None
        self._search_snapshot = None
        self._search_channels = None
        self._search_ui.invalidate()

    def _request_live(self, anchor: int) -> None:
        self._dispatcher.assert_owner()
        pending_mode = self._guide_runtime._mode
        if pending_mode is not None and pending_mode[0] == 'live' and pending_mode[1] is not None:
            self._guide_runtime.request(anchor)
            return
        if (self._live_session is None or self._development_config is None
                or self._development_blocked is not None):
            dialog_for(self, xbmcgui).ok(self.t('connection'), self.t('configure_first'))
            return
        self._guide_runtime.request(anchor)

    def _refresh_live(self) -> None:
        if self._development_blocked is not None:
            return
        if self._guide_runtime._mode is not None or (
                self._live_session is not None and self._live_session._generation is None):
            self._request_live(self.utc_now())
            return
        anchor = self._intended_anchor if self._intended_anchor is not None else self.guide.selection.anchor
        start = self.repository.horizon[0]
        self._request_live(start)
        self._intended_anchor = anchor

    def _jump_time(self, anchor: int) -> None:
        if self._development_blocked is not None or self._guide_runtime._mode is not None:
            return
        if self._route.parent == 'Search':
            # Drill-in preserves Search and the main Guide bookmark.
            if self._guide_runtime.ready:
                self.guide.jump(anchor)
            return
        start, end = self.repository.horizon
        if self._live_session is not None and (self._live_session.loading or not start <= anchor < end):
            if not self._guide_runtime.reenter(anchor):
                self._request_live(anchor)
        else:
            if self._live_session is not None and not self._guide_runtime.ready:
                # Replace the pending adoption anchor.
                self._intended_anchor = anchor
            self.guide.jump(anchor)

    def _source_label(self, key: ChannelKey) -> str:
        catalog = self.guide.repository.channels if self.view == "Guide" else self.repository.channels
        return self.guide.projection.update(catalog).source_label(key)

    def _label(self, control_id: int, label: str) -> None:
        self._render_memo.label(self, xbmcgui, control_id, label)

    def _texture_file(self, name: str) -> str:
        return os.path.join(self.path, "resources", "skins", "Default", "media", name)

    def _texture(self, name: str) -> str:
        return self._texture_file(self.theme.texture(name))

    def _ensure_guide_ticks(self, count: int):
        if len(self._guide_ticks) < count:
            texture = self._texture_file(self.theme.now_texture)
            added = [xbmcgui.ControlImage(0, 0, 1, 1, texture)
                     for _ in range(count - len(self._guide_ticks))]
            self.addControls(added)
            self._guide_ticks.extend(added)
        return self._guide_ticks

    def _ensure_pool(self, count: int) -> None:
        ensure_pool(self, xbmcgui, count)

    def _draw(self, index: int, x: int, y: int, width: int, height: int,
              text: str, selected: bool, gap: bool = False) -> None:
        draw(self, index, x, y, width, height, text, selected, gap)

    def _rows(self) -> Sequence[Row]:
        if self.view in ('Dashboard', 'Guide'):
            return ()
        if self.view == 'Settings':
            return tuple(Row(code, self.t(label), '') for code, label in settings_grid.entries(self))
        if self.view == 'Search':
            return self._search_ui.rows()
        if self._dvr.passes:
            return self._dvr.rows()
        if self.view in ('Recordings', 'DVR') and self._guide_runtime._mode is not None:
            return ()
        if self._development_blocked is not None or (self._live_session is None and not self.demo_allowed()):
            return ()
        if self.view == 'DVR':
            demo = self.demo_allowed()
            r = self.repository
            session = self._live_session
            child_data = self._search_ui.scheduled_child_data() if self._dvr.child else None
            if child_data is not None and not child_data.can_browse:
                return ()
            jobs = child_data.items if child_data is not None else r.jobs
            key = (id(jobs), id(r.events), id(r.channels), self._guide_runtime.revision,
                   session._catalog_epoch if session is not None else None, demo, id(self.strings))
            if key != self._dvr_rows_key:
                self._dvr_rows = scheduled_rows(r, self.strings, demo=demo, jobs=jobs, stamp=self.time_display.stamp)
                self._dvr_rows_key = key
                if self._dvr_rows:
                    self._select_list(self._dvr_rows, next((i for i, row in enumerate(self._dvr_rows)
                        if row.id == self._dvr_selected), self.positions.get('DVR', 0)))
            return self._dvr_rows
        if self.library.mode == 'Continue':
            data = self._current_data()
            if self._live_session is None or data.loading or data.stale or data.state != DataState.READY:
                return ()
        return self.library.rows()

    def _detail_text(self, text: str) -> str:
        # Compatibility helper: provider text is never rewritten by English markers.
        return text

    def _position_key(self) -> str:
        return self._route.settings_group or self.view

    def _selected_position(self, rows):
        if isinstance(rows, PassRows):
            return self._dvr.position
        return self.library.position if self.view == 'Recordings' else min(
            self.positions.get(self._position_key(), 0), max(0, len(rows) - 1))

    def _select_list(self, rows, index):
        index = max(0, min(index, len(rows) - 1))
        if self.view == 'Recordings':
            self.library.move(index - self.library.position)
        elif isinstance(rows, PassRows):
            self._dvr.select(rows.items, index)
        else:
            self.positions[self._position_key()] = index
            if rows and self.view == 'Search':
                self._search_ui.select(index)
            elif rows and self.view == 'DVR':
                self._dvr_selected = rows[index].id

    def _select_hit(self, target):
        kind, *key = target
        if kind == 'cell':
            channel, event_id, start = key
            return self.view == 'Guide' and self._guide_runtime.ready and self.guide.focus_cell(channel, event_id, start)
        if kind != 'row' or self.view not in ('Recordings', 'DVR', 'Search', 'Settings'):
            return False
        if self.view == 'Search':
            return self._search_ui.select_hit(key[0])
        if self._dvr.passes:
            data = self._dvr.data()
            return data.can_browse and self._dvr.hit(data.items, key[0])
        if self.view != 'Settings' and not self._current_data().can_browse:
            return False
        rows = self._rows()
        matches = [i for i, row in enumerate(rows) if row.id == key[0]]
        if len(matches) != 1:
            return False
        self._select_list(rows, matches[0])
        return True

    def _current_data(self) -> Presentation[Event] | Presentation[Recording] | Presentation[Job] | Presentation[RuleRow]:
        if self.view in ('Dashboard', 'Settings'):
            return Presentation((), DataState.EMPTY, False, False, None, None, '', '', False)
        if self.view == 'DVR' and self._dvr.passes:
            return self._dvr.data()
        if self._dvr.child:
            return self._search_ui.scheduled_child_data()
        if self._development_blocked is not None or (self._live_session is None and not self.demo_allowed()):
            return Presentation((), DataState.OUTAGE, False, False, None, None,
                                self.t('not_connected'), self.t('connection_prompt'),
                                False)
        if self.view in ('Recordings', 'DVR') and self._guide_runtime._mode is not None:
            loading = self.t('live_loading')
            return Presentation((), None, True, False, None, None, loading, loading, False)
        if self._live_session is not None:
            if self.view in ("Guide", "Search"):
                return self._guide_runtime.presentation(self._live_session.guide())
            if self.view == "Recordings":
                return self._live_session.recordings()
            return self._live_session.jobs()
        if self.view in ("Guide", "Search"):
            guide = self.data_session.guide()
            if guide.updated_at is not None:
                self.repository.events = guide.items
            return self._guide_runtime.presentation(guide)
        if self.view == "Recordings":
            recordings = self.data_session.recordings()
            if recordings.can_browse or (recordings.state == DataState.EMPTY and recordings.updated_at is not None):
                self.repository.recordings = recordings.items
                self.library.update(recordings.items)
            return recordings
        jobs = self.data_session.jobs()
        if jobs.can_browse:
            self.repository.jobs = jobs.items
        return jobs

    def render(self) -> None:
        self._dispatcher.assert_owner()
        if self._closed:
            return
        self._revoke_demo()
        started = perf_counter()
        self._guide_input.before_render()
        self._render_memo.begin((self.view, self.guide, self._live_session,
                                 self._development_blocked, self.path))
        try:
            self._hit_plan = []
            retained = self._render()
            if self.view == 'Guide':
                paint_source_notice(self)
            self._chrome.render(xbmcgui, tuple(self._hit_plan))
            self._render_memo.finish(self, xbmcgui)
            if self.view == 'DVR':
                self._dvr.restore_focus()
            self._guide_input.after_render(retained)
            self._paint_pending = False
        finally:
            self._render_memo.labels = None
            self.metrics.rendered((perf_counter() - started) * 1000,
                                  len(self.pool), self._visible_count)

    def _render(self) -> bool | None:
        list_layouts.load(self)
        settings_grid.leave(self)
        if self.view != 'DVR':
            dvr_list_ui.leave(self)
        if self.view != 'Recordings':
            library_list_ui.leave(self)
        if self.view == 'Guide':
            prepare_guide(self)
        else:
            hide_guide(self)
        if self.view == 'Dashboard':
            self._dashboard_ui.render()
            if self._hub_session.startup_failed:
                self._label(112, self.t('refresh_hint'))
            return
        self._label(116, '')
        self._label(117, '')
        view_label = self.t(VIEW_KEYS[self.view])
        if self.demo_allowed():
            view_label = self.t('demo_guide') if self.view == 'Guide' else self.t('demo_view', view=view_label)
        self._label(110, self.t('header', view=view_label))
        self._label(112, "")
        self._label(113, "")
        self._status_tick = monotonic() if self._live_session is not None else None
        if self.view == 'Search':
            self._search_ui.render()
            return
        data = self._current_data()
        if self.view == 'Recordings':
            self._continue_notice = progress_notice(self, data)
            self._label(116, recordings_line(self, data))
        if self.view == 'Guide':
            paint_guide_notice(self, data)
            keys = {'grid': 'guide_grid_keys', 'pane': 'guide_pane_keys', 'tabs': 'guide_tabs_keys'}
            region = self._chrome.guide_region
            self._label(115, self.t(keys[region]))
        else:
            self._label(114, '' if self.view == 'Recordings' else data.banner)
            self._label(115, self.t('demo_footer') if self.demo_allowed() else self.t('listings_footer'))
        if self.view == 'Settings':
            settings_grid.render(self, xbmcgui)
            return
        if self.view == 'DVR':
            self._dvr.render(data, xbmcgui)
            return
        retained = ((self._live_session is not None or self.demo_allowed())
                    and self.view == "Guide" and self.guide.prepared_ready
                    and not self._guide_runtime.ready
                    and (data.updated_at is not None or (self._live_session is not None
                                                         and self._live_session.loading))
                    and not self._development_blocked)
        if not data.can_browse and not (self.view == 'Guide' and station_rows(self, data)) and not retained:
            if self.view == 'Guide':
                paint_empty_guide(self)
                if self._chrome.guide_region == 'grid':
                    self._label(115, self.t('guide_empty_keys'))
            library_list_ui.leave(self)
            self._ensure_pool(0)
            if self._development_blocked is not None or (self._live_session is None and not self.demo_allowed()):
                state = 'not_connected'
            elif data.loading:
                state = 'live_loading'
            elif data.state not in (None, DataState.READY, DataState.EMPTY):
                state = STATUS_KEYS[data.state.value]
            elif data.updated_at is None:
                state = 'no_listings'
            elif data.state == DataState.EMPTY:
                state = 'empty_update'
            elif self.view == 'Guide' and not self._guide_runtime.ready:
                error = self._guide_runtime.error
                state = ('cache_validation_failed' if error == 'cache_validation_failed' else
                         'guide_unavailable' if error else 'preparing_guide')
            else:
                state = 'no_listings'
            accepted_empty = (self.view == 'Recordings' and state == 'empty_update'
                              and self._guide_runtime._mode is None)
            self._label(112, self.library.breadcrumb if accepted_empty else
                        self.t('empty_view', view=view_label, status=self.t(state)))
            notice = self._continue_notice if self.view == 'Recordings' else ''
            self._label(113, notice or (self.t('refresh_hint') if self._live_session is not None else
                        self.t('demo_hint') if self.demo_allowed() else self.t('connection_prompt')))
            return
        if self.view == 'Guide':
            paint_guide(self, retained, data)
            return retained
        library_list_ui.render(self, xbmcgui, self._rows(), data)

    def _render_rows(self, rows):
        selected = self._selected_position(rows)
        first = selected // PAGE_ROWS * PAGE_ROWS
        y, stride, height = (311, 82, 72) if self.view in ('Recordings', 'Search') else (250, 95, 85)
        visible = rows[first:first + PAGE_ROWS]
        self._ensure_pool(len(visible))
        for index, row in enumerate(visible):
            rect = (80, y + index * stride, 1760, height)
            self._draw(index, *rect, row.label, first + index == selected)
            key = self._search_ui.hit_key(first + index) if self.view == 'Search' else row.id
            self._hit_plan.append(Hit(rect, ('row', key)))
        return selected

    def _details(self, allow_search_action: bool = True, *, origin=100) -> None:
        if self.view == 'Guide' and self._guide_runtime.preview_display:
            return  # The pane already shows the preview.
        if self.view == 'Dashboard':
            return
        if self.view == 'Settings':
            rows = self._rows()
            if rows:
                execute_command(self, xbmcgui, rows[self._selected_position(rows)].id, origin=origin)
            return
        if self.view == 'Search':
            self._search_ui.details(xbmcgui, allow_search_action, origin)
            return
        if self._dvr.passes:
            self._dvr.show(dialog_for(self, xbmcgui))
            return
        data = self._current_data()
        if (self.view == 'Guide' and self._live_session is not None and self._development_blocked is None
                and self.guide.group_numbers and self.guide.selected_event() is None
                and self.guide.channel(self.guide.selection.channel) is not None):
            title, detail = slot_scope(self, data) or selected_delivery_gap(self.guide)
            dialog_for(self, xbmcgui).ok(self.t(title), self.t(detail))
            return
        if (self._live_session is not None and self._development_blocked is None
                and self.view == "Guide" and self._guide_runtime.ready
                and self.guide.selected_event() is None and not self.guide.group_numbers):
            channel = self.guide.channel(self.guide.selection.channel)
            if show_station_gap(self, channel, dialog_for(self, xbmcgui)):
                return
        if not data.can_browse:
            message = (self.t('guide_unavailable') if self.view == 'Guide'
                       and self._guide_runtime.guide_size is None else data.message)
            dialog_for(self, xbmcgui).ok(self.t('demo_status') if self.demo_allowed() else self.t('connection'), message)
            return
        if self.view == "Guide":
            event = self.selected_indexed_event()
            if event is None:
                key = self.guide.gap_label(self.guide.selection.channel, self.guide.selection.anchor)
                dialog_for(self, xbmcgui).ok(self.t(key), self.t('temporal_gap'))
                return
            self._show_event_details(event)
        elif self.view == "Recordings":
            row = self.library.selected
            if row is None:
                dialog_for(self, xbmcgui).ok(self.t('recordings'), self.t('recording_select_item'))
                return
            if show_media_details(self, row, gui=xbmcgui) is not True:
                dialog_for(self, xbmcgui).textviewer(row.label, self._detail_text(row.detail))
        else:
            rows = self._rows()
            if not rows:
                return
            index = min(self.positions.get(self._position_key(), 0), len(rows) - 1)
            row = rows[index]
            if not self._artwork_ui.ready() or show_media_details(self, row) is not True:
                dialog_for(self, xbmcgui).textviewer(row.label, row.detail)

    def selected_indexed_event(self, event: Event | None = None) -> Event | None:
        return self._guide_runtime.selected(event)

    def _show_event_details(self, event: Event) -> None:
        show_event_details(self, event, dialog_for(self, xbmcgui), gui=xbmcgui,
                           native=self.view == 'Guide' and self._chrome.guide_region == 'pane')

    def _set_search_query(self, text: str) -> None:
        normalized = normalize_query(text)
        if normalized != normalize_query(self.search_query):
            self.search_selection = None
            self.positions["Search"] = 0
        # Keep original input: Unicode normalization may expand 128 characters.
        self.search_query = text

    def _selected_search_event(self) -> Event | None:
        return self._search_ui.event() if self.view == 'Search' else None

    def _diagnostics(self) -> None:
        if not self.developer_enabled():
            return
        dialog_for(self, xbmcgui).textviewer(self.t('timing'),
            self.t('diagnostic_summary', metrics=self.metrics.compact_report(self.strings),
                   exercise=self.exercise_summary or self.t('exercise_none'), stress=self.stress_fixture))

    def _toggle_stress_fixture(self) -> None:
        if not self.demo_allowed():
            return
        install_fixture(self, "normal" if self.stress_fixture else "stress")

    def _content_edge(self, action_id):
        if self.view == 'Dashboard':
            return True
        if self.view == 'Guide':
            # Down at the last channel reaches the action rail. Page moves a
            # viewport at a time without stealing ordinary Guide directions.
            data = self._current_data()
            return action_id == DOWN and (self.guide.at_edge(1) or
                not (data.can_browse or station_rows(self, data) or can_scroll_retained(self, data)))
        rows = self._rows()
        index = self._selected_position(rows)
        return index == 0 if action_id == UP else index >= len(rows) - 1

    def _navigate(self, action_id: int, *, page=False, defer_guide=False) -> None:
        self._playback_ui.cancel()
        started = perf_counter()
        try:
            if self.view == 'Settings':
                return settings_grid.move(self, action_id, page)
            if self.view == 'Search':
                if action_id in (UP, DOWN):
                    rows = self._rows()
                    self._select_list(rows, self._selected_position(rows) + (PAGE_ROWS if page else 1) * (-1 if action_id == UP else 1))
                self.render()
                return
            data = self._current_data()
            if self._development_blocked is not None:
                self.render()
                return
            live_guide = (self._live_session is not None and self.view == 'Guide'
                          and self._route.parent is None and data.can_browse)
            if not data.can_browse and not (self.view == 'Guide' and (
                    station_rows(self, data) or can_scroll_retained(self, data))):
                self.render()
                return
            if self.view == "Guide":
                if self._guide_input.navigate(action_id, page, defer_guide, live_guide):
                    return
            elif action_id in (UP, DOWN):
                rows = self._rows()
                self._select_list(rows, self._selected_position(rows) + (PAGE_ROWS if page else 1) * (-1 if action_id == UP else 1))
            self.render()
        finally:
            self.metrics.navigated((perf_counter() - started) * 1000)

    def _exercise(self, max_steps: int = 60) -> None:
        # Explicit fixed local synthetic exercise, not an RPC/action executor.
        # Same owner-context navigation/render path as ordinary directions.
        if type(max_steps) is not int or max_steps not in (60, 600):
            raise ValueError("Only fixed 60/600-step synthetic exercises are supported")
        if not self.demo_allowed():
            return
        enter(self, 'Guide')
        started = perf_counter()
        completed = 0
        for step in range(max_steps):
            action_id = (4, 2, 3, 1)[step % 4]
            self._navigate(action_id)
            completed += 1
            if perf_counter() - started >= 2.0:
                break
        elapsed = (perf_counter() - started) * 1000
        self.exercise_summary = self.t('exercise_run', completed=completed, steps=max_steps, milliseconds=f'{elapsed:.3f}')
        self._diagnostics()

    def _handle_action(self, activation):
        action_id = activation if type(activation) is int else activation.action
        if self._guide_input.picker.capture(action_id):
            return
        if action_id in (BACK, NAV_BACK) and self._guide_runtime.cancel_fixture():
            self._dispatcher.fence_input()
        if self._large_exercise is not None:
            cancel_large(self, "input")
            if action_id == CONTEXT:
                self._dispatcher.fence_input()
                return
        if self._chrome.action(activation, xbmcgui):
            return
        if action_id in (LEFT, RIGHT, UP, DOWN):
            self._navigate(action_id)


def open_window(addon_path: str, addon: SettingsProtocol | None = None, *, start_view: str | None = None) -> None:
    try:
        theme = select_theme(addon.getSettingString("hub_theme") if addon is not None else None)
    except (AttributeError, RuntimeError, TypeError, ValueError):
        theme = DEFAULT_THEME
    window = ChannelsWindow(theme.layout, addon_path, "Default", "1080i", start_view=start_view, theme=theme,
                            time_display=TimeDisplay.from_kodi(xbmc, addon))
    window.path = addon_path
    window._addon = addon
    window._weather = xbmc
    if start_view is None:
        window._hub_session.open_guide_shell()
    monitor = xbmc.Monitor()
    try:
        window.show()
        while not window._closed and not monitor.abortRequested():
            window.process_pending()
            if window._closed or monitor.waitForAbort(0.05):
                break
    finally:
        window.shutdown()
        window._cache_maintenance.drain_on_exit()
