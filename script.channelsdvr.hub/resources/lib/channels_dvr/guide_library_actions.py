"""Explicit, title-scoped Kodi library browsing and playback; never a DVR call."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Event, Thread
import re

from .guide_library_match import EPISODES, SHOWS, _clean, _key, _library_rows, has_episode_numbers, movie_evidence, numbered_episode_rows, rpc_result
from .kodi_compat import set_video_metadata
from .native_video_info import show as show_native_info
from .pass_browser import display_text
from .ui_menu import command
from .ui_modal import dialog_for, modal_call, modal_input


@dataclass(frozen=True)
class LibraryCopy:
    title: str
    ident: int
    year: int | None = None
    show_id: int | None = None
    show: str = ''
    season: int | None = None
    episode: int | None = None
    original_title: str = ''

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


def _movie(row, original_title=''):
    return LibraryCopy(_clean(row['title']), row['movieid'],
                       year=_number(row, 'year', 1, 9999), original_title=original_title)


def _episode(row, show, show_id):
    if type(row.get('tvshowid')) is not int or row['tvshowid'] != show_id:
        raise ValueError('wrong show')
    return LibraryCopy(_clean(row['title']), row['episodeid'], show_id=show_id, show=show,
                       season=_number(row, 'season', 0, 9999), episode=_number(row, 'episode', 0, 9999))


def candidates(rpc, title, subtitle, release_year=None, *, verified_kind=None, season=None, episode=None):
    """All candidates require an explicit human choice to play."""
    title, subtitle = _clean(title), _clean(subtitle)
    if not title:
        return (), 'local_match_unavailable'
    shows, total = _library_rows(rpc, SHOWS, title)
    if total > len(shows):
        return (), 'library_copy_too_many'
    if (verified_kind == 'movie' and shows) or (verified_kind == 'episode' and total != 1):
        return (), 'local_match_ambiguous'
    if shows:
        numbered = verified_kind == 'episode' and has_episode_numbers(season, episode)
        if not numbered and (not subtitle or _key(subtitle) == _key(title)):
            return (), 'library_copy_show_only'
        if verified_kind == 'episode':
            movies = movie_evidence(rpc, title, release_year, check_show=False)
            if movies.matches or movies.incomplete or movies.uncertain:
                return (), 'local_match_ambiguous'
        if numbered:
            show = shows[0]
            title_hint = subtitle if _key(subtitle) != _key(title) else ''
            rows = numbered_episode_rows(rpc, show['tvshowid'], season, episode, title_hint)
            return tuple(_episode(row, show['title'], show['tvshowid']) for row in rows), 'library_copy_show_only'
        copies = []
        for show in shows:
            rows, total = _library_rows(rpc, EPISODES, subtitle, show['tvshowid'],
                                        extra=('tvshowid', 'season', 'episode'), cap=6)
            if total > len(rows) or len(copies) + total > 6:
                return (), 'library_copy_too_many'
            copies.extend(_episode(row, show['title'], show['tvshowid']) for row in rows)
        return tuple(copies), 'library_copy_show_only'
    # A subtitle on an unclassified airing is not enough to assume a film.
    # Known movies may have broadcaster subtitles; known episodes never fall back.
    if verified_kind != 'movie' and subtitle and _key(subtitle) != _key(title):
        return (), 'library_copy_none'
    movies = movie_evidence(rpc, title, release_year)
    if movies.incomplete or movies.uncertain or movies.show_collision:
        return (), 'local_match_unavailable'
    return tuple(_movie(row, alias) for row, alias in movies.matches), 'library_copy_none'


def current_copy(rpc, copy, *, plot=False, native=False):
    if type(copy.ident) is not int or not 0 < copy.ident <= 2147483647:
        raise ValueError('invalid library id')
    episode = copy.show_id is not None
    method, key, properties = ('VideoLibrary.GetEpisodeDetails', 'episodedetails',
                              ['title', 'tvshowid', 'showtitle', 'season', 'episode']) if episode else (
                              'VideoLibrary.GetMovieDetails', 'moviedetails', ['title', 'year'])
    if plot or native:
        properties.append('plot')
    if native:
        properties.append('file')
    if copy.original_title:
        properties.append('originaltitle')
    result = rpc_result(rpc, method, {copy.field: copy.ident, 'properties': properties})
    row = result.get(key) if isinstance(result, dict) else None
    if (not isinstance(row, dict) or type(row.get(copy.field)) is not int or row[copy.field] != copy.ident
            or _key(row.get('title')) != _key(copy.title)
            or (episode and _key(row.get('showtitle')) != _key(copy.show))):
        raise ValueError('library copy changed')
    alias = _clean(row.get('originaltitle')) if copy.original_title else ''
    fresh = (_episode(row, copy.show, copy.show_id) if episode else _movie(row, alias))
    if fresh != copy:
        raise ValueError('library copy changed')
    return row if native else row.get('plot') if plot else True


def _native_info(w, gui, copy, detail, plot, host=None):
    # Accept file paths from the freshly verified library row. Plugin, HTTP and
    # other executable or streaming URLs are ineligible for this native handoff.
    path = detail.get('file')
    if (type(path) is not str or not 0 < len(path) <= 4096 or not path.isprintable()
            or '|' in path or not re.match(r'^(?:/(?!/)|[A-Za-z]:[\\/]|smb://[^/]+/|nfs://[^/]+/)', path)):
        return False
    try:
        item = gui.ListItem(label=copy.title, path=path, offscreen=True)
        labels = {'dbid': copy.ident, 'mediatype': 'episode' if copy.show_id is not None else 'movie',
                  'title': copy.title, 'plot': plot, 'filenameandpath': path}
        if copy.year is not None:
            labels['year'] = copy.year
        if copy.show_id is not None:
            labels['tvshowtitle'] = copy.show
            if copy.season is not None:
                labels['season'] = copy.season
            if copy.episode is not None:
                labels['episode'] = copy.episode
        set_video_metadata(item, labels)
        if host is not None and w.view == 'Guide':
            return show_native_info(w, host, gui, gui.Dialog(), item)
        return modal_call(w, gui.Dialog().info, item) is True
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return False


class LibraryActions:
    """One bounded wait on explicit choice; late readers never drive GUI or playback."""

    def __init__(self, rpc, *, wait=2.0, host=None):
        self.rpc, self.wait, self.host = rpc, wait, host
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

    def preview(self, w, event, *, verified_kind=None):
        if not callable(self.rpc):
            return ()
        result = self._read(w, lambda rpc: candidates(
            rpc, event.title, event.episode_title, event.facts.release_year, verified_kind=verified_kind,
            season=event.facts.season, episode=event.facts.episode))
        return result[0] if result is not None else ()

    def show_exact_info(self, w, gui, copy, current):
        if not current():
            return
        detail = self._read(w, lambda rpc: current_copy(rpc, copy, plot=True, native=True))
        if not current():
            return
        dialog = dialog_for(w, gui)
        if detail is None:
            dialog.ok(w.t('guide_library_short'), w.t('library_copy_changed'))
            return
        plot = display_text(detail.get('plot'), 3500, w.strings) or w.t('no_description')
        if not _native_info(w, gui, copy, detail, plot, self.host) and current():
            dialog.textviewer(copy.caption(w), plot)

    def show(self, w, gui, copies, current, *, native=False):
        w._dispatcher.assert_owner()
        if not copies or not current():
            return
        dialog = dialog_for(w, gui)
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
            copy.caption(w), [w.t('library_copy_native' if native else 'library_copy_view'),
                              w.t('library_copy_play')]))
        if action is None or not current():
            return
        detail = self._read(w, lambda rpc: current_copy(
            rpc, copy, plot=action == 'view', native=native and action == 'view') or '')
        if not current():
            return
        if detail is None:
            dialog.ok(w.t('guide_library_copies'), w.t('library_copy_changed'))
        elif action == 'view':
            plot = display_text(detail.get('plot') if native else detail, 3500, w.strings) or w.t('no_description')
            if not native or not _native_info(w, gui, copy, detail, plot, self.host):
                if current():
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
            return opened
