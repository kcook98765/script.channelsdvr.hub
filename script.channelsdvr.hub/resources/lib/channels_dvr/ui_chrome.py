"""Native navigation regions and immutable input publication for one owner."""
from collections.abc import Mapping
from types import MappingProxyType

from . import guide_watch

from .dvr_ui import TABS as DVR_TABS
from .library_list_ui import poster_layout
from .settings_grid import COLUMNS as SETTINGS_COLUMNS
from .guide_render import (GUIDE_ACTION_HEIGHT, GUIDE_ACTION_LEFT, GUIDE_ACTION_RIGHT, GUIDE_ACTION_TOP,
                           GUIDE_NAV_LEFT, GUIDE_NAV_STEP, GUIDE_NAV_TOP, GUIDE_NAV_WIDTH, RenderMemo)
from .hub_theme import DEFAULT as DEFAULT_THEME
from .ui_activation import ButtonActivation, ShortcutActivation
from .ui_hits import ContentHits
from .ui_navigation import DESTINATIONS, LABELS, SELECTION_COMMANDS, command_label, execute_command
from .ui_recordings import ACTION_SLOTS as RECORDINGS_ACTIONS, SOURCE, TABS as RECORDINGS_TABS, TOOLS
from .ui_recordings import active_tab as recordings_active_tab
from .ui_search import TABS as SEARCH_TABS

DVR_ACTIONS = (300, 308, 303, 304, 306)
CONTENT = 100
DETAILS = 300
GUIDE_WATCH, GUIDE_RECORD, GUIDE_OTHER_TIMES, GUIDE_MORE = 301, 302, 311, 304
GUIDE_EPISODES, GUIDE_LIBRARY = 312, 313
GUIDE_ACTIONS = (GUIDE_WATCH, GUIDE_RECORD, GUIDE_OTHER_TIMES, DETAILS, GUIDE_EPISODES, GUIDE_LIBRARY, GUIDE_MORE)
NAV = dict(zip(range(200, 206), DESTINATIONS))
TABS = {**RECORDINGS_TABS, **{ident: code for ident, (code, _) in DVR_TABS.items()}}
ACTIONS = {
    DETAILS: ('selection.open',), 301: ('playback.play',),
    302: ('search.reveal',), 303: (),
    304: ('window.actions',), 305: ('window.back',),
    306: ('search.query',), 307: ('search.clear',),
    308: ('connection.configure',), 309: ('connection.connect',), 310: ('dashboard.refresh',),
    GUIDE_OTHER_TIMES: ('guide.other_times',), GUIDE_EPISODES: ('guide.episodes',), GUIDE_LIBRARY: ('guide.library',),
    **TOOLS,
}
VIEW_ACTIONS = {
    ('Guide', GUIDE_WATCH): ('playback.play',), ('Guide', GUIDE_RECORD): ('guide.record', 'guide.pass_check'),
    ('Guide', DETAILS): ('guide.info',), ('Guide', GUIDE_MORE): ('guide.more',),
    ('Recordings', SOURCE): ('recording.source', 'playback.resume'),
    ('Recordings', 303): ('search.context',), ('Recordings', 304): ('recording.older',), ('DVR', 306): ('search.context',),
    ('DVR', 303): ('dvr.edit_pass',), ('DVR', 308): ('dvr.new_pass',), ('Search', 304): ('search.coverage',), ('Search', 308): ('search.record_index_refresh', 'guide.archive_search'),
}
# Kodi Omega ActionIDs; Select is delivered by native onClick (including mouse).
LEFT, RIGHT, UP, DOWN, PAGE_UP, PAGE_DOWN = 1, 2, 3, 4, 5, 6
BACK, INFO, NAV_BACK, CONTEXT = 10, 11, 92, 117
WHEEL_UP, WHEEL_DOWN = 104, 105
SHORTCUTS = {INFO: 'selection.info', CONTEXT: 'window.actions',
             PAGE_UP: 'selection.page-up', PAGE_DOWN: 'selection.page-down'}


class WindowChrome:
    def __init__(self, window, *, theme=DEFAULT_THEME):
        self.w = window
        self.theme = theme
        self.memo = RenderMemo()
        self.presented: Mapping[int, ButtonActivation] = MappingProxyType({})
        self.layout = object()
        self.hits = ContentHits(window)
        self.selection: ButtonActivation | None = None
        self.playback_return: ButtonActivation | None = None
        self.dashboard_rail_origin = None
        self.reset_guide()

    def reset(self, *, resume=False):
        playback, self.playback_return = self.playback_return, None
        focus = None
        if resume:
            saved = getattr(self.w, '_native_focus_return', None)
            self.w._native_focus_return = None
            if saved is not None and saved[0] is self.w._route:
                focus = saved[1]
                self.w._guide_runtime.note_input()
            elif playback is not None and playback.matches(
                    self._activation(playback.control_id, playback.command, playback.label_key)):
                focus = playback.control_id
                self.w._guide_runtime.note_input()
        self.memo.reset()
        self.presented = MappingProxyType({})
        self.selection = None
        self.layout = object()
        self.hits.clear()
        self.dashboard_rail_origin = None
        self.reset_guide(focus)
        return focus

    def reset_guide(self, preferred=None):
        self.guide_region = 'pane' if preferred in GUIDE_ACTIONS else 'grid'
        self._guide_frame = object()

    def show_guide_region(self, region, focus):
        w = self.w
        w._dispatcher.fence_input()
        w._playback_ui.cancel()
        self.guide_region = region
        self._guide_frame = object()
        w.render()
        self._travel_focus(self.entry_target(focus))

    def guide_back(self):
        if self.guide_region == 'pane':
            self.show_guide_region('grid', CONTENT)
        elif self.guide_region == 'grid':
            self.show_guide_region('tabs', 201)
        else:
            return False
        return True

    def capture(self, ident):
        # Callbacks read already-published immutable values, never model/SDK state.
        return self.presented.get(ident)

    def capture_action(self, action):
        return ShortcutActivation(action, self.selection) if action in (INFO, CONTEXT) else action

    def capture_grid_focus(self, ident):
        activation = self.capture(ident)
        return ident == CONTENT or (activation is not None and activation.command == 'selection.hit')

    def _withdraw(self, ident):
        if ident in self.presented:
            current = dict(self.presented)
            current.pop(ident)
            self.presented = MappingProxyType(current)

    def control(self, ident):
        try:
            control = self.memo.controls.get(ident)
            if control is None:
                control = self.w.getControl(ident)
                if control is not None:
                    self.memo.controls[ident] = control
            return control
        except Exception:
            return None

    def _scope(self):
        w = self.w
        session = w._live_session
        scope: tuple = (self.layout, w._route, w._development_config,
                session.incarnation if session is not None else w._guide_runtime.incarnation,
                w._development_blocked, w._guide_runtime._mode)
        if w.view == 'Guide':
            scope += (self._guide_frame,)
        elif w.view == 'Recordings':
            scope += (w.library.navigation_scope,)
        elif w.view == 'Search':
            scope += (w._search_ui.category, w.search_query, w._guide_runtime.revision,
                      getattr(session, '_generation', None), getattr(w.data_session, '_revision', None))
        return scope

    def _activation(self, ident, code, label, target=None):
        w = self.w
        scope = self._hit_scope() if target is not None else self._scope()
        session = w._live_session
        if w.view in ('Dashboard', 'Settings') or (code not in SELECTION_COMMANDS and target is None
                                                   and code != 'selection.anchor'):
            if w.view == 'Settings' and (code in SELECTION_COMMANDS or code == 'selection.anchor'):
                scope += (w.positions.get(w._position_key(), 0),)
            return ButtonActivation(ident, code, label, scope, target=target)
        if code == 'playback.play' and w.view in ('Guide', 'Search'):
            selection = w._playback_ui.selection(rebind=False)
            if selection is not None and selection.kind == 'live':
                scope += (selection.live_format, selection.live_timeshift, selection.live_hls_player,
                          selection.live_hls_start_oldest, w.developer_enabled())
                if selection.expected_live_number is not None:
                    scope += (guide_watch.offer(w),)
        if w.view == 'Search':
            w._search_ui.page()
            if target is None:
                scope += (w.search_selection,)
            return ButtonActivation(ident, code, label, scope, (w._search_ui.publication,), target=target)
        data = w._current_data()
        if w.view == 'DVR' and w._dvr.passes:
            if target is None:
                scope += w._dvr.selection_identity(data)
            return ButtonActivation(ident, code, label, scope, w._dvr.snapshot(data), target=target)
        if target is None:
            if w.view == 'Recordings':
                row = w.library.selected
                scope += (row.id if row else None,)
            elif w.view == 'Guide':
                scope += (w.guide.selection, w.guide.group)
                if code == 'guide.record':
                    scope += (w._recording_ui.pane_action(),)
            else:
                scope += (w._dvr_selected,)
        product = getattr(w.guide, 'current_product', None) if w.view == 'Guide' else None
        snapshot = (id(data.items), data.updated_at, data.can_browse, data.loading, w._guide_runtime.revision,
                    product.source.ticket if product is not None else None,
                    session._generation if session is not None else None,
                    session._catalog_epoch if session is not None else w._guide_runtime.synthetic_owner)
        return ButtonActivation(ident, code, label, scope, snapshot, id(w.repository.channels), target)

    def _hit_scope(self):
        w = self.w
        scope = self._scope()
        if w.view == 'Guide':
            scope += (w.guide.group, w.guide.top, w.guide.viewport)
        return scope

    def command_activation(self, code, label):
        return self._activation(0, code, label)

    def command_current(self, activation):
        label = command_label(self.w, activation.command)
        return label is not None and activation.matches(self.command_activation(activation.command, label))

    def selection_current(self, anchor):
        return anchor is not None and anchor.matches(self._activation(0, 'selection.anchor', ''))

    def guide_airing_visible(self, event):
        """Require the exact hit published for the current viewport and snapshot."""
        target = ('cell', event.channel, event.id, event.start)
        return any(a.command == 'selection.hit' and a.target == target
                   and a.matches(self._activation(a.control_id, a.command, '', target))
                   for a in self.presented.values())

    def focus(self):
        self.w._dispatcher.assert_owner()
        try:
            ident = self.w.getFocusId()
        except Exception:
            return None
        if type(ident) is not int:
            return None
        return ident if ident in (CONTENT, *NAV, *TABS, *ACTIONS) else CONTENT if ident in self.presented else None

    def _set_focus(self, target):
        self.w._dispatcher.assert_owner()
        if self.w._closed or (target != CONTENT and target not in self.presented):
            return False
        try:
            current = self.w.getFocusId()
        except Exception:
            current = None
        try:
            if current != target:
                self.w.setFocusId(target)
        except Exception:
            return False  # Unknown native/child focus is not permission for retries.
        if current == target:
            return False
        guide_input = getattr(self.w, '_guide_input', None)
        if self.w.view == 'Guide' and guide_input is not None:
            guide_input.publish_grid()
        return True

    def _travel_focus(self, target):
        if target is not None and self._set_focus(target):
            hub = getattr(self.w, '_hub_session', None)
            if hub is not None:
                hub.cancel_startup()

    def entry_target(self, preferred=None):
        if preferred in self.presented:
            return preferred
        if self.w.view == 'Guide':
            if self.guide_region == 'grid':
                return CONTENT
            if self.guide_region == 'pane':
                return next((i for i in (GUIDE_WATCH, DETAILS, GUIDE_MORE) if i in self.presented), None)
        if CONTENT in self.presented:
            return CONTENT
        if self.w.view == 'DVR' and (tab := self._active_tab()) in self.presented:
            return tab
        active = next((i for i in NAV if i in self.presented and DESTINATIONS[NAV[i]] == self.w.view), None)
        return active if active is not None else next(iter(self.presented), None)

    def _active_tab(self):
        if self.w.view == 'DVR':
            return next((ident for ident, (code, _) in DVR_TABS.items() if code == self.w._dvr.tab), None)
        if self.w.view == 'Recordings':
            return recordings_active_tab(self.w)
        if self.w.view == 'Search':
            return self.w._search_ui.active_tab()
        return None

    def initialize_focus(self, preferred=None):
        target = self.entry_target(preferred)
        if target is not None:
            self._set_focus(target)

    def restore(self, origin):
        if not self.w._closed and self.focus() is not None:
            self.initialize_focus(origin)

    def available(self):
        w = self.w
        visible = {ident: (code, label) for ident, code in NAV.items()
                   if (w.view != 'Guide' or self.guide_region == 'tabs')
                   and (label := command_label(w, code)) is not None}
        tabs = SEARCH_TABS if w.view == 'Search' else TABS
        visible.update({ident: (code, label) for ident, code in tabs.items()
                        if (label := command_label(w, code)) is not None})
        slots = {
            'Dashboard': (308, 309, 310, 305),
            'Guide': GUIDE_ACTIONS if self.guide_region == 'pane' else (),
            'Recordings': RECORDINGS_ACTIONS,
            'DVR': DVR_ACTIONS,
            'Search': (306, 308, 307, 300, 302, 301, 304, 305),
            'Settings': (305,),
        }[w.view]
        for ident in slots:
            for code in VIEW_ACTIONS.get((w.view, ident), ACTIONS[ident]):
                label = command_label(w, code)
                if label is not None:
                    visible[ident] = code, label
                    break
        return visible

    def guide_record_changed(self):
        if self.guide_region != 'pane' or not self.w._owns_input():
            return False
        current = self.presented.get(GUIDE_RECORD)
        code = next((code for code in VIEW_ACTIONS['Guide', GUIDE_RECORD] if command_label(self.w, code)), None)
        label = command_label(self.w, code)
        if current is None or label is None:
            return current is not None or label is not None
        return not current.matches(self._activation(GUIDE_RECORD, code, label))

    def guide_watch_changed(self):
        if self.guide_region != 'pane' or not self.w._owns_input():
            return False
        current = self.presented.get(GUIDE_WATCH)
        label = command_label(self.w, 'playback.play')
        if current is None or label is None:
            return current is not None or label is not None
        return not current.matches(self._activation(GUIDE_WATCH, 'playback.play', label))

    def render(self, gui=None, plan=()):
        w = self.w
        library = w.view == 'Recordings'
        guide = w.view == 'Guide'
        pane = guide and self.guide_region == 'pane'
        dvr = w.view == 'DVR'
        previous_focus = self.focus() if pane or dvr else None
        available = self.available()
        rail = RECORDINGS_ACTIONS if w.view == 'Recordings' else tuple(ident for ident in available if ident in ACTIONS)
        spacing, width = (290, 280) if len(rail) <= 6 else (252, 242)
        if pane:
            rail = tuple(i for i in GUIDE_ACTIONS if i in available)
            more_width = 84
            spacing = (GUIDE_ACTION_RIGHT - GUIDE_ACTION_LEFT - more_width) // max(1, len(rail) - 1)
            width = spacing - 8
        active_tab = self._active_tab()
        for ident in (*NAV, *dict.fromkeys((*TABS, *SEARCH_TABS)), *ACTIONS):
            control = self.control(ident)
            if control is None:
                self._withdraw(ident)
                available.pop(ident, None)
                continue
            shown = ident in available
            required: list[tuple[str, tuple]] = [('setVisible', (shown,)), ('setEnabled', (ident in available,))]
            if shown:
                if ident in ACTIONS:
                    left, top, height = ((GUIDE_ACTION_LEFT, GUIDE_ACTION_TOP, GUIDE_ACTION_HEIGHT)
                                         if guide else (80, 1000, 50))
                    if library:
                        left, top, height, spacing, width = 1060, 242, 56, 156, 152
                    elif dvr:
                        left, top, height, spacing, width = 688, 242, 56, 228, 220
                        if len(rail) > 5:
                            spacing, width = 192, 184
                    x = GUIDE_ACTION_RIGHT - more_width if pane and ident == GUIDE_MORE else left + rail.index(ident)*spacing
                    required.extend((('setPosition', (x, top)),
                                     ('setWidth', (more_width if pane and ident == GUIDE_MORE else width,)),
                                     ('setHeight', (height,))))
                if ident in SEARCH_TABS:
                    # Search shares these IDs; restore its original full-width tabs.
                    tab_spacing, tab_width = (196, 188) if library else (356, 336)
                    required.extend((('setPosition', (80 + (ident - 220) * tab_spacing, 242)),
                                     ('setWidth', (tab_width,))))
                if dvr and ident in DVR_TABS:
                    required.append(('setPosition', (80 + (ident - 230) * 296, 242)))
                if ident in NAV:
                    left, top, step, nav_width = ((GUIDE_NAV_LEFT, GUIDE_NAV_TOP, GUIDE_NAV_STEP, GUIDE_NAV_WIDTH)
                                                   if guide else (80, 110, 296, 280))
                    required.extend((('setPosition', (left + (ident - 200)*step, top)), ('setWidth', (nav_width,))))
                label = w.t(available[ident][1])
                if ident == active_tab:
                    label = w.t('recordings_active_tab', tab=label)  # Shared ASCII active-tab marker.
                required.append(('setLabel', (label,)))
            if not shown or any(self.memo.values.get((control, method)) != args for method, args in required):
                self._withdraw(ident)
            committed = True
            for method, args in required:
                committed = self.memo.best_effort(control, method, *args) and committed
            if not shown or not committed:
                available.pop(ident, None)
                if shown:
                    self.memo.best_effort(control, 'setEnabled', False)
                    self.memo.best_effort(control, 'setVisible', False)
        current_nav = next((ident for ident, code in NAV.items()
                            if ident in available and DESTINATIONS[code] == w.view), None)
        # Kodi's XML image controls keep their original layout coordinates.
        # Use fixed positions and toggle only visibility for the active route.
        for nav_id in NAV:
            marker = self.control(206 + nav_id - 200)
            if marker is not None:
                self.memo.best_effort(marker, 'setVisible', not guide and nav_id == current_nav)
        dashboard_cards = self.control(420)
        if dashboard_cards is not None:
            self.memo.best_effort(dashboard_cards, 'setVisible', w.view == 'Dashboard')
        for ident in range(400, 406):
            control = self.control(ident)
            if control is not None:
                self.memo.best_effort(control, 'setVisible', w.view == 'Dashboard' and ident in w._dashboard_ui.ready_cards)
        state = {ident: self._activation(ident, *entry) for ident, entry in available.items()}
        if (not guide or self.guide_region == 'grid') and (label := command_label(w, 'selection.activate')) is not None:
            state[CONTENT] = self._activation(CONTENT, 'selection.activate', label)
        elif w.view == 'Search' and w._rows():
            # Stale rows remain focusable and pageable. This command is not
            # registered for dispatch, even if the row later becomes current.
            state[CONTENT] = self._activation(CONTENT, 'selection.focus', '')
        elif guide and self.guide_region == 'grid' and getattr(w._guide_runtime, 'guide_size', None) is not None:
            from .guide_response_ui import can_scroll_retained
            if can_scroll_retained(w, w._current_data()):
                state[CONTENT] = self._activation(CONTENT, 'selection.focus', '')
        anchor = self._activation(0, 'selection.anchor', '')
        # Withdraw before SDK removals; do not let an old ID resolve to a new row.
        self.presented = MappingProxyType(dict(state))
        if gui is not None:
            scope = self._hit_scope() if plan else self._scope()
            for ident, hit in self.hits.sync(gui, (*scope, anchor.snapshot, anchor.channels), plan, batch=guide):
                state[ident] = ButtonActivation(ident, 'selection.hit', '', scope, anchor.snapshot, anchor.channels, hit.key)
        self.presented = MappingProxyType(state)
        self.selection = anchor
        # A changed job or loading snapshot can withdraw a focused action.
        # Only recover within the current pane, never across an owned modal.
        if (pane or dvr) and previous_focus in ACTIONS and previous_focus not in state and w._owns_input():
            self.initialize_focus()

    def _focus_guide_pane(self):
        if self.w.view != 'Guide' or command_label(self.w, 'selection.open') is None:
            return False
        if (getattr(self.w._guide_runtime, 'cached_display', False)
                and command_label(self.w, 'playback.play') is None):
            return self.w._guide_runtime.refresh_cached_selection()
        self.show_guide_region('pane', None)
        return True

    def click(self, activation, gui):
        if self.w._closed:
            return False
        focus = self.focus()
        if (focus is None or type(activation) is not ButtonActivation
                or not activation.matches(self.presented.get(activation.control_id))):
            return False
        ident, code = activation.control_id, activation.command
        if code == 'selection.hit':
            if (activation.target is None or
                    not activation.matches(self._activation(ident, code, '', activation.target))
                    or not self.w._select_hit(activation.target)):
                return False
            if self.w.view == 'Guide':
                return self._focus_guide_pane()
            self._set_focus(CONTENT)
            return execute_command(self.w, gui, 'selection.open')
        label = command_label(self.w, code)
        if label is None or not activation.matches(self._activation(ident, code, label)):
            return False
        if self.w.view == 'Guide' and ident == CONTENT:
            return focus == CONTENT and self._focus_guide_pane()
        return execute_command(self.w, gui, code, origin=ident, via_button=True)

    def _at_top_content(self):
        if self.w.view == 'Guide':
            guide = self.w.guide
            return guide.at_edge(-1)
        if self.w.view == 'Settings':
            return self.w.positions.get(self.w._position_key(), 0) < SETTINGS_COLUMNS
        return self.w._content_edge(UP)

    def action(self, activation, gui=None):
        action = activation.action if type(activation) is ShortcutActivation else activation
        focus = self.focus()
        if action in (BACK, NAV_BACK):
            return execute_command(self.w, gui, 'window.back', origin=focus)
        if self.w.view == 'Guide':
            if ((self.guide_region == 'pane' and action in (UP, DOWN))
                    or (self.guide_region == 'tabs' and action == DOWN)):
                if self.guide_region == 'tabs' and self.w._route.parent is None:
                    self.w._hub_session.enter_guide_now()
                self.show_guide_region('grid', CONTENT)
                return True
        if action in (WHEEL_UP, WHEEL_DOWN) and self.w.view in ('Guide', 'Recordings', 'Search'):
            # Scroll content, not the focus rail. Continued wheel travel can
            # outlive the hovered hit control when a viewport is repainted.
            if CONTENT in self.presented and focus in (CONTENT, None):
                self.w._navigate(UP if action == WHEEL_UP else DOWN)
            return True
        if focus is None:
            # Explicit travel can recover native focus after a hovered hit was
            # retired; a passive repaint and a stale Select cannot.
            if action in (LEFT, RIGHT, UP, DOWN):
                self._travel_focus(self.entry_target())
            return True
        if action in SHORTCUTS:
            if action in (INFO, CONTEXT):
                anchor = activation.selection if type(activation) is ShortcutActivation else None
                if not self.selection_current(anchor):
                    return True
            if (action not in (PAGE_UP, PAGE_DOWN)
                    or (focus == CONTENT and (self.w.view != 'Guide' or self.guide_region == 'grid'))):
                code = ('guide.info' if action == INFO and self.w.view == 'Guide'
                        and self.guide_region == 'pane' else 'guide.context'
                        if action == CONTEXT and self.w.view == 'Guide' else SHORTCUTS[action])
                execute_command(self.w, gui, code, origin=focus)
            return True
        if action not in (LEFT, RIGHT, UP, DOWN):
            return False
        if self.w.view == 'Settings' and focus == CONTENT and action in (LEFT, RIGHT):
            return False  # The owner moves one tile within the same grid row.
        if focus not in self.presented:
            self._travel_focus(self.entry_target())
            return True
        nav = tuple(i for i in self.presented if i in NAV)
        tab_ids = SEARCH_TABS if self.w.view == 'Search' else TABS
        tabs = tuple(i for i in self.presented if i in tab_ids)
        rail = tuple(i for i in self.presented if i in ACTIONS)
        if self.w.view == 'Recordings':
            tabs += tuple(i for i in RECORDINGS_ACTIONS if i in rail)
            rail = ()
        elif self.w.view == 'DVR':
            tabs += tuple(i for i in DVR_ACTIONS if i in rail)
            rail = ()
        # Don't reverse direction at the top or bottom of the shared layout.
        # Guide content still owns its own time/channel movement and viewport.
        if (focus in nav and action == UP) or (focus in rail and action == DOWN):
            return True
        active = next((i for i in nav if DESTINATIONS[NAV[i]] == self.w.view), CONTENT)
        category = self._active_tab() if tabs else active
        if category not in tabs:
            category = tabs[0] if tabs else active
        if focus in nav or focus in tabs or focus in rail:
            siblings = nav if focus in nav else tabs if focus in tabs else rail
            if self.w.view == 'Dashboard' and action == DOWN and focus in nav and rail:
                self.dashboard_rail_origin = focus
                target = rail[0]
            elif self.w.view == 'Dashboard' and action == UP and focus in rail and nav:
                target = self.dashboard_rail_origin if self.dashboard_rail_origin in nav else active
            elif action in (LEFT, RIGHT):
                target = siblings[(siblings.index(focus) + (-1 if action == LEFT else 1)) % len(siblings)]
            else:
                if focus in nav and tabs and action == DOWN:
                    target = category
                elif focus in nav:
                    target = CONTENT if CONTENT in self.presented else rail[0] if rail and action == DOWN else focus
                elif focus in tabs:
                    target = active if action == UP else CONTENT if CONTENT in self.presented else rail[0] if rail else focus
                else:
                    target = CONTENT if CONTENT in self.presented else category if nav else focus
        elif focus == CONTENT and poster_layout(self.w):
            if action in (LEFT, RIGHT):
                self.w._navigate(UP if action == LEFT else DOWN)
                return True
            target = category if action == UP else CONTENT
        elif tabs and action in (LEFT, RIGHT):
            # Reach tabs and local selectors from any page without traversing
            # a large catalogue or changing the content cursor behind focus.
            shortcut = DETAILS if self.w.view == 'DVR' else SOURCE
            target = shortcut if action == RIGHT and shortcut in (*tabs, *rail) else category
        elif action == UP and nav and self._at_top_content():
            target = category
        elif action == DOWN and rail and self.w._content_edge(DOWN):
            target = rail[0]
        else:
            return False
        self.w._playback_ui.cancel()
        self._travel_focus(target)
        return True
