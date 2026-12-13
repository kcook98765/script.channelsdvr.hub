"""Optional display facts from an independently established Kodi library match."""

from __future__ import annotations

from dataclasses import dataclass
import math
from unicodedata import category

from .guide_library_match import _key, rpc_result


@dataclass(frozen=True)
class LocalFacts:
    genres: tuple[str, ...] = ()
    rating: float | None = None
    votes: int | None = None
    mpaa: str | None = None


_FIELDS = ('title', 'genre', 'rating', 'votes', 'mpaa')


def _id(value):
    return type(value) is int and 1 <= value <= 2147483647


def _display(value):
    if type(value) is not str or len(value) > 80 or any(
        char in '[]' or category(char).startswith('C') for char in value
    ):
        return None
    return value.strip() or None


def _genres(value):
    if type(value) is not list or len(value) > 32:
        return ()
    return tuple(dict.fromkeys(label for item in value if (label := _display(item))))[:12]


def _votes(value):
    # Kodi 21.3 serializes votes as decimal text. No fuzzy grouping/locale coercion.
    if type(value) is str and 1 <= len(value) <= 10 and value.isascii() and value.isdecimal():
        value = int(value)
    return value if _id(value) else None


def _details(rpc, kind, dbid, title, *, genre_only=False):
    method, key, field = {
        'movie': ('GetMovieDetails', 'moviedetails', 'movieid'),
        'show': ('GetTVShowDetails', 'tvshowdetails', 'tvshowid'),
        'episode': ('GetEpisodeDetails', 'episodedetails', 'episodeid'),
    }[kind]
    if kind == 'episode':
        # Episode does not expose MPAA; its genre cannot stand in for show genre.
        properties = ('title', 'showtitle', 'tvshowid', 'rating', 'votes')
    else:
        properties = ('title', 'genre') if genre_only else _FIELDS
    result = rpc_result(rpc, 'VideoLibrary.' + method, {field: dbid, 'properties': list(properties)})
    row = result.get(key) if type(result) is dict else None
    if (type(row) is not dict or not _id(row.get(field)) or row[field] != dbid
            or _key(row.get('title')) != _key(title)):
        raise ValueError('library item changed')
    return row


def read_local_facts(rpc, *, kind, dbid, title, show_id=None, show_title=None,
                     active=lambda: True) -> LocalFacts | None:
    """Return only facts attached to a fresh exact library identity.

    Call on the existing match worker, not the GUI thread. It is the caller's
    responsibility to pass a previously confirmed Kodi match and drop stale
    publication results. Missing fields may fall back to Guide data independently.
    """
    if (kind not in ('movie', 'show', 'episode') or not _id(dbid) or not _key(title)
            or (kind == 'episode' and (not _id(show_id) or not _key(show_title)))
            or (kind != 'episode' and (show_id is not None or show_title is not None))):
        return None
    try:
        if not active():
            return None
        row = _details(rpc, kind, dbid, title)
        if not active():
            return None
        if kind == 'episode' and (
            not _id(row.get('tvshowid')) or row['tvshowid'] != show_id
            or _key(row.get('showtitle')) != _key(show_title)
        ):
            return None
        rating = row.get('rating')
        votes = _votes(row.get('votes'))
        # The empty Kodi default serializes 0.0 and 0. A genuine zero is only
        # distinguishable when reported with a positive vote count.
        if (type(rating) not in (int, float) or not 0 <= rating <= 10
                or not math.isfinite(rating) or (rating == 0 and votes is None)):
            rating, votes = None, None
        if kind != 'episode':
            return LocalFacts(_genres(row.get('genre')), rating, votes, _display(row.get('mpaa')))
        try:
            show = _details(rpc, 'show', show_id, show_title, genre_only=True)
        except Exception:
            show = {}   # Parent genre is optional; only the validated episode rating survives.
        if not active():
            return None
        return LocalFacts(_genres(show.get('genre')), rating, votes)
    except Exception:
        return None
