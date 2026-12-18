"""Recordings-only chrome and local selectors, dispatched by the Hub owner."""
from .library import MODE_LABELS, SORT_LABELS
from .normalization import DataState
from .ui_menu import command
from .ui_modal import dialog_for, modal_input
from .ui_routes import route_fence


TAB_MODES = {f'recording.tab.{mode.lower()}': mode for mode in MODE_LABELS}
TABS = {220: 'recording.tab.recent', 221: 'recording.tab.shows', 222: 'recording.tab.movies',
        223: 'recording.tab.all', 224: 'recording.tab.continue'}
SOURCE, SORT = 320, 321
TOOLS = {SOURCE: ('recording.source',), SORT: ('recording.sort',)}
ACTION_SLOTS = (301, *TOOLS, 303, 304)  # Fixed coordinates even when some commands are unavailable.
LABELS = {**{code: MODE_LABELS[mode] for code, mode in TAB_MODES.items()},
    'recording.source': 'recording_source', 'recording.sort': 'recordings_sort',
    'recording.older': 'recordings_load_older',
}
SOURCES = {'all': 'all_sources', 'dvr': 'dvr_recordings', 'import': 'imported_media',
           'unknown': 'unknown_source'}


def available(w, code):
    if w.view != 'Recordings':
        return False
    if code == 'recording.older':
        return older_label(w) is not None
    if code == 'recording.source' and w.library.mode == 'Continue':
        return False
    if code == 'recording.sort':
        return not w.library.depth
    return True


def older_label(w):
    controller = getattr(getattr(w, '_recording_ui', None), 'older', None)
    return controller.label() if controller is not None else None


def active_tab(w):
    return next(ident for ident, code in TABS.items() if TAB_MODES[code] == w.library.mode)


def _transition(w, change, origin):
    # Cover the native repaint as well as the logical change: a click arriving
    # mid-rebind must not become Select or Back in the new frame.
    with modal_input(w):
        change()
        route_fence(w)
        w.render()
        w._chrome.initialize_focus(origin)


def open_folder(w):
    row = w.library.selected
    if row is None or not row.children:
        return False
    _transition(w, w.library.open_selected, None)
    return True


def execute(w, gui, code, origin):
    if code == 'recording.older':
        loader = w._recording_ui.older
        if loader.label() == 'recordings_page_browse':
            choices, ticket = loader.choices()
            if not choices:
                return
            index = dialog_for(w, gui).select(w.t('recordings_page_browse'),
                                              [w.t(key) for key, _ in choices])
            target = command(tuple((offset, key) for key, offset in choices), index)
            if target is not None and w._owns_input():
                loader.action(target, expected=ticket)
        else:
            loader.action()
        w.render()
        return
    if code in TAB_MODES:
        mode = TAB_MODES[code]
        if mode != w.library.mode:
            _transition(w, lambda: w.library.set_mode(mode), origin)
        return

    intent = w._chrome.command_activation(code, LABELS[code])

    def current():
        return w._owns_input() and w._chrome.command_current(intent)

    dialog = dialog_for(w, gui)
    if code == 'recording.source':
        choices, selected, setter = SOURCES, w.library.provenance_filter, w.library.set_provenance_filter
    else:
        choices, selected, setter = SORT_LABELS, w.library.sort_order, w.library.set_sort
    entries = tuple(choices.items())
    index = dialog.select(w.t(LABELS[code]), [w.t(key) for _, key in entries],
                          preselect=tuple(choices).index(selected))
    chosen = command(entries, index)
    if chosen is not None and chosen != selected and current():
        _transition(w, lambda: setter(chosen), origin)


def progress_notice(w, data):
    coverage = getattr(data, 'coverage_notice', '')
    if coverage:
        controller = getattr(getattr(w, '_recording_ui', None), 'older', None)
        if controller is not None and controller.notice:
            return coverage + ' | ' + w.t(controller.notice)
        return coverage
    if w.library.mode != 'Continue' or w._live_session is None:
        return ''
    if data.loading:
        from .sync_status import enabled
        return w.t('live_loading') if enabled(w) else ''
    if data.state not in (DataState.READY, DataState.EMPTY) or data.stale:
        return w.t('recordings_progress_unavailable')
    if data.state == DataState.EMPTY:
        return w.t('recordings_continue_empty')
    warnings = w._live_session.snapshot_warning_codes
    if 'recording_progress_unavailable' in warnings:
        return w.t('recordings_progress_unavailable')
    if 'recording_progress_incomplete' in warnings:
        return w.t('recordings_progress_incomplete')
    return ''


def rows_status(w, rows, selected):
    status = (w.t('recording_rows_status', position=selected + 1, count=len(rows)) if rows
              else w.t('recordings_continue_empty' if w.library.mode == 'Continue' else 'recording_no_matches'))
    return status + w.t('results_limited') if w.library.coverage_limited else status
