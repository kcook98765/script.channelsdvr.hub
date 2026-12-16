"""Project the existing owner-fenced recordings browser into native Kodi rows."""
from .airing_facts import subtitle_line
from .browser import origin_label
from .kodi_compat import set_video_metadata
from .pass_browser import display_text
from .library import PAGE_ROWS
from .ui_hits import Hit
from .ui_recordings import progress_notice, rows_status

LIST, POSTERS = 330, 350
TITLE = 331
DETAIL = 332
_PANEL = (TITLE, DETAIL, 333)
_LEFT, _TOP, _WIDTH, _PITCH = 80, 311, 1760, 82
_CARD = 293
_CARD_HEIGHT = 488


def poster_layout(w):
    return w.view == 'Recordings' and getattr(w, '_layout_choices', {}).get('library') == 'posters'


def leave(w):
    if getattr(w, '_library_list_key', None) is not None:
        for ident in _PANEL:
            w.getControl(ident).setVisible(False)
        _reset_rows(w, w._library_list_key[0])
        w.getControl(TITLE).setLabel('')
        w.getControl(DETAIL).setText('')
        w._library_list_key = None


def _reset_rows(w, control):
    native = w.getControl(control)
    native.setVisible(False)
    native.reset()


def item(gui, w, row, record, selected, art=None, *, series_owner=None, continue_tab=False):
    label = (record.title.strip() or w.t('recordings_untitled')) if record else row.label
    caption = kind = poster = w.t('lib_browse_recordings')
    if record:
        kind = poster = (w.t('lib_movie') if record.is_movie else w.t(
            'lib_episode', season=record.season if record.season is not None else '?',
            episode=record.episode if record.episode is not None else '?'))
        if continue_tab and record.continue_position is not None:
            minutes, seconds = divmod(record.continue_position, 60)
            poster = w.t('recordings_continue_position', minutes=minutes, seconds=f'{seconds:02d}')
            caption = kind + '  ·  ' + poster
        else:
            caption = kind + '  ·  ' + origin_label(record.namespace, record.provenance, w.strings)
    li = gui.ListItem(label=label, label2=caption, offscreen=True)
    li.setProperty('IsPlayable', 'false')  # No path, player call or generic resolution.
    li.setProperty('HubSelected', '1' if selected else '0')
    li.setProperty('HubFolder', '1' if row.children else '0')
    li.setProperty('HubPosterCaption', poster)
    owner = record or series_owner
    series = (display_text(owner.show, 160, w.strings) if owner and not owner.is_movie else '')
    li.setProperty('HubPosterSeries', series if series and series.casefold() != label.casefold() else '')
    if art:
        li.setArt({'thumb': art})
    if record:
        labels = {'mediatype': 'movie' if record.is_movie else 'episode', 'title': label}
        if record.show:
            labels['tvshowtitle'] = record.show
        if record.season is not None:
            labels['season'] = record.season
        if record.episode is not None:
            labels['episode'] = record.episode
        if record.facts.release_year:
            labels['year'] = record.facts.release_year
        if record.facts.genres:
            labels['genre'] = list(record.facts.genres)
        if record.facts.description:
            labels['plot'] = record.facts.description
        if record.watched_known:
            labels['playcount'] = int(record.watched)
        set_video_metadata(li, labels)
    return li


def render(w, gui, rows, data):
    selected = w.library.position
    if not rows:
        leave(w)
    elif hasattr(gui, 'ListItem'):
        _list(w, gui, rows, selected)
    else:
        # Unit-test adapters without Kodi's native list API retain old coverage.
        w._render_rows(rows)
    status = rows_status(w, rows, selected)
    notice = progress_notice(w, data)
    if rows and hasattr(gui, 'ListItem'):
        limited = w.t('results_limited') if w.library.coverage_limited else ''
        w._label(112, f'{selected + 1}/{len(rows)}  ·  ' + w.library.breadcrumb + limited)
        w._label(113, notice)
        w._label(115, '')
    else:
        w._label(112, w.library.breadcrumb)
        w._label(113, notice or status)


def _preview(w, row, record):
    if not record or not record.facts.description:
        return row.detail
    series = record.show if not record.is_movie and record.show != record.title else ''
    facts = subtitle_line(record.facts, w.strings)
    summary = display_text(record.facts.description, 390, w.strings)
    return '\n\n'.join(filter(None, (' · '.join(filter(None, (series, facts))), summary)))


def _list(w, gui, rows, selected):
    # The control is display-only. The shared chrome still owns D-pad/mouse
    # navigation, identity-bookmarks, row clicks and all command admission.
    w._ensure_pool(0)
    first = w.library.top
    page = rows[first:first + PAGE_ROWS]
    records = w.library.recordings_by_row
    index = selected - first
    control = POSTERS if poster_layout(w) else LIST
    refs = w._artwork_ui.recording_refs(page)
    # Slots are bound to a single admitted frame, never to arbitrary URLs.
    continuing = w.library.mode == 'Continue'
    progress = (tuple(records[row.id].continue_position if row.id in records else None
                      for row in page) if continuing else ())
    key = (control, page, index, w.library.navigation_scope, refs,
           tuple(records[row.id].facts for row in page if row.id in records), progress)
    old = getattr(w, '_library_list_key', None)
    if key != old:
        if old is None or old[0] != control:
            _reset_rows(w, LIST if control == POSTERS else POSTERS)
        target = w.getControl(control)
        target.reset()
        target.addItems([item(gui, w, row, records.get(row.id), i == index, refs[i],
                              series_owner=records.get(row.children[0].id) if row.children else None,
                              continue_tab=continuing)
                         for i, row in enumerate(page)])
        target.setVisible(True)
        target.selectItem(index)
        row = page[index]
        record = records.get(row.id)
        title = record.title.strip() if record and record.title.strip() else row.label
        w.getControl(TITLE).setLabel(title)
        w.getControl(DETAIL).setText(_preview(w, row, record))
        for ident in _PANEL:
            w.getControl(ident).setVisible(True)
        w._library_list_key = key
    for i, row in enumerate(page):
        rect = ((_LEFT + i * _CARD, _TOP, _CARD, _CARD_HEIGHT) if control == POSTERS else
                (_LEFT, _TOP + i * _PITCH, _WIDTH, _PITCH))
        w._hit_plan.append(Hit(rect, ('row', row.id)))
