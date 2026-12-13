"""Display-only Other Times evidence from a single bounded XMLTV response."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import re
from unicodedata import category, normalize
from xml.etree import ElementTree

from .models import Event

MAX_XML_BYTES = 8 * 1024 * 1024
MAX_PROGRAMMES = 25_000
MAX_RESULTS = 48
# Strip only Channels' exact inert external declaration at the document head.
# ElementTree never receives it, and all remaining declarations are refused.
_CHANNELS_PROLOG = re.compile(
    r'\A([ \t\r\n]*(?:<\?xml[ \t\r\n]+[^?<]*\?>[ \t\r\n]*)?)'
    r'<!DOCTYPE tv SYSTEM "xmltv\.dtd">(?=[ \t\r\n]*<tv(?:[ \t\r\n/>]))'
)
_TIME = re.compile(r'([0-9]{14})\s+(Z|UTC|[+-][0-9]{4})\Z')
_PROVIDER = re.compile(r'(MV|EP)([0-9]{8})[.]?([0-9]{4})\Z', re.I)
_YEAR = re.compile(r'([0-9]{4})(?:[0-9]{4})?\Z')
_NUMBER = re.compile(r'([0-9]{1,4})(?:/[0-9]{1,4})?\Z')
_UNKNOWN = object()


@dataclass(frozen=True)
class XmltvAiring:
    start: int
    end: int
    channel_label: str  # Sanitized, untrusted display text only.


@dataclass(frozen=True)
class XmltvOtherTimes:
    airings: tuple[XmltvAiring, ...]
    observed_range: tuple[int, int] | None
    requested_range: tuple[int, int] | None
    scanned_programmes: int
    programme_cap_reached: bool
    results_truncated: bool
    # Neither the requested interval nor observed endpoints prove feed coverage.


def _timestamp(value):
    match = _TIME.fullmatch(value.strip())
    if not match:
        return None
    digits, zone = match.groups()
    try:
        tz = timezone.utc
        if zone[0] in '+-':
            hours, minutes = int(zone[1:3]), int(zone[3:])
            if hours >= 24 or minutes >= 60:
                return None
            offset = timedelta(hours=hours, minutes=minutes)
            tz = timezone(offset if zone[0] == '+' else -offset)
        naive = datetime.strptime(digits, '%Y%m%d%H%M%S')
        dated = datetime(*naive.timetuple()[:6], tzinfo=tz)
        return calendar.timegm(dated.utctimetuple())
    except (ValueError, OverflowError):
        return None


def _text(value):
    return normalize('NFC', ' '.join(value.split())).casefold()


def _field(values):
    fields = set(values) - {None, ''}
    return next(iter(fields)) if len(fields) == 1 else _UNKNOWN if fields else None


def _year(value):
    match = _YEAR.fullmatch(value)
    if match and 1800 <= int(match[1]) <= 2199:
        return int(match[1])
    return None


def _provider(value):
    match = _PROVIDER.fullmatch(value.strip())
    return ''.join(match.groups()).upper() if match else None


def _xmltv_ns(value):
    parts = value.split('.')
    if not 2 <= len(parts) <= 3:
        return None, None
    season, episode = (_NUMBER.fullmatch(part.strip()) for part in parts[:2])
    return (int(season[1]) + 1 if season else None,
            int(episode[1]) + 1 if episode else None)


def _match(node, selected, title, subtitle, provider):
    titles = {_text(tag.text or '') for tag in node.findall('title')}
    if not title or title not in titles:
        return False
    other_subtitle = _field(_text(tag.text or '') for tag in node.findall('sub-title'))
    year = _field(_year((tag.text or '').strip()) for tag in node.findall('date'))
    provider_ids, seasons, episodes = [], [], []
    for tag in node.findall('episode-num'):
        system, value = tag.get('system', ''), tag.text or ''
        if system == 'dd_progid':
            provider_ids.append(_provider(value))
        elif system == 'xmltv_ns':
            other_season, other_episode = _xmltv_ns(value)
            seasons.append(other_season)
            episodes.append(other_episode)
    other_provider, season, episode = map(_field, (provider_ids, seasons, episodes))
    facts = selected.facts
    for left, right in ((subtitle, other_subtitle), (facts.release_year, year),
                        (facts.season, season), (facts.episode, episode), (provider, other_provider)):
        if right is _UNKNOWN or (left not in ('', None) and right is not None and left != right):
            return False
    known_provider = provider or other_provider
    if known_provider and known_provider.startswith('MV') and any(
        item is not None for item in (facts.season, facts.episode, season, episode)
    ):
        return False
    if provider and provider == other_provider:
        return True
    if (facts.season is not None and facts.episode is not None
            and (facts.season, facts.episode) == (season, episode)
            and not (known_provider or '').startswith('MV')):
        return bool(subtitle and subtitle == other_subtitle) or (
            facts.release_year is not None and facts.release_year == year
        )
    movie_category = any(
        _text(tag.text or '') in ('film', 'movie', 'movies') for tag in node.findall('category')
    )
    return ((movie_category or (known_provider or '').startswith('MV'))
            and not (known_provider or '').startswith('EP')
            and facts.release_year is not None and facts.release_year == year
            and not subtitle and other_subtitle is None
            and all(item is None for item in (facts.season, facts.episode, season, episode)))


def _channel_label(value):
    # Strip Kodi markup delimiters and controls including bidi overrides. Never
    # return channel IDs, icon URLs, file names, or XML links to UI callers.
    safe = ''.join(ch for ch in value[:512] if ch not in '[]' and not category(ch).startswith('C'))
    safe = ' '.join(safe.split()).strip()
    # Channels often put channel number first. Preserve useful TV-friendly text.
    return safe[:96] if safe and '://' not in safe else ''


def parse_other_times_xmltv(xml: bytes, selected: Event, *, now: int, limit: int = 24,
                           max_bytes: int = MAX_XML_BYTES,
                           max_programmes: int = MAX_PROGRAMMES,
                           requested_range: tuple[int, int] | None = None,
                           selected_xmltv_channel_id: str | None = None) -> XmltvOtherTimes:
    """Read bounded UTF-8 XMLTV. Raise ValueError for unsafe/malformed input.

    requested_range is caller-supplied provenance, not coverage. The optional
    channel ID must be independently mapped; otherwise same-time rows may overlap
    the original listing. Results never carry actionable channel identities.
    """
    if not (type(now) is int and type(max_bytes) is int and 1 <= max_bytes <= MAX_XML_BYTES
            and type(max_programmes) is int and 1 <= max_programmes <= MAX_PROGRAMMES
            and type(limit) is int and 1 <= limit <= MAX_RESULTS):
        raise ValueError('invalid XMLTV limits')
    if requested_range is not None and not (
        isinstance(requested_range, tuple) and len(requested_range) == 2
        and all(type(value) is int for value in requested_range)
        and requested_range[0] < requested_range[1]
    ):
        raise ValueError('invalid requested XMLTV range')
    if type(xml) is not bytes or not 0 < len(xml) <= max_bytes:
        raise ValueError('XMLTV document size outside limits')
    try:
        document = xml.decode('utf-8-sig')
    except UnicodeError:
        raise ValueError('XMLTV must be UTF-8') from None
    document = _CHANNELS_PROLOG.sub(r'\1', document, count=1)
    if '\x00' in document or re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', document, re.I):
        raise ValueError('XMLTV declarations not allowed')

    scanned, cap, depth = 0, False, 0
    first = last = None
    channels, candidates = {}, {}
    title, subtitle, provider = _text(selected.title), _text(selected.episode_title), _provider(selected.id)
    try:
        for event, node in ElementTree.iterparse(io.StringIO(document), events=('start', 'end')):
            if event == 'start':
                depth += 1
                if depth == 1:
                    root = node
                    if node.tag != 'tv':
                        raise ValueError('invalid XMLTV root')
                elif depth > 20:
                    raise ValueError('XMLTV nesting outside limits')
                continue
            if depth == 2:
                if node.tag == 'channel':
                    channel = node.get('id', '')
                    labels = tuple(
                        label for tag in node.findall('display-name')
                        if (label := _channel_label(tag.text or ''))
                    )
                    if 0 < len(channel) <= 256 and labels:
                        label = next((label for label in labels if not ''.join(c for c in label if c != '.').isdigit()),
                                     labels[0])
                        old_label = channels.get(channel, label)
                        channels[channel] = label if old_label == label else None
                elif node.tag == 'programme':
                    if scanned >= max_programmes:
                        cap = True
                    else:
                        scanned += 1
                        channel = node.get('channel', '')
                        start, end = (_timestamp(node.get(key, '')) for key in ('start', 'stop'))
                        if 0 < len(channel) <= 256 and start is not None and end is not None and start < end:
                            first = start if first is None else min(first, start)
                            last = end if last is None else max(last, end)
                            if (channel != selected_xmltv_channel_id or start != selected.start
                                ) and _match(node, selected, title, subtitle, provider):
                                key = channel, start
                                # Exact repeats deduplicate; contradictory end times discard the row.
                                previous = candidates.get(key, end)
                                candidates[key] = end if previous == end else None
                for i, child in enumerate(root):
                    if child is node:
                        del root[i]
                        break
            depth -= 1
    except ElementTree.ParseError:
        raise ValueError('malformed XMLTV document') from None

    def order(row):
        (channel, start), end = row
        current = end > now
        return not current, start if current else -start, channels.get(channel) or '', channel

    rows = sorted((row for row in candidates.items() if row[1] is not None), key=order)
    return XmltvOtherTimes(
        tuple(XmltvAiring(start, end, channels.get(channel) or 'Unknown channel')
              for (channel, start), end in rows[:limit]),
        (first, last) if first is not None else None, requested_range, scanned, cap,
        len(rows) > limit,
    )
