"""Read-only title evidence from this Kodi profile."""
from collections import OrderedDict
from dataclasses import dataclass
import json
import re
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
_MOVIE_CAP = 6
_SEASON_CAP = 48
_POSSIBLE_SHOW = 'local_match_possible_show'
_YEAR_SUFFIX = re.compile(r' +\(([0-9]{4})\)$| +\[([0-9]{4})\]$')
_SEPARATOR = re.compile(r' *[:–—] *| +- +')
_TERM = re.compile(r'[^\W_]+(?: +[^\W_]+)*')
_WORD = re.compile(r'[^\W_]+')
# Meaningful separators such as a colon, plus sign or slash are not removed.
_TYPOGRAPHY = str.maketrans({'‘': "'", '’': "'", '“': '"', '”': '"',
                             '‐': '-', '‑': '-', '﹠': '&', '＆': '&'})
_STANDALONE_AMP = re.compile(r'(?<=\s)&(?=\s)')
_SERIAL_COMMA = re.compile(r', +(?=and )', re.IGNORECASE)
_STOP_WORDS = frozenset(('a', 'an', 'and', 'at', 'for', 'in', 'of', 'on', 'or', 'the', 'to'))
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


def _year(value):
    return value if type(value) is int and 1 <= value <= 9999 else None


def _film_title(value):
    title = _clean(value)
    suffix = _YEAR_SUFFIX.search(title)
    if suffix:
        year = int(suffix[1] or suffix[2])
        if 1870 <= year <= 2200:
            return title[:suffix.start()], year
    return title, None


def _title_spacing(title):
    return ' '.join(title.translate(_TYPOGRAPHY).split())


def _film_key(title):
    title = _STANDALONE_AMP.sub('and', _title_spacing(title))
    return _SEPARATOR.sub(':', _SERIAL_COMMA.sub(' ', title)).casefold()


def _candidate_words(title):
    # Native contains filters cannot see normalized spellings. Use up to
    # three literal words that survive all our allowed transformations, then
    # compare the full normalized title locally. Never pass SQL wildcards.
    words = tuple(dict.fromkeys(_WORD.findall(_title_spacing(title))))
    useful = tuple(w for w in words if w.casefold() not in _STOP_WORDS and not w.isdecimal())
    return tuple(sorted(useful or words, key=len, reverse=True)[:3])


class _InvalidParams(ValueError):
    pass


def rpc_result(rpc, method, params):
    raw = rpc(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}))
    if type(raw) is not str or len(raw) > 32768:
        raise ValueError('library result')
    envelope = json.loads(raw)
    if not isinstance(envelope, dict) or envelope.get('id') != 1:
        raise ValueError('library result')
    if 'error' in envelope:
        error = envelope['error']
        if isinstance(error, dict) and error.get('code') == -32602:
            raise _InvalidParams('library parameters')
        raise ValueError('library result')
    return envelope.get('result')


def _library_rows(rpc, method, title, show_id=None, *, extra=(), cap=2,
                  field='title', operator='is', terms=()):
    _QUERY[method]  # closed method registry
    if not title or ((method == EPISODES) != (type(show_id) is int and show_id > 0)):
        raise ValueError('invalid library lookup')
    clauses = [{'field': field, 'operator': operator, 'value': v} for v in (terms or (title,))]
    params = {'properties': ['title', *extra], 'limits': {'start': 0, 'end': cap},
              'filter': {'and': clauses} if len(clauses) > 1 else clauses[0]}
    if method == EPISODES:
        params['tvshowid'] = show_id
    return _checked_rows(rpc, method, params, cap, title if operator == 'is' and field == 'title' else None)


def _checked_rows(rpc, method, params, cap, exact_title=None):
    collection, id_field = _QUERY[method]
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
        if not _clean(row.get('title')):
            raise ValueError('missing library title')
        if exact_title is not None and _key(row['title']) != _key(exact_title):
            raise ValueError('inexact library search')
        if row[id_field] in seen:
            raise ValueError('repeated library row')
        seen.add(row[id_field])
    return tuple(rows), total


def _query(rpc, method, title, show_id=None):
    rows, _ = _library_rows(rpc, method, title, show_id)
    return tuple(row[_QUERY[method][1]] for row in rows)


@dataclass(frozen=True)
class MovieEvidence:
    matches: tuple = ()
    uncertain: bool = False
    incomplete: bool = False
    show_collision: bool = False


def movie_evidence(rpc, title, release_year, *, active=lambda: True, check_show=True):
    """Use bounded native candidates and independently check each full film title."""
    base, decorated_year = _film_title(title)
    release_year = _year(release_year)
    if decorated_year and release_year and decorated_year != release_year:
        return MovieEvidence(uncertain=True)
    expected_year = release_year or decorated_year
    # An unusual file-like name can still use the legacy single safe term.
    # Canonical equivalence never treats a wildcard as a word separator.
    term = max(_TERM.findall(base), key=len, default='')
    words = _candidate_words(base) if not any(c in base for c in '%_') else ()
    contains = sum(c.isalnum() for c in term) >= 4 or bool(words and len(words[0]) >= 4)
    terms = words if contains and len(words) > 1 else ()
    value, operator = (terms[0] if terms else term, 'contains') if contains else (base, 'is')
    filters = [('title', value, operator, terms)]
    if not contains and base != title:
        filters.append(('title', title, 'is', ()))
    if contains or _TERM.fullmatch(base):
        filters.append(('originaltitle', value, operator, terms))

    matches, unresolved, conflicts = {}, set(), set()
    film_key = _film_key(base)
    for field, query, operation, anchors in filters:
        if not active():
            return None
        extra = ('year', 'originaltitle') if field == 'originaltitle' else ('year',)
        try:
            rows, total = _library_rows(rpc, MOVIES, query, extra=extra, cap=_MOVIE_CAP,
                                        field=field, operator=operation, terms=anchors)
        except _InvalidParams:
            if field == 'originaltitle':
                continue  # Older or incompatible RPC schemas can still check the displayed title.
            raise
        if total >= _MOVIE_CAP:
            return MovieEvidence(incomplete=True)
        for row in rows:
            name, name_year = _film_title(row.get(field))
            if not name or _film_key(name) != film_key:
                continue
            # A nonempty alias from a native filtered response is positive evidence.
            # Any available year must agree with the other evidence for this copy.
            _, title_year = _film_title(row['title'])
            local_years = {year for year in (name_year, title_year, _year(row.get('year'))) if year}
            ident = row['movieid']
            if len(local_years) > 1 or (expected_year and local_years and expected_year not in local_years):
                conflicts.add(ident)
                continue
            if expected_year and not local_years:
                unresolved.add(ident)
                continue
            alias = _clean(row[field]) if field == 'originaltitle' else ''
            matches.setdefault(ident, (row, alias))

    for ident in conflicts:
        matches.pop(ident, None)
    if check_show and matches and (decorated_year or _SEPARATOR.search(base)
                                  or any(alias or _key(row['title']) != _key(title)
                                         for row, alias in matches.values())):
        if not active():
            return None
        # Alternate spelling can reveal a TV collision but cannot confirm a show.
        rows, total = _library_rows(rpc, SHOWS, value, cap=_MOVIE_CAP, operator=operator, terms=terms)
        if total >= _MOVIE_CAP:
            return MovieEvidence(incomplete=True)
        if any(_film_key(_film_title(row['title'])[0]) == film_key for row in rows):
            return MovieEvidence(show_collision=True)
    return MovieEvidence(tuple(matches.values()), bool(unresolved.difference(matches, conflicts)))


def _title_shape(title):
    value = _film_key(_clean(title)).translate({39: None})
    return tuple(re.findall(r'[^\W_]+', value))


def _show_variant(rpc, title, subtitle):
    words = _title_shape(title)
    hint = _title_shape(subtitle)
    # Some guides prefix a host's name to the series and repeat the shorter
    # series name in EpisodeTitle. Use it only as a corroborated title suffix.
    if len(words) > len(hint) >= 2 and words[-len(hint):] == hint:
        rows, total = _library_rows(rpc, SHOWS, subtitle)
        if len(rows) == total == 1:
            return True
    presenter = re.fullmatch(r"[A-Za-z]+(?: [A-Za-z]+){1,3}['’]s (.+)", title, flags=re.I)
    if presenter and len(_title_shape(presenter[1])) >= 2:
        rows, total = _library_rows(rpc, SHOWS, presenter[1])
        if len(rows) == total == 1:
            return True
    anchors = _candidate_words(title)
    if not anchors or len(anchors[0]) < 4:
        return False
    rows, total = _library_rows(rpc, SHOWS, anchors[0], cap=6, operator='contains', terms=anchors)
    return total <= len(rows) and sum(_title_shape(row['title']) == words for row in rows) == 1


def has_episode_numbers(season, episode):
    return type(season) is int and 0 <= season <= 999 and type(episode) is int and 1 <= episode <= 9999


def numbered_episode_rows(rpc, show_id, season, episode, subtitle):
    """Kodi allows a bounded season read; validate the exact show and S/E locally."""
    if not has_episode_numbers(season, episode) or type(show_id) is not int or show_id < 1:
        return ()
    params = {'tvshowid': show_id, 'season': season, 'limits': {'start': 0, 'end': _SEASON_CAP},
              'properties': ['title', 'season', 'episode', 'tvshowid']}
    rows, total = _checked_rows(rpc, EPISODES, params, _SEASON_CAP)
    if total > len(rows):
        return ()
    matches = [r for r in rows if type(r.get('tvshowid')) is int and r['tvshowid'] == show_id
               and type(r.get('season')) is int and r['season'] == season
               and type(r.get('episode')) is int and r['episode'] == episode]
    if len(matches) != 1 or (subtitle and _title_shape(subtitle) != _title_shape(matches[0]['title'])):
        return ()
    return tuple(matches)


def lookup(rpc, title, subtitle, active=lambda: True, *, release_year=None, facts_sink=None,
           verified_kind=None, season=None, episode=None):
    """Return only a closed status key; never pass library items to the UI/cache."""
    try:
        shows = _query(rpc, SHOWS, title) if active() else ()
        if not active():
            return None
        if len(shows) > 1:
            return _AMBIGUOUS
        if verified_kind == 'episode' and not shows:
            return _POSSIBLE_SHOW if _show_variant(rpc, title, subtitle) else _STATUS['none']
        if verified_kind is None and not shows and subtitle and _key(subtitle) != _key(title):
            return _STATUS['none']
        if verified_kind == 'movie' and shows:
            return _AMBIGUOUS
        movies = movie_evidence(rpc, title, release_year, active=active, check_show=not shows)
        if movies is None or not active():
            return None
        if movies.incomplete or (movies.uncertain and not (shows or movies.matches)):
            return _UNAVAILABLE
        if movies.show_collision or len(movies.matches) + bool(shows) + movies.uncertain > 1:
            return _AMBIGUOUS
        if shows and has_episode_numbers(season, episode) and verified_kind == 'episode':
            title_hint = subtitle if _key(subtitle) != _key(title) else ''
            try:
                numbered = numbered_episode_rows(rpc, shows[0], season, episode, title_hint)
            except (ValueError, RuntimeError, TypeError):
                numbered = ()
            if numbered and active():
                if facts_sink is not None:
                    facts_sink(kind='episode', dbid=numbered[0]['episodeid'], title=numbered[0]['title'],
                               show_id=shows[0], show_title=title)
                return _STATUS['episode']
        elif shows and subtitle and _key(subtitle) != _key(title):
            if not active():
                return None
            episodes = _query(rpc, EPISODES, subtitle, shows[0])
            if len(episodes) > 1:
                return _AMBIGUOUS
            if episodes:
                if facts_sink is not None and active():
                    facts_sink(kind='episode', dbid=episodes[0], title=subtitle,
                               show_id=shows[0], show_title=title)
                return _STATUS['episode']
        if facts_sink is not None and active():
            if shows:
                facts_sink(kind='show', dbid=shows[0], title=title)
            elif movies.matches:
                row, _ = movies.matches[0]
                facts_sink(kind='movie', dbid=row['movieid'], title=row['title'])
        return _STATUS['show' if shows else 'movie' if movies.matches else 'none']
    except Exception:
        return _UNAVAILABLE


def _event_lookup_key(event):
    kind = {'series': 'episode', 'movie': 'movie'}.get(event.facts.kind)
    return (_clean(event.title), _clean(event.episode_title), event.facts.release_year, kind,
            event.facts.season, event.facts.episode)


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
        self._facts = None
        self._copy_id = self._series_id = None
        self._expires = 0.0

    @staticmethod
    def _background(job):
        Thread(target=job, name='channels-guide-library-read', daemon=True).start()

    def _active(self, token):
        with self._lock:
            return self._current is token and not self._closed

    def _run(self, token, key):
        title, subtitle, year, kind, season, episode = key
        facts, copy_ids, series_ids = [], [], []
        active = lambda: self._active(token)

        def load_facts(**identity):
            if identity.get('kind') in ('movie', 'episode'):
                copy_ids.append(identity['dbid'])
            if identity['kind'] == 'show':
                series_ids.append(identity['dbid'])
            elif identity['kind'] == 'episode':
                series_ids.append(identity['show_id'])
            try:
                # Deferred import after module initialization; the helper reuses RPC validation.
                from .guide_local_facts import read_local_facts
                result = read_local_facts(self._rpc, active=active, **identity)
                if result is not None:
                    facts.append(result)
            except Exception:
                pass  # Optional metadata never blocks a valid match badge.

        status = lookup(self._rpc, title, subtitle, active=active, release_year=year,
                        facts_sink=load_facts, verified_kind=kind, season=season, episode=episode)
        with self._lock:
            self._busy = False
            if not self._closed and self._current is token and status:
                self._result = (token, key, status, facts[0] if facts else None, copy_ids[0] if copy_ids else None,
                                series_ids[0] if series_ids else None)

    def invalidate(self, *, forget=False):
        if forget and self._focus is not None:
            self._cache.pop(self._focus[-1], None)
        with self._lock:
            self._current = None
            self._result = None
        self._focus = None
        self._status = ''
        self._facts = None
        self._copy_id = self._series_id = None
        self._expires = 0.0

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
        key = _event_lookup_key(event)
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
        if self._status and now < self._expires:
            return self._status
        self._status = ''
        self._facts = None
        self._copy_id = self._series_id = None
        with self._lock:
            result, self._result = self._result, None
            token = self._current
        if result and result[0] is token:
            _, saved_key, self._status, self._facts, self._copy_id, self._series_id = result
            self._expires = now + (8 if self._status == _UNAVAILABLE else _CACHE_SECONDS)
            self._cache[saved_key] = (self._expires, self._status, self._facts, self._copy_id, self._series_id)
            self._cache.move_to_end(saved_key)
            while len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
            return self._status
        cached = self._cache.pop(key, None)
        if cached and now < cached[0]:
            self._cache[key] = cached
            self._expires, self._status, self._facts, self._copy_id, self._series_id = cached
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
            self._expires = now + 8
        return self._status

    def copy_proof(self, event):
        """Scalar evidence for a single fresh movie or episode on this airing."""
        if (self._status not in (_STATUS['movie'], _STATUS['episode'])
                or self._copy_id is None or self._clock() >= self._expires):
            return None
        key = _event_lookup_key(event)
        if self._focus == (event.channel, event.id, event.start, key):
            return self._current, self._expires, self._status, self._copy_id
        return None


    def series_proof(self, event):
        """Evidence for an independently matched show, even without a local episode."""
        if (self._status not in (_STATUS['show'], _STATUS['episode'])
                or self._series_id is None or self._clock() >= self._expires):
            return None
        key = _event_lookup_key(event)
        if self._focus == (event.channel, event.id, event.start, key):
            return self._current, self._expires, self._status, self._series_id
        return None


    def facts_for(self, event):
        if event is None or self._facts is None or self._clock() >= self._expires:
            return None
        key = _event_lookup_key(event)
        if self._focus != (event.channel, event.id, event.start, key):
            return None
        return self._facts
