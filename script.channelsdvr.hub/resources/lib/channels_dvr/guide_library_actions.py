"""Explicit, title-scoped Kodi library browsing and playback; never a DVR call."""
from dataclasses import dataclass
from threading import Event, Thread

from .guide_library_match import EPISODES, MOVIES, SHOWS, _clean, _key, _library_rows, rpc_result
from .pass_browser import display_text
from .ui_menu import command, select
from .ui_modal import dialog_for, modal_input


@dataclass(frozen=True)
class LibraryCopy:
    title: str
    ident: int
    year: int | None = None
    show_id: int | None = None
    show: str = ''
    season: int | None = None
    episode: int | None = None

    @property
    def field(self):
        return 'episodeid' if self.show_id is not None else 'movieid'

    def caption(self, w):
        title = display_text(self.title, 100, w.strings) or w.t('untitled')
        if self.show_id is not None:
            show = display_text(self.show, 80, w.strings) or w.t('unknown')
            num = (f' S{self.season:02}E{self.episode:02}' if self.season is not None
                   and self.episode is not None else '')
            return f'{show}{num}: {title}'
        return f'{title} ({self.year})' if self.year else title


def _number(row, key, low, high):
    n = row.get(key)
    return n if type(n) is int and low <= n <= high else None


def _movie(row):
    return LibraryCopy(_clean(row['title']), row['movieid'], year=_number(row, 'year', 1, 9999))


def _episode(row, show, show_id):
    if type(row.get('tvshowid')) is not int or row['tvshowid'] != show_id:
        raise ValueError('wrong show')
    return LibraryCopy(_clean(row['title']), row['episodeid'], show_id=show_id, show=show,
                       season=_number(row, 'season', 0, 9999), episode=_number(row, 'episode', 0, 9999))


def candidates(rpc, title, subtitle):
    """Exact title only; all candidates require an explicit human choice to play."""
    title, subtitle = _clean(title), _clean(subtitle)
    if not title:
        return (), 'local_match_unavailable'
    shows, total = _library_rows(rpc, SHOWS, title)
    if total > len(shows):
        return (), 'library_copy_too_many'
    if shows or (subtitle and _key(subtitle) != _key(title)):
        if not shows:
            return (), 'library_copy_none'
        if not subtitle or _key(subtitle) == _key(title):
            return (), 'library_copy_show_only'
        copies = []
        for show in shows:
            rows, total = _library_rows(rpc, EPISODES, subtitle, show['tvshowid'],
                                        extra=('tvshowid', 'season', 'episode'), cap=6)
            if total > len(rows) or len(copies) + total > 6:
                return (), 'library_copy_too_many'
            copies.extend(_episode(row, show['title'], show['tvshowid']) for row in rows)
        return tuple(copies), 'library_copy_show_only'
    rows, total = _library_rows(rpc, MOVIES, title, extra=('year',), cap=6)
    if total > len(rows):
        return (), 'library_copy_too_many'
    return tuple(_movie(row) for row in rows), 'library_copy_none'


def current_copy(rpc, copy, *, plot=False):
    episode = copy.show_id is not None
    method, key, properties = ('VideoLibrary.GetEpisodeDetails', 'episodedetails',
                              ['title', 'tvshowid', 'showtitle', 'season', 'episode']) if episode else (
                              'VideoLibrary.GetMovieDetails', 'moviedetails', ['title', 'year'])
    if plot:
        properties.append('plot')
    result = rpc_result(rpc, method, {copy.field: copy.ident, 'properties': properties})
    row = result.get(key) if isinstance(result, dict) else None
    if (not isinstance(row, dict) or type(row.get(copy.field)) is not int or row[copy.field] != copy.ident
            or _key(row.get('title')) != _key(copy.title)
            or (episode and _key(row.get('showtitle')) != _key(copy.show))):
        raise ValueError('library copy changed')
    fresh = (_episode(row, copy.show, copy.show_id) if episode else _movie(row))
    if fresh != copy:
        raise ValueError('library copy changed')
    return row.get('plot') if plot else True


class LibraryActions:
    """One bounded wait on explicit choice; late readers never drive GUI or playback."""

    def __init__(self, rpc, *, wait=2.0):
        self.rpc, self.wait = rpc, wait
        self._reader = None

    def _read(self, w, operation):
        if self._reader is not None and not self._reader.is_set():
            return None
        done, result = Event(), []

        def worker():
            try:
                result.append(operation(self.rpc))
            except Exception:
                result.append(None)
            finally:
                done.set()

        self._reader = done
        with modal_input(w):
            try:
                Thread(target=worker, daemon=True, name='channels-kodi-copy-read').start()
            except RuntimeError:
                done.set()
                return None
            return result[0] if done.wait(self.wait) else None

    def show(self, w, gui):
        w._dispatcher.assert_owner()
        event = w.selected_indexed_event()
        if event is None or not callable(self.rpc):
            return
        anchor = w._chrome.command_activation('guide.library', 'guide_library_copies')

        def current():
            return (not w._closed and w._owns_input() and w.selected_indexed_event() is event
                    and w._chrome.command_current(anchor))

        dialog = dialog_for(w, gui)
        result = self._read(w, lambda rpc: candidates(rpc, event.title, event.episode_title))
        if not current():
            return
        if result is None or not result[0]:
            dialog.ok(w.t('guide_library_copies'), w.t(result[1] if result is not None else 'local_match_unavailable'))
            return
        copies, _ = result
        if len(copies) > 1:
            titles = [copy.caption(w) for copy in copies]
            labels = [w.t('library_copy_numbered', title=title, number=i+1) if titles.count(title) > 1 else title
                      for i, title in enumerate(titles)]
            pick = command(tuple(enumerate(labels)), dialog.select(w.t('library_copy_matches'), labels))
            if pick is None or not current():
                return
            copy = copies[pick]
        else:
            copy = copies[0]
        action = command((('view', ''), ('play', '')), dialog.select(
            copy.caption(w), [w.t('library_copy_view'), w.t('library_copy_play')]))
        if action is None or not current():
            return
        detail = self._read(w, lambda rpc: current_copy(rpc, copy, plot=action == 'view') or '')
        if not current():
            return
        if detail is None:
            dialog.ok(w.t('guide_library_copies'), w.t('library_copy_changed'))
        elif action == 'view':
            plot = display_text(detail, 3500, w.strings) or w.t('no_description')
            dialog.textviewer(copy.caption(w), plot)
        elif detail is True and w._owns_playback_foreground():
            # Only a freshly revalidated Kodi DB id from an expressly selected copy.
            # Not a DVR playback request, path, addon URL, or arbitrary command.
            try:
                opened = rpc_result(self.rpc, 'Player.Open', {'item': {copy.field: copy.ident}}) == 'OK'
            except Exception:
                opened = False
            if not opened:
                dialog.ok(w.t('guide_library_copies'), w.t('library_copy_play_failed'))
