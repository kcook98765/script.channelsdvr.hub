"""Find other occurrences in a caller's complete, accepted Guide snapshot."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from typing import Iterable
from unicodedata import normalize

from .models import Event

MAX_OTHER_TIMES = 48


@dataclass(frozen=True)
class OtherTimes:
    events: tuple[Event, ...]
    truncated: bool = False


def _text(value: str) -> str:
    # No substring, loose punctuation, metadata crosswalk, or fuzzy match.
    return normalize('NFC', ' '.join(value.split())).casefold()


def _identity(event: Event):
    return event.channel, event.id, event.start


def _signature(event: Event):
    return (_text(event.title), _text(event.episode_title), event.facts.release_year,
            event.facts.season, event.facts.episode)


def _same_programme(selected: Event, candidate: Event, expected) -> bool:
    title, subtitle, year, season, number = expected
    other_title, other_subtitle, other_year, other_season, other_number = _signature(candidate)
    kind, other_kind = selected.facts.kind, candidate.facts.kind
    if kind is not None and other_kind is not None and kind != other_kind:
        return False
    # Conflicting facts outweigh a potentially recycled provider identifier.
    for left, right in ((year, other_year), (season, other_season), (number, other_number)):
        if left is not None and right is not None and left != right:
            return False
    if subtitle and other_subtitle and subtitle != other_subtitle:
        return False
    if not title or title != other_title:
        return False
    if selected.id and selected.id == candidate.id:
        return True
    numbered_episode = season is not None and number is not None
    if numbered_episode and (season, number) == (other_season, other_number):
        # Without a common subtitle or series-year corroboration, different
        # productions with the same title could have the same episode number.
        return bool(subtitle and subtitle == other_subtitle) or (year is not None and year == other_year)
    # Require a release year and reject series or episode evidence on either listing.
    return (year is not None and year == other_year and not subtitle and not other_subtitle
            and 'series' not in (kind, other_kind)
            and all(x is None for x in (season, number, other_season, other_number)))


def _order(event: Event, now: int):
    # Live and future alternatives precede older rows. Keep same-slot
    # alternatives distinct by their full channel key, never by display number.
    current = event.start >= now or (event.end is not None and now < event.end)
    k = event.channel
    return (not current, event.start if current else -event.start,
            k.namespace, k.source_id, k.channel_id, event.id)


def other_times(selected: Event, events: Iterable[Event], *, now: int, limit: int = 24) -> OtherTimes:
    """Ordered alternative airings; consume once and keep only a bounded page.

    Supply accepted events before source, favourites, viewport or group filtering.
    Only this DVR namespace is consulted. Results are limited to the data passed
    in; the helper cannot imply coverage outside that accepted snapshot.
    """
    if type(now) is not int or type(limit) is not int or not 1 <= limit <= MAX_OTHER_TIMES:
        raise ValueError('invalid Other Times arguments')
    signature = _signature(selected)
    selected_key = _identity(selected)
    ordering, rows = [], []
    retained_keys = set()
    truncated = False
    for event in events:
        airing = _identity(event)
        if (event.channel.namespace != selected.channel.namespace or airing == selected_key
                or airing in retained_keys):
            continue
        if not _same_programme(selected, event, signature):
            continue
        key = _order(event, now)
        position = bisect_left(ordering, key)
        if len(rows) == limit:
            truncated = True
            if position == limit:
                continue
            ordering.pop()
            retained_keys.discard(_identity(rows.pop()))
        ordering.insert(position, key)
        rows.insert(position, event)
        retained_keys.add(airing)
    return OtherTimes(tuple(rows), truncated)
