"""Deliberate native Kodi TV-show browser handoff, never a player command."""
from .guide_library_match import SHOWS, _clean, _library_rows, rpc_result
from .ui_modal import dialog_for


def series_id(rpc, selected_title):
    title = _clean(selected_title)
    if not title:
        return None
    rows, total = _library_rows(rpc, SHOWS, title)
    return rows[0]['tvshowid'] if total == 1 and len(rows) == 1 else None


def open_episodes(w, gui):
    event = w.selected_indexed_event()
    anchor = w._chrome.selection
    library = w._library_actions
    if (event is None or anchor is None or not callable(library.rpc)
            or not w._owns_playback_foreground()):
        return
    ident = library._read(w, lambda rpc: series_id(rpc, event.title))
    if (not w._owns_playback_foreground() or not w._chrome.selection_current(anchor)
            or w.selected_indexed_event() is not event):
        return
    if type(ident) is int and ident > 0:
        directory = f'videodb://tvshows/titles/{ident}/-1/'
        try:
            if rpc_result(library.rpc, 'GUI.ActivateWindow',
                          {'window':'videos','parameters':[directory,'return']}) == 'OK':
                return
        except Exception:
            pass
    dialog_for(w, gui).ok(w.t('guide_episodes'), w.t('guide_episodes_unavailable'))
