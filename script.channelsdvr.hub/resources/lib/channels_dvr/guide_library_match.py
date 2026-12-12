"""Read-only exact-title hints from this Kodi profile, never from Channels or the network."""
from collections import OrderedDict
import json
from threading import Lock, Thread
from time import monotonic
import unicodedata


MOVIES = 'VideoLibrary.GetMovies'
SHOWS = 'VideoLibrary.GetTVShows'
EPISODES = 'VideoLibrary.GetEpisodes'
_QUERY = {MOVIES: ('movies', 'movieid'), SHOWS: ('tvshows', 'tvshowid'), EPISODES: ('episodes', 'episodeid')}
GUIDE_QUIET_SECONDS = 0.2
_CACHE_SECONDS = 60
_CACHE_SIZE = 64
_UNAVAILABLE = 'local_match_unavailable'
_AMBIGUOUS = 'local_match_ambiguous'
_STATUS = {'movie': 'local_match_movie', 'show': 'local_match_show',
           'episode': 'local_match_episode', 'none': 'local_match_none'}


def _clean(value):
    if (type(value) is not str or not 0 < len(value) <= 160
            or any(unicodedata.category(c).startswith('C') for c in value)):
        return ''
    return unicodedata.normalize('NFC', value.strip())


def _key(value):
    return _clean(value).casefold()


def rpc_result(rpc, method, params):
    raw = rpc(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}))
    if type(raw) is not str or len(raw) > 32768:
        raise ValueError('library result')
    envelope = json.loads(raw)
    if not isinstance(envelope, dict) or 'error' in envelope or envelope.get('id') != 1:
        raise ValueError('library result')
    return envelope.get('result')


def _library_rows(rpc, method, title, show_id=None, *, extra=(), cap=2):
    collection, id_field = _QUERY[method]
    if not title or ((method == EPISODES) != (type(show_id) is int and show_id > 0)):
        raise ValueError('invalid library lookup')
    params = {'properties': ['title', *extra], 'limits': {'start': 0, 'end': cap},
              'filter': {'field': 'title', 'operator': 'is', 'value': title}}
    if method == EPISODES:
        params['tvshowid'] = show_id
    result = rpc_result(rpc, method, params)
    if not isinstance(result, dict) or not isinstance(result.get('limits'), dict):
        raise ValueError('library response')
    limits = result['limits']
    total = limits.get('total')
    rows = result.get(collection, [])
    if (type(total) is not int or total < 0 or not isinstance(rows, list)
            or len(rows) != min(total, cap) or limits.get('start') != 0
            or limits.get('end') != len(rows)):
        raise ValueError('library bounds')
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or type(row.get(id_field)) is not int or row[id_field] < 1:
            raise ValueError('library row')
        if _key(row.get('title')) != _key(title):
            # Do not trust a fuzzy/wildcard substitution, even if returned by Kodi.
            raise ValueError('inexact library search')
        if row[id_field] in seen:
            raise ValueError('repeated library row')
        seen.add(row[id_field])
    return tuple(rows), total


def _query(rpc, method, title, show_id=None):
    rows, _ = _library_rows(rpc, method, title, show_id)
    return tuple(row[_QUERY[method][1]] for row in rows)


def lookup(rpc, title, subtitle, active=lambda: True):
    """Return only a closed status key; never pass library items to the UI/cache."""
    try:
        shows = _query(rpc, SHOWS, title) if active() else ()
        if not active():
            return None
        movies = _query(rpc, MOVIES, title)
        if len(shows) > 1 or len(movies) > 1 or (shows and movies):
            return _AMBIGUOUS
        if shows and subtitle and _key(subtitle) != _key(title):
            if not active():
                return None
            episodes = _query(rpc, EPISODES, subtitle, shows[0])
            if len(episodes) > 1:
                return _AMBIGUOUS
            if episodes:
                return _STATUS['episode']
        return _STATUS['show' if shows else 'movie' if movies else 'none']
    except Exception:
        return _UNAVAILABLE


class IdleLibraryMatch:
    """At most one read in flight, no queue and no Kodi window/GUI on the worker."""

    def __init__(self, rpc, *, clock=monotonic, start=None):
        self._rpc, self._clock = rpc, clock
        self._start = start or self._background
        self._lock = Lock()
        self._focus = None
        self._ready_at = 0.0
        self._current = None
        self._result = None
        self._busy = False
        self._closed = False
        self._cache = OrderedDict()
        self._status = ''

    @staticmethod
    def _background(job):
        Thread(target=job, name='channels-guide-library-read', daemon=True).start()

    def _active(self, token):
        with self._lock:
            return self._current is token and not self._closed

    def _run(self, token, key):
        status = lookup(self._rpc, *key, active=lambda: self._active(token))
        with self._lock:
            self._busy = False
            if not self._closed and self._current is token and status:
                self._result = (token, key, status)

    def invalidate(self):
        with self._lock:
            self._current = None
            self._result = None
        self._focus = None
        self._status = ''

    def close(self):
        self.invalidate()
        with self._lock:
            self._closed = True
        self._cache.clear()

    def poll(self, event, *, quiet_elapsed=False):
        title = _clean(event.title) if event is not None else ''
        if not title or self._closed or not callable(self._rpc):
            self.invalidate()
            return ''
        key = (title, _clean(event.episode_title))
        focus = (event.channel, event.id, event.start, key)
        now = self._clock()
        if focus != self._focus:
            self.invalidate()
            self._focus = focus
            self._ready_at = now if quiet_elapsed else now + GUIDE_QUIET_SECONDS
            with self._lock:
                self._current = object()
        if now < self._ready_at:
            return ''
        if self._status:
            return self._status
        with self._lock:
            result, self._result = self._result, None
            token = self._current
        if result and result[0] is token:
            _, saved_key, self._status = result
            expires = now + (8 if self._status == _UNAVAILABLE else _CACHE_SECONDS)
            self._cache[saved_key] = (expires, self._status)
            self._cache.move_to_end(saved_key)
            while len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
            return self._status
        cached = self._cache.pop(key, None)
        if cached and now < cached[0]:
            self._cache[key] = cached
            self._status = cached[1]
            return self._status
        with self._lock:
            if self._busy or self._result is not None:
                return ''
            self._busy = True
        try:
            self._start(lambda: self._run(token, key))
        except RuntimeError:
            with self._lock:
                self._busy = False
            self._status = _UNAVAILABLE
        return self._status
