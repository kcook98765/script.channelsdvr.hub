"""Owner-only menu orchestration, extracted from the bounded WindowXML adapter."""
from types import MappingProxyType


from .dvr_ui import DVR_LABELS
from .guide_screen import choose_group, choose_source, choose_time
from .guide_episode_link import open_episodes, open_series_info
from .guide_archive_ui import archive_binding, show_saved_guide
from .guide_programme_ui import info_label, open_library, show_other_times
from .cache_maintenance_ui import ACTIONS as CACHE_ACTIONS
from .ui_menu import CONNECTION, DEVELOPER, SETTINGS, SETTINGS_GROUPS, SETTINGS_TOOLS, command, select
from .dvr_write_controls import RECORD_CREATE
from .ui_modal import ModalGui, dialog_for, modal_call, modal_input
from .search import normalize_query
from . import channel_preferences_ui, sources_ui, ui_recordings, ui_search
from .ui_routes import VIEW_KEYS, back, enter, route_fence

DESTINATIONS = MappingProxyType({'view.' + view.lower(): view for view in VIEW_KEYS})
NAV_NAMES = MappingProxyType({'Recordings': 'nav_library'})
LABELS = MappingProxyType({
    **{code: NAV_NAMES.get(view, VIEW_KEYS[view]) for code, view in DESTINATIONS.items()},
    'selection.activate': 'details', 'selection.open': 'details', 'selection.info': 'details',
    'selection.page-up': 'previous_page', 'selection.page-down': 'next_page',
    **ui_search.LABELS,
    **ui_recordings.LABELS, 'guide.collection': 'collection',
    'guide.source': 'guide_source', 'guide.origin_labels': 'guide_origin_labels',
    'guide.info': 'guide_other_info', 'guide.record': 'guide_record',
    'guide.pass_check': 'guide_pass_check',
    'guide.other_times': 'guide_other_times', 'guide.episodes': 'guide_episodes', 'guide.more': 'guide_more_button', 'guide.library': 'guide_library_short',
    'guide.manual_timer': 'manual_timer_draft',
    'guide.top_navigation': 'guide_top_navigation',
    'guide.kodi_player_settings': 'kodi_player_settings',
    'guide.channel_preferences': 'hub_channel_prefs',
    'guide.now': 'now', 'guide.time': 'date_time', 'guide.previous': 'previous_hour', 'guide.next': 'next_hour',
    'playback.resume': 'resume_channels',
    'playback.play': 'play_short', 'recording.schedule': 'schedule', 'recording.status': 'recording_status',
    'programme.tools': 'programme_tools',
    'guide.context': 'guide_programme_actions', 'guide.archive_search': 'guide_archive_search',
    **SETTINGS, **SETTINGS_TOOLS, 'settings.preferences': 'settings_tile_addon',
    'dashboard.refresh': 'dashboard_refresh',
    'window.actions': 'more', 'window.back': 'back', 'window.exit': 'exit',
    **DVR_LABELS, 'dvr.new_pass': 'series_new_short', 'dvr.edit_pass': 'pass_studio_edit',
    'dvr.cancel_recording': 'guide_cancel_rec',
})
CONNECTION_ACTIONS = frozenset(code for code, _ in CONNECTION)
GUIDE_MORE = ('guide.now', 'guide.time', 'guide.source', 'guide.collection',
              'search.programmes', 'guide.archive_search', 'guide.top_navigation', 'guide.kodi_player_settings')
GUIDE_CONTEXT = (*GUIDE_MORE, 'guide.manual_timer', 'programme.tools')
GUIDE_SETTINGS = ('guide.source', 'guide.collection', 'guide.channel_preferences', 'guide.origin_labels')

SELECTION_COMMANDS = frozenset(('selection.activate', 'selection.open', 'selection.info', 'window.actions',
                                'playback.play', 'playback.resume', 'recording.schedule', 'recording.status', 'programme.tools',
                                'search.reveal', 'dvr.manage', 'dvr.advanced', 'dvr.edit_pass', 'dvr.cancel_recording',
                                'guide.info', 'guide.record', 'guide.pass_check', 'guide.other_times', 'guide.episodes',
                                'guide.library', 'guide.more', 'guide.context'))


def more_entries(w, *, context=False):
    codes = {
        'Guide': GUIDE_CONTEXT if context else GUIDE_MORE,
        'Recordings': ('playback.resume',),
        'DVR': ('dvr.cancel_recording', 'dvr.manage', 'dvr.advanced'),
    }.get(w.view, ())
    if w.view == 'Guide' and (w._guide_runtime.cached_display or not w._guide_runtime.ready):
        codes = ('playback.play', *codes)
    for code in codes:
        if (label := command_label(w, code)) is not None:
            yield code, label


def command_label(w, code):
    """One ordered, closed registry for visible and executable command intent."""
    label = LABELS.get(code)
    if label is None or w._closed:
        return None
    view = w.view
    if code == 'guide.archive_search':
        return label if view in ('Guide','Search') and archive_binding(w) is not None else None
    if code == 'settings.preferences' or code in SETTINGS:
        return label if view == 'Settings' and w._route.settings_group is None else None
    if code in SETTINGS_TOOLS:
        if view == 'Settings':
            group = w._route.settings_group
            if group is None or code not in dict(SETTINGS_GROUPS[group][1]):
                return None
            return label if code != 'developer.menu' or w.developer_enabled() else None
        if not (view == 'Guide' and code in ('guide.source', 'guide.collection')
                or view == 'Dashboard' and code in ('connection.configure', 'connection.connect')):
            return None
    if code in ('dvr.scheduled', 'dvr.passes'):
        return label if view == 'DVR' and not w._dvr.child else None
    if code == 'dvr.cancel_recording':
        return label if view == 'DVR' and w._recording_ui.scheduled_cancel_job() is not None else None
    if code == 'dvr.new_pass':
        return label if w._dvr.can_create() else None
    if code in ('dvr.manage', 'dvr.advanced', 'dvr.edit_pass'):
        if view != 'DVR' or not w._dvr.passes or w._dvr.child:
            return None
        if code == 'dvr.edit_pass':
            return label if w._dvr.editable() is not None else None
        manageable = w._dvr.manageable() is not None
        if code == 'dvr.advanced':
            return label if not manageable and w._dvr.selected() is not None else None
        return label if manageable else None
    if code == 'window.actions':
        first = next(more_entries(w), None)
        return (first[1] if view == 'DVR' else label) if first is not None else None
    if code in ('programme.tools', 'guide.manual_timer'):
        if view != 'Guide' or w._recording_ui._current_config() is None:
            return None
    if code == 'guide.context':
        return label if view == 'Guide' else None
    if code in ui_search.LABELS:
        if code == 'search.programmes':
            return label if view == 'Guide' and w._route.parent is None else None
        if code == 'search.context':
            return label if view in ('Recordings', 'DVR') and w._route.parent is None else None
        if view != 'Search':
            return None
        if code == 'search.record_index_refresh':
            return label if w._search_ui.record_index.applies() and normalize_query(w.search_query) else None
        return w._search_ui.reveal_label() if code == 'search.reveal' else label
    if code == 'recording.older':
        return ui_recordings.older_label(w) if view == 'Recordings' else None
    if code in ui_recordings.LABELS:
        return label if ui_recordings.available(w, code) else None
    if code == 'playback.resume':
        if view != 'Recordings':
            return None
        selection = w._playback_ui.selection(rebind=False)
        if selection is None or selection.partial:
            return None
        return 'recordings_resume_short' if w.library.mode == 'Continue' else label
    if code == 'dashboard.refresh':
        return label if view == 'Dashboard' and w._live_session is not None else None
    if code == 'connection.configure' and view == 'Dashboard':
        return 'dashboard_configure' if w._saved_config() is None else None
    if code == 'connection.connect' and view == 'Dashboard':
        return label if w._live_session is None and w._saved_config() is not None else None
    if code in ('guide.top_navigation', 'guide.kodi_player_settings'):
        return label if view == 'Guide' else None
    if code == 'guide.library':
        return label if view == 'Guide' and w._chrome.guide_region == 'pane' and w._guide_input.copy_proof() else None
    if code == 'guide.episodes':
        if view != 'Guide' or w._chrome.guide_region != 'pane':
            return None
        return label if w._guide_input.series_proof() is not None else None
    if code in ('guide.info', 'guide.record', 'guide.pass_check', 'guide.other_times', 'guide.more'):
        if view != 'Guide' or w._chrome.guide_region != 'pane':
            return None
        if code == 'guide.more':
            return label
        if code == 'guide.info' and (w._guide_runtime.cached_display
                                    or getattr(w._guide_runtime, 'preview_display', False)):
            return 'refresh' if w._guide_runtime.ready else None
        if getattr(getattr(w, '_guide_runtime', None), 'preview_display', False):
            return None
        event = w.selected_indexed_event()
        if code in ('guide.record', 'guide.pass_check'):
            from .dvr_write_controls import GUIDE_RECORD_CANCEL, RECORD_CANCEL, PASS_REMOVE
            action = w._recording_ui.pane_action(event)
            if not action.enabled:
                return None
            is_series = event is not None and event.facts.kind == 'series'
            matrix = getattr(w, '_matrix_confirmation', False) is True
            can_cancel = w.dvr_write_allowed(GUIDE_RECORD_CANCEL if matrix and code == 'guide.record' else RECORD_CANCEL)
            scope_unknown = action.reason == 'guide_record_scope_unverified'
            if code == 'guide.pass_check':
                # This deliberately advertises a lookup, not an operation.
                if (is_series and w.dvr_write_allowed(PASS_REMOVE) and
                        (scope_unknown or (action.job_id is not None and not can_cancel))):
                    return label
                return None
            if action.reason:
                return None
            if action.job_id is not None:
                if not can_cancel:
                    return None
                return 'guide_recording_options' if is_series and not matrix else action.label
            return action.label
        if event is not None:
            return info_label(event) if code == 'guide.info' else label
        # Preserve access to the Guide's existing station/gap information.
        return label if code == 'guide.info' and command_label(w, 'selection.open') else None
    if code.startswith('guide.'):
        if view != 'Guide' or w._development_blocked is not None or (w._live_session is None and not w.demo_allowed()):
            return None
        if (getattr(w._guide_runtime, 'preview_display', False)
                and code in ('guide.manual_timer', 'guide.source', 'guide.origin_labels')):
            return None
        if code == 'guide.manual_timer' and (getattr(w._guide_runtime, 'cached_display', False)
                                            or w.guide.timer_channel() is None):
            return None
        if code in ('guide.time', 'guide.collection', 'guide.manual_timer') and not w._guide_runtime.ready:
            return None
        if code in ('guide.source', 'guide.origin_labels') and (w._live_session is None or not w._guide_runtime.ready):
            return None
        if code == 'guide.now' and w._route.parent == 'Search':
            if not w._guide_runtime.ready:
                return None
            start, end = w.guide.repository.horizon
            now = w.utc_now() if w._live_session is not None else w.repository.now
            if not start <= now < end:
                return None
    if code in ('selection.page-up', 'selection.page-down'):
        return label if view != 'Dashboard' else None
    if code == 'selection.activate':
        return command_label(w, 'selection.open')
    if code in ('selection.open', 'selection.info', 'playback.play', 'recording.schedule'):
        if view == 'Dashboard':
            return None
        if view == 'Settings':
            return 'open' if code == 'selection.open' else None
        if view == 'Search' and code != 'playback.play':
            if (code not in ('selection.open', 'selection.info')
                    or not (w._search_ui.actionable() or w._search_ui.index_can_select())):
                return None
            return w._search_ui.open_label() if code == 'selection.open' else label
        if code == 'playback.play':
            if view not in ('Guide', 'Search', 'Recordings'):
                return None
            playback = w._playback_ui.selection(rebind=False)
            if playback is None:
                return None
            if view == 'Guide' and w._chrome.guide_region == 'pane':
                return 'guide_watch'
            if view == 'Recordings' and w.library.mode == 'Continue':
                return 'recordings_start_short'
            return 'watch_short' if playback.kind == 'live' else 'recording_play_compact'
        if code == 'recording.schedule':
            if (view != 'Guide' or w._live_session is None or w.demo_allowed()
                    or not w._dvr_write_policy.allows(RECORD_CREATE)):
                return None
            data, event = w._current_data(), w.selected_indexed_event()
            return 'schedule_short' if (data.can_browse and not (data.loading or data.stale)
                                        and w.guide.event_action_allowed(event)
                                        and event.start > w.utc_now()) else None
        data = w._current_data()
        if view == 'Recordings' and data.can_browse and w.library.selected is not None:
            return 'open' if code == 'selection.open' and w.library.selected.children else label
        if view == 'Guide' and (data.can_browse or w._guide_runtime.ready) and w.guide.channel(w.guide.selection.channel):
            return label
        if (code == 'selection.open' and view == 'Guide' and w.guide.prepared_ready
                and w._playback_ui.selection(rebind=False) is not None):
            return label
        if (view == 'DVR' and data.can_browse and (not w._dvr.child or not (data.stale or data.loading))
                and w._rows()):
            return label
        return None
    return label


def main_menu(w, gui, origin, *, context=False):
    guide = w.view == 'Guide'
    anchor = w._chrome.selection if guide else None
    captured = tuple((code, label, w._chrome.command_activation(code, label))
                     for code, label in more_entries(w, context=context))
    if not captured:
        return
    if w.view == 'DVR' and len(captured) == 1:
        execute_command(w, gui, captured[0][0], origin=origin)
        return
    heading = 'guide_programme_actions' if context else 'more'
    selected = select(dialog_for(w, gui), w.strings, heading, ((code, label) for code, label, _ in captured))
    if selected is not None:
        if guide and (not w._owns_input() or not w._chrome.selection_current(anchor)):
            return
        intent = next(intent for code, _, intent in captured if code == selected)
        if selected in dict(more_entries(w, context=context)) and w._chrome.command_current(intent):
            execute_command(w, gui, selected, origin=origin)


def _open_kodi_player_settings(w, gui):
    if not w._owns_playback_foreground():
        return
    route, focus = w._route, w._chrome.focus()
    try:
        with modal_input(w):
            w._activate_kodi_player_settings()
        # Kodi keeps the Guide in its window history. onInit restores focus
        # on Back if the native settings window took over the foreground.
        if gui.getCurrentWindowId() == 10030:
            w._native_focus_return = (route, focus)
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return


def execute_command(w, gui, selected, *, origin=100, via_button=False):
    """Owner rechecks eligibility even after a matched immutable activation."""
    w._dispatcher.assert_owner()
    if selected == 'view.scheduled':
        selected = 'view.dvr'
    if command_label(w, selected) is None:
        return False
    if selected in DESTINATIONS:
        destination = DESTINATIONS[selected]
        if w.view == destination == 'Guide' and via_button:
            from .ui_chrome import CONTENT
            if w._chrome.guide_region == 'tabs' and w._route.parent is None:
                w._hub_session.enter_guide_now()
            w._chrome.show_guide_region('grid', CONTENT)
            return True
        # The active top tab does not leave a nested view. Re-entering it
        # can discard a contextual Search parent or a result's Back bookmark.
        if w.view != destination or w._route.parent is None:
            enter(w, destination)
        return True
    if selected in SETTINGS:
        enter(w, 'Settings', settings_group=selected)
        return True
    if selected in ('dvr.scheduled', 'dvr.passes'):
        hub = getattr(w, '_hub_session', None)
        if hub is not None:
            hub.keep_tab('DVR')
        w._dvr.switch(selected, origin)
        return True
    if selected == 'window.back':
        if w.view == 'Guide' and w._chrome.guide_back():
            return True
        back(w)
        return True
    if selected == 'window.exit':
        w.close()
        return True
    if selected in ui_recordings.LABELS:
        hub = getattr(w, '_hub_session', None)
        if hub is not None and selected in ui_recordings.TAB_MODES:
            hub.keep_tab('Recordings')
        ui_recordings.execute(w, gui, selected, origin)
        return True
    if selected in ui_search.LABELS:
        w._search_ui.execute(gui, selected, origin)
        return True
    if (w.view == 'Recordings' and selected in ('selection.open', 'selection.activate')
            and ui_recordings.open_folder(w)):
        return True
    settings_tile = w.view == 'Settings' and selected in ('selection.activate', 'selection.open', 'selection.info')
    if not settings_tile and selected not in CACHE_ACTIONS:
        w._playback_ui.cancel()
    if selected in ('window.actions', 'guide.more', 'guide.context'):
        main_menu(w, gui, origin, context=selected == 'guide.context')
        return True
    if selected == 'guide.top_navigation':
        w._chrome.show_guide_region('tabs', 201)
        return True
    if selected == 'guide.kodi_player_settings':
        _open_kodi_player_settings(w, gui)
        return True
    if selected in ('selection.page-up', 'selection.page-down'):
        w._navigate(3 if selected == 'selection.page-up' else 4, page=True)
        return True
    layout = w._chrome.layout
    route = w._route
    first_setup = (selected == 'connection.configure' and w.view == 'Dashboard'
                   and origin == 308 and w._saved_config() is None)
    preferred = origin
    if selected == 'dashboard.refresh':
        w._dashboard_ui.refresh()
    else:
        preferred = _execute_workflow(w, gui, selected, origin) or origin
    if not w._closed and layout is w._chrome.layout:
        w.render()
        # Address entry alone never opts into the live connection. Put focus
        # on the next explicit step only after the first valid address saved.
        next_step = 309 if first_setup and w._saved_config() is not None else preferred
        w._chrome.restore(next_step)
    elif not w._closed and route is w._route:
        # Child paths and collection changes can invalidate without painting.
        w.render()
        w._chrome.initialize_focus(origin if selected == 'guide.source' or w.view == 'Settings' else None)
    return True


def _execute_workflow(w, gui, selected, origin):
    if (w.view == 'Settings' and selected in GUIDE_SETTINGS
            and (not w._guide_runtime.ready or (selected != 'guide.collection'
                 and w._recording_ui._current_config() is None))):
        dialog_for(w, gui).ok(w.t('settings_group_sources'), w.t('guide_unavailable'))
        return
    if selected == 'guide.info' and w._guide_input.series_proof() is not None:
        if not open_series_info(w, gui) and w._owns_input():
            w._details(allow_search_action=True, origin=origin)
    elif selected in ('selection.activate', 'selection.open', 'selection.info', 'guide.info'):
        if w.view == 'Guide' and (getattr(w._guide_runtime, 'cached_display', False)
                or selected == 'guide.info' and getattr(w._guide_runtime, 'preview_display', False)):
            w._guide_runtime.refresh_cached_selection()
            return
        w._details(allow_search_action=selected != 'selection.info', origin=origin)
    elif selected == 'guide.record':
        w._recording_ui.request_pane()
    elif selected == 'guide.pass_check':
        w._recording_ui.request_pass_check()
    elif selected == 'guide.archive_search':
        show_saved_guide(w,gui)
    elif selected == 'guide.other_times':
        show_other_times(w, gui)
    elif selected == 'guide.episodes':
        open_episodes(w, gui)
    elif selected == 'guide.library':
        open_library(w, gui)
    elif selected == 'kodi.favourites':
        dialog = dialog_for(w, gui)
        entries = (('Guide', 'guide'), ('Recordings', 'recordings'))
        view = select(dialog, w.strings, 'favourite_menu', entries)
        if view is not None:
            title = w.t('header', view=w.t(VIEW_KEYS[view]))
            result = w.add_kodi_favourite(view, title)
            dialog.ok(w.t('favourite_menu'), w.t(result))
    elif selected == 'guide.channel_preferences':
        channel_preferences_ui.show(w, gui)
    elif selected == 'sources.inspect':
        sources_ui.show(w, gui)
    elif selected == 'guide.manual_timer':
        from .manual_timer_ui import show
        show(w, gui)
    elif selected == 'pass.draft':
        from .pass_studio_ui import open_trial
        open_trial(w, gui)
    elif selected == 'connection.health':
        from .dvr_health import show
        show(w, gui)
    elif selected == 'connection.diagnostics':
        from .build_status_ui import read_details, status_text
        from .guide_response_ui import diagnostic
        body = '\n\n'.join(filter(None, (status_text(w), diagnostic(w), read_details(w), w._artwork_ui.diagnostic_text(),
                                         w._playback_ui.diagnostic_text())))
        dialog_for(w, gui).textviewer(w.t('connection_diagnostics'), body)
    elif selected in CACHE_ACTIONS:
        w._cache_maintenance.confirm(selected)
    elif selected == 'settings.preferences':
        settings(w)
    elif selected in ('playback.timeshift_setup', 'playback.adaptive_setup'):
        from .live_inputstreams import ADAPTIVE_ID, FFMPEGDIRECT_ID
        w._setup_inputstream(gui, ADAPTIVE_ID if selected == 'playback.adaptive_setup' else FFMPEGDIRECT_ID)
    elif selected in CONNECTION_ACTIONS:
        execute_connection(w, gui, selected)
    elif selected in ('appearance.library', 'appearance.scheduled', 'appearance.passes'):
        from .list_layouts import show
        show(w, gui, origin, selected.partition('.')[2])
    elif selected == 'appearance.theme':
        from .theme_picker import show_picker
        show_picker(w, gui)
    elif selected == 'appearance.startup':
        choose_startup(w, gui)
    elif selected == 'developer.menu':
        developer_menu(w, gui)
    elif selected == 'dvr.new_pass':
        if command_label(w, selected) is not None:
            w._dvr.request(w._series_manager(gui), create=True, origin=origin)
    elif selected == 'dvr.advanced':
        w._dvr.show(dialog_for(w, gui), advanced=True)
    elif selected == 'dvr.cancel_recording':
        w._recording_ui.request_scheduled_cancel()
    elif selected in ('dvr.manage', 'dvr.edit_pass', 'dvr.status'):
        if selected == 'dvr.status' and w._recording_ui._current_config() is None:
            dialog_for(w, gui).ok(w.t('dvr_series_status'), w.t('connect_first'))
        else:
            edit = selected == 'dvr.edit_pass'
            w._dvr.request(w._series_manager(gui), status=selected == 'dvr.status', edit=edit,
                           origin=origin if edit else None)
    elif selected == 'playback.resume':
        w._playback_ui.request(ModalGui(w, gui), resume=True)
    elif selected == 'playback.play':
        w._playback_ui.request(ModalGui(w, gui))
    elif selected in ('recording.status', 'programme.tools'):
        if (w._live_session is None or w.demo_allowed() or w._development_blocked is not None
                or w._saved_config() != w._development_config
                or w.get_setting('development_metadata_enabled') is not True):
            dialog_for(w, gui).ok(w.t('connection'), w.t('connect_first'))
        elif selected == 'programme.tools':
            w._recording_ui.preview.request()
        else:
            w._recording_ui.request(schedule=False)
    elif w._development_blocked is not None or (w._live_session is None and not w.demo_allowed()):
        dialog_for(w, gui).ok(w.t('connection'), w.t('connect_first'))
    elif selected == 'guide.collection':
        choose_group(w, gui)
    elif selected == 'guide.source':
        choose_source(w, gui)
    elif selected == 'guide.origin_labels':
        from .guide_origin_labels import manage
        manage(w, gui)
    elif selected == 'guide.now':
        w._jump_time(w.utc_now() if w._live_session is not None else w.repository.now)
    elif selected == 'guide.time':
        choose_time(w, gui)
    elif selected in ('guide.previous', 'guide.next'):
        anchor = w._intended_anchor if w._intended_anchor is not None else w.guide.selection.anchor
        w._jump_time(anchor + (-3600 if selected == 'guide.previous' else 3600))
    elif selected == 'recording.schedule':
        w._recording_ui.request(schedule=True)


def choose_startup(w, gui):
    addon, route, layout = w._addon, w._route, w._chrome.layout
    if addon is None or not w._owns_input():
        return
    key = 'hub_startup_view'
    entries = (('Dashboard', 'dashboard'), ('Guide', 'guide'), ('Recordings', 'nav_library'),
               ('DVR', 'dvr_view'), ('Last', 'startup_last'))
    dialog = dialog_for(w, gui)
    try:
        saved = addon.getSettingString(key)
        answer = dialog.select(w.t('startup_view'), [w.t(label) for _, label in entries],
                               preselect=next((i for i, (value, _) in enumerate(entries) if value == saved), 0))
        chosen = command(entries, answer)
        if (chosen is None or chosen == saved or w._route is not route or w._chrome.layout is not layout
                or w._addon is not addon or not w._owns_input() or addon.getSettingString(key) != saved):
            return
        if w.save_startup_view(chosen):
            return
    except (AttributeError, RuntimeError, TypeError, ValueError):
        pass
    if w._route is route and w._owns_input():
        dialog.ok(w.t('startup_view'), w.t('settings_save_failed'))


def settings(w):
    if w._addon is None:
        return
    from .guide_response_ui import current_preset
    preset = current_preset(w)
    active_config = getattr(w, '_development_config', None)
    hub = getattr(w, '_hub_session', None)
    if hub is not None:
        hub.cancel_startup()
    series = getattr(w, '_series_ui', None)
    if series is not None:
        series.close()  # Native Settings can revoke the source before it returns.
    w._guide_runtime.latest_status = None
    modal_call(w, w._addon.openSettings)
    w.guide.set_channel_order(w.get_setting('guide_channel_order'))
    w._revoke_demo()
    if w._live_session is not None:
        config = w._saved_config()
        if w.get_setting('development_metadata_enabled') is not True:
            w._suspend_development(disabled=True)
        elif config is None:
            w._suspend_development()
        elif w._development_blocked is None:
            w._activate(config)
            if config == active_config and current_preset(w) != preset:
                w._refresh_live()


def execute_connection(w, gui, selected):
    from .build_status_ui import read_details, status_text
    from .guide_response_ui import diagnostic
    if selected == 'connection.configure':
        w._configure_development()
    elif selected == 'connection.connect':
        config = w._saved_config()
        if config is None or w._addon is None:
            dialog_for(w, gui).ok(w.t('connection'), w.t('configure_first'))
            return
        if w._save_development(enabled=True):
            w.transient_demo_mode = False
            w._activate(config)
            w._request_live(w.utc_now())
    elif selected == 'connection.refresh':
        config = w._saved_config()
        if (w._live_session is None or config is None or w._development_config is None
                or w._development_blocked is not None):
            dialog_for(w, gui).ok(w.t('connection'), w.t('connect_first'))
            return
        same_scope = config == w._development_config
        w._activate(config)
        w._dvr.request_refresh()
        if same_scope:
            w._refresh_live()
        else:
            w._request_live(w.utc_now())
    elif selected == 'connection.status':
        session = w._live_session
        body = w.t('not_connected')
        if session is not None:
            body = session.guide().banner if w.view in ('Settings', 'Dashboard') else w._current_data().banner
            if session.guide().updated_at is not None:
                body += '\n' + w.t('connection_counts', channels=len(w.repository.channels) if w.repository.channels else w.t('unknown'),
                    events=len(w.repository.events),
                    recordings=len(w.repository.recordings) if session.recordings().updated_at is not None else w.t('unknown'),
                    jobs=len(w.repository.jobs) if session.jobs().updated_at is not None else w.t('unknown'))
            warnings = session.warning_details()
            if warnings:
                body += '\n\n' + warnings
        elif w.demo_allowed():
            body = w.t('demo_footer')
        artwork = getattr(w, '_artwork_ui', None)
        if artwork is not None:
            body += '\n\n' + artwork.diagnostic_text()
        body += '\n\n' + w._playback_ui.diagnostic_text()
        from .pass_ui import _programme_scope
        history = getattr(getattr(w, '_metadata_loader', None), 'guide_sync', None)
        report = history.text() if history is not None else ''
        body = '\n\n'.join(filter(None, (body, diagnostic(w), read_details(w), report,
                                           status_text(w), w.t('disconnect_help'))))
        _programme_scope(w.path, w.t('connection_status'),
                          body, w.strings, modal_owner=w)
    elif selected == 'connection.export_guide_sync':
        title = w.t('guide_sync_export')
        try:
            path = w._metadata_loader.guide_sync.export(w._recording_ui._programme_profile())
        except (AttributeError, OSError, RuntimeError, ValueError):
            dialog_for(w, gui).ok(title, w.t('guide_sync_export_failed'))
        else:
            dialog_for(w, gui).ok(title, w.t('guide_sync_exported', file=path.name))
    elif selected == 'connection.disconnect':
        # Explicit connection action only. Demo never alters this saved preference.
        if w._addon is not None and not w._save_development(enabled=False):
            return
        w._close_demo()
    elif selected == 'connection.storage':
        w._storage_ui.request()  # No settings/configuration lookup or DVR connection required.


def developer_menu(w, gui):
    if not w.developer_enabled():
        return
    entries = tuple((code, 'settings_enable_demo' if code == 'demo.open' else label) for code, label in DEVELOPER)
    selected = select(dialog_for(w, gui), w.strings, 'developer', entries)
    # Recheck after modal: a hidden tool is not an admission boundary.
    if not w.developer_enabled():
        w._revoke_demo()
        return
    if selected == 'demo.open':
        w._open_demo(navigate=False)
    elif selected == 'demo.close':
        w._close_demo()
    elif selected == 'diagnostic.index':
        dialog_for(w, gui).textviewer(w.t('index_status'), w._guide_runtime.diagnostic())
    elif selected == 'diagnostic.timing':
        w._diagnostics()
    elif selected == 'diagnostic.connection':
        session = w._live_session
        detail = (f'blocked={w._development_blocked}; loading={session.loading}; '
                  f'error={session.last_error}; reads={session.last_request_count}; '
                  f'warnings={session.snapshot_warning_codes}' if session is not None else 'No live session')
        dialog_for(w, gui).textviewer(w.t('connection_diagnostics'), detail)
    elif selected is not None:
        if not w.demo_allowed():
            dialog_for(w, gui).ok(w.t('developer'), w.t('demo_first'))
            return
        if selected == 'demo.stress':
            w._toggle_stress_fixture()
        elif selected == 'demo.status':
            scenarios = w.data_session.scenario_entries()
            index = dialog_for(w, gui).select(w.t('demo_status'), [label for _, label in scenarios])
            scenario = command(scenarios, index)
            if scenario is not None and w.demo_allowed():
                w.data_session.choose(scenario)
        elif selected == 'demo.exercise':
            from .guide_fixture_data import FixtureMode
            from .guide_fixtures import large_menu, traverse_large
            entries = (('steps60', 'steps_60'), ('steps600', 'steps_600'), ('large', 'demo_500'),
                       ('traverse', 'demo_traverse'), ('dense', 'demo_dense'))
            action = select(dialog_for(w, gui), w.strings, 'demo_exercise', entries)
            if not w.demo_allowed():
                return
            if action in ('steps60', 'steps600'):
                w._exercise(60 if action == 'steps60' else 600)
            elif action == 'large':
                large_menu(w)
            elif action == 'traverse':
                traverse_large(w)
            elif action == 'dense':
                w._guide_runtime.fixture(FixtureMode.DENSE500_48H)
