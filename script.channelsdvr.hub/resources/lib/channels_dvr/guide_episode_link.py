"""Deliberate native Kodi TV-show browser handoff, never a player command."""
from .guide_library_match import SHOWS, _clean, _key, _library_rows, rpc_result
from .kodi_compat import set_video_metadata
from .native_video_info import show as native_video_info
from .pass_browser import display_text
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


def current_series(rpc, title, expected):
    """Recheck both uniqueness and the exact Kodi identity held by the Guide."""
    if type(expected) is not int or not 0 < expected <= 2147483647 or series_id(rpc, title) != expected:
        return None
    result = rpc_result(rpc, 'VideoLibrary.GetTVShowDetails',
                        {'tvshowid': expected, 'properties': ['title', 'plot', 'year', 'genre', 'mpaa']})
    row = result.get('tvshowdetails') if isinstance(result, dict) else None
    if (type(row) is not dict or type(row.get('tvshowid')) is not int
            or row['tvshowid'] != expected or _key(row.get('title')) != _key(title)):
        return None
    return row


def open_series_info(w, gui):
    proof = w._guide_input.series_proof()
    event, anchor = w.selected_indexed_event(), w._chrome.selection
    library = w._library_actions
    if (proof is None or event is None or anchor is None or library.host is None
            or not callable(library.rpc) or not w._owns_playback_foreground()):
        return False
    ident = proof[3]
    detail = library._read(w, lambda rpc: current_series(rpc, event.title, ident))
    if (not w._owns_playback_foreground() or not w._chrome.selection_current(anchor)
            or w.selected_indexed_event() is not event or w._guide_input.series_proof() != proof):
        return True  # Stale activation: do not open either destination.
    if detail is None:
        return False
    path = f'videodb://tvshows/titles/{ident}/'
    try:
        item = gui.ListItem(label=detail['title'], path=path, offscreen=True)
        item.setIsFolder(True)
        labels = {'dbid': ident, 'mediatype': 'tvshow', 'title': detail['title'],
                  'tvshowtitle': detail['title'], 'plot': display_text(detail.get('plot'), 3500, w.strings)}
        if type(detail.get('year')) is int and 0 < detail['year'] < 10000:
            labels['year'] = detail['year']
        if type(detail.get('genre')) is list:
            labels['genre'] = [display_text(g, 80, w.strings) for g in detail['genre'][:12]
                               if type(g) is str and g.strip()]
        if type(detail.get('mpaa')) is str and detail['mpaa'].strip():
            labels['mpaa'] = display_text(detail['mpaa'], 60, w.strings)
        set_video_metadata(item, labels)
        return native_video_info(w, library.host, gui, gui.Dialog(), item)
    except (RuntimeError, TypeError, ValueError, AttributeError):
        return True
