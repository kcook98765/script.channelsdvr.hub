"""Pure playback metadata joins. No I/O, media probes, sessions or Kodi imports.

The bounded M3U reader/path classification is refactored from the offline
tools/playback_descriptors.py. No research-only origin/IP or artwork policy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from urllib.parse import quote, unquote, urljoin, urlsplit

from .metadata_http import _origin
from .models import ChannelKey, Recording
from .newbuild_compatibility import supported_build
from .pass_browser import display_text


LIVE_PLAYLIST_BYTES = 4 * 1024 * 1024
LIVE_STAGES = frozenset(('status', 'channels', 'devices', 'playlist', 'status_recheck'))
DEFAULT_LIVE_FORMAT = 'ts'
DEFAULT_HLS_PLAYER = 'adaptive'
HLS_PLAYERS = (DEFAULT_HLS_PLAYER, 'standard')


@dataclass(frozen=True)
class LiveStreamFormat:
    path: tuple[str, ...]
    mime: str
    label: str


LIVE_STREAM_FORMATS = {
    'ts': LiveStreamFormat(('stream.mpg',), 'video/mp2t', 'live_format_ts'),
    'hls': LiveStreamFormat(('hls', 'master.m3u8'), 'application/vnd.apple.mpegurl', 'live_format_hls'),
}


_PLAYLIST_NEWLINE = re.compile(r'\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]')
_PLAYBACK_CODES = frozenset((
    'metadata_rejected', 'file_missing', 'cancelled', 'timeout', 'network_error',
    'unsupported_build', 'resume_unavailable', 'live_http', 'live_transport',
    'live_representation', 'live_json', 'live_shape', 'live_limit',
    'live_playlist_invalid', 'live_identity_missing', 'live_identity_conflict',
    'live_route_missing', 'live_route_ambiguous',
))


class PlaybackError(Exception):
    """Closed diagnostic fields. No URLs, response text or exception details."""
    def __init__(self, code='metadata_rejected', stage=None, *, http_status=None):
        self.code = code if type(code) is str and code in _PLAYBACK_CODES else 'metadata_rejected'
        self.stage = stage if type(stage) is str and stage in LIVE_STAGES else None
        self.http_status = (http_status if self.code == 'live_http' and self.stage is not None
                            and type(http_status) is int and 100 <= http_status <= 599 else None)
        super().__init__(self.code)


def require(condition, code='metadata_rejected', stage=None):
    if not condition:
        raise PlaybackError(code, stage)


def component(value):
    require(type(value) is str and 0 < len(value) <= 512 and bool(value.strip())
            and value not in ('.', '..') and not any(
                ord(c) < 32 or ord(c) == 127 or c in '/?#\\|;%' for c in value))
    try:
        return quote(value, safe='', encoding='utf-8', errors='strict')
    except UnicodeError:
        raise PlaybackError() from None


@dataclass(frozen=True)
class LibraryRecording:
    namespace: str
    provenance: str
    file_id: str
    progress_program: str | None = field(default=None, repr=False)

    @classmethod
    def selected(cls, record: Recording):
        require(type(record) is Recording and record.provenance in ('dvr', 'unknown'))
        component(record.id)
        return cls(record.namespace, record.provenance, record.id, record.progress_program)


@dataclass(frozen=True)
class PlaybackSelection:
    kind: str
    identity: ChannelKey | LibraryRecording
    source_generation: int
    title: str = field(compare=False)
    resume: bool = False
    partial: bool = False
    expected_build: str | None = None
    require_source: bool = False
    live_format: str = DEFAULT_LIVE_FORMAT
    live_timeshift: bool = False
    live_hls_start_oldest: bool = False
    live_hls_player: str = DEFAULT_HLS_PLAYER
    expected_live_number: str | None = None
    expected_live_group: frozenset[ChannelKey] | None = None

    @property
    def uses_adaptive(self) -> bool:
        return self.kind == 'live' and self.live_format == 'hls' and self.live_hls_player == DEFAULT_HLS_PLAYER


@dataclass(frozen=True)
class LiveProviderScope:
    """Bookended build and advertised source from an exact live metadata join."""
    build: str
    advertised_source: str

    def matches(self, key: ChannelKey, pinned: bool) -> bool:
        if (type(key) is not ChannelKey or type(pinned) is not bool
                or not supported_build(self.build) or type(self.advertised_source) is not str):
            return False
        if pinned:
            return self.advertised_source != 'ANY' and self.advertised_source == key.source_id
        return self.advertised_source == 'ANY'


@dataclass(frozen=True)
class PlaybackDescriptor:
    selection: PlaybackSelection
    url: str = field(repr=False)
    mime: str
    attempt: str
    prepared_at: float
    source_pinned: bool = False
    transport: str = 'native_http'
    availability: str = 'UNKNOWN'
    start_from_beginning: bool = True
    resume_sync: bool = False
    start_offset: int = 0
    art: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    recording: LibraryRecording | None = None
    resolved_label: str | None = field(default=None, repr=False)
    live_scope: LiveProviderScope | None = field(default=None, repr=False)
    recording_path: str | None = field(default=None, repr=False)


def rows(value, limit=10000):
    require(type(value) is list and len(value) <= limit and all(type(r) is dict for r in value))
    return value


def path_segments(path):
    require(type(path) is str and len(path) <= 8192 and path.startswith('/') and '//' not in path)
    result = []
    for segment in path.split('/')[1:]:
        require(re.search(r'%(?![0-9a-fA-F]{2})', segment) is None)
        try:
            decoded = unquote(segment, encoding='utf-8', errors='strict')
            component(decoded)
        except (ValueError, UnicodeError):
            raise PlaybackError() from None
        result.append(decoded)
    return tuple(result)


def media_url(origin, value):
    """Same configured origin, without headers, credentials or path normalization."""
    try:
        require(type(value) is str and 0 < len(value) <= 8192 and not value.startswith('//'))
        require(not any(ord(c) <= 32 or ord(c) == 127 or c in '|\\' for c in value))
        require(re.search(r'%(?![0-9a-fA-F]{2})', value) is None)
        decoded = unquote(value, encoding='utf-8', errors='strict')
        require(not any(ord(c) < 32 or ord(c) == 127 or c in '|\\' for c in decoded))
        path_segments(urlsplit(value).path)  # BEFORE urljoin removes dot segments
        parsed = urlsplit(urljoin(origin + '/', value))
        require(parsed.scheme + '://' + parsed.netloc == _origin(origin)
                and parsed.username is None and parsed.password is None and not parsed.fragment
                and '#' not in value)
        path_segments(parsed.path)
        return parsed.geturl()
    except Exception:
        raise PlaybackError() from None


def _playlist_lines(text):
    """The same separators as str.splitlines(), with no list before the line cap."""
    start = 0
    for separator in _PLAYLIST_NEWLINE.finditer(text):
        yield text[start:separator.start()]
        start = separator.end()
    if start < len(text):
        yield text[start:]


def m3u(body, *, check=lambda: None):
    """Validate the whole export while yielding one entry at a time."""
    require(type(body) is bytes, 'live_playlist_invalid', 'playlist')
    require(len(body) <= LIVE_PLAYLIST_BYTES, 'live_limit', 'playlist')
    try:
        lines = _playlist_lines(body.decode('utf-8-sig'))
    except UnicodeError:
        raise PlaybackError('live_playlist_invalid', 'playlist') from None
    require(next(lines, None) == '#EXTM3U', 'live_playlist_invalid', 'playlist')
    check()
    pending = None
    entries = 0
    for index, line in enumerate(lines, 2):
        require(index <= 30000, 'live_limit', 'playlist')
        if index % 128 == 0:
            check()
        require(len(line) <= 16384, 'live_limit', 'playlist')
        if not line:
            continue
        require(not any(ord(c) < 32 for c in line), 'live_playlist_invalid', 'playlist')
        if line.startswith('#EXTINF:'):
            require(pending is None, 'live_playlist_invalid', 'playlist')
            match = re.fullmatch(r'#EXTINF:-?[0-9]+((?:\s+[A-Za-z0-9-]+="[^"\r\n]*")*)\s*,.*', line)
            require(match is not None, 'live_playlist_invalid', 'playlist')
            assert match is not None
            pending = {}
            for key, value in re.findall(r'([A-Za-z0-9-]+)="([^"\r\n]*)"', match[1]):
                require(key not in pending, 'live_playlist_invalid', 'playlist')
                pending[key] = value
        elif line.startswith('#'):
            require(not line.startswith(('#KODIPROP', '#EXTVLCOPT', '#EXT-X-')),
                    'live_playlist_invalid', 'playlist')
        else:
            require(pending is not None, 'live_playlist_invalid', 'playlist')
            require(entries < 10000, 'live_limit', 'playlist')
            entries += 1
            yield pending, line
            pending = None
    require(pending is None, 'live_playlist_invalid', 'playlist')


def require_recording_file(selected, file):
    require(type(selected) is LibraryRecording and selected.provenance in ('dvr', 'unknown'))
    rid = selected.file_id
    component(rid)
    require(type(file) is dict and type(file.get('ID')) is str and file['ID'] == rid)
    require(file.get('Completed') is True and file.get('Processed') is True)
    require(_positive_duration(file.get('Duration')))
    require(all(k not in file or file[k] is False for k in ('Corrupt', 'Failed', 'Deleted', 'Recording')))


def recording_episode(selected, file, public_recordings):
    """Validate an exact fresh join from a trusted recordings-only route.

    Internal files and path/thumbnail heuristics cannot establish provenance.
    The caller must enforce a documented source filter or explicit source.
    """
    require_recording_file(selected, file)
    matches = [r for r in rows(public_recordings) if r.get('id') == selected.file_id]
    require(len(matches) == 1)
    public = matches[0]
    require('source' not in public or public['source'] == 'recordings')
    if 'program_id' in public:
        require(type(file.get('Airing')) is dict and type(public['program_id']) is str
                and bool(public['program_id']) and file['Airing'].get('ProgramID') == public['program_id'])
    return public


def recording_url(origin, selected, file, public_recordings):
    recording_episode(selected, file, public_recordings)
    return media_url(origin, '/dvr/files/' + component(selected.file_id) + '/hls')


def _positive_duration(value):
    try:
        return type(value) in (int, float) and value > 0 and math.isfinite(value)
    except OverflowError:
        return False


def episode_progress(public, file_duration):
    """Return a usable offset or a confirmed absence; reject unknown progress."""
    watched = public.get('watched')
    if watched is True:
        return None
    offset, duration = public.get('playback_time'), public.get('duration')
    if (watched is not False or type(offset) is not int or not _positive_duration(duration)
            or not _positive_duration(file_duration) or not 0 <= offset < min(duration, file_duration)):
        raise PlaybackError('resume_unavailable')
    return offset or None


def resume_position(public, file, selected):
    programme = public.get('program_id')
    # recording_episode has already checked agreement with the freshly read file
    # whenever a programme is supplied. Resume also requires that evidence to exist.
    if (type(programme) is not str or not programme.strip()
            or selected.progress_program is not None and programme != selected.progress_program):
        raise PlaybackError('resume_unavailable')
    offset = episode_progress(public, file.get('Duration'))
    if offset is None:
        raise PlaybackError('resume_unavailable')
    return offset


def _live_rows(value, limit, stage):
    require(type(value) is list, 'live_shape', stage)
    require(len(value) <= limit, 'live_limit', stage)
    require(all(type(entry) is dict for entry in value), 'live_shape', stage)
    return value


def _unique_live_match(entries, predicate, stage):
    match = None
    for entry in entries:
        if predicate(entry):
            require(match is None, 'live_identity_conflict', stage)
            match = entry
    require(match is not None, 'live_identity_missing', stage)
    return match


@dataclass(frozen=True)
class LiveChannelEvidence:
    key: ChannelKey
    number: str
    catalog: list = field(repr=False)
    inventories: list = field(repr=False)
    number_alias: bool
    number_only: bool
    duplicate_id: bool
    number_needs_source: bool


def live_channel_evidence(key, channels, devices):
    """Bind a catalog key to one fresh entry in its source's inventory."""
    require(type(key) is ChannelKey, 'live_identity_missing', 'channels')
    try:
        component(key.source_id)
        component(key.channel_id)
    except PlaybackError:
        raise PlaybackError('live_identity_conflict', 'channels') from None
    catalog = _live_rows(channels, 10000, 'channels')
    public = _unique_live_match(catalog,
        lambda r: r.get('id') == key.channel_id and r.get('source_id') == key.source_id, 'channels')
    number = public.get('number')
    require(type(number) is str and bool(number.strip()), 'live_identity_conflict', 'channels')
    route_ids = (key.channel_id, number)
    usable_catalog = []
    for entry in catalog:
        entry_id = entry.get('id')
        try:
            component(entry_id)
            component(entry.get('source_id'))
        except PlaybackError:
            # Catalog identity strings can be unusable in URLs. Exclude such a
            # row only when both identifiers rule out a collision with the
            # selected backend ID and its possible GuideNumber route.
            entry_number = entry.get('number')
            if (type(entry_id) is not str or not entry_id.strip() or entry_id in route_ids
                    or type(entry_number) is not str or not entry_number.strip() or entry_number in route_ids):
                raise PlaybackError('live_identity_conflict', 'channels') from None
            continue
        usable_catalog.append(entry)
    catalog = usable_catalog
    inventories = _live_rows(devices, 256, 'devices')
    source = _unique_live_match(inventories, lambda r: r.get('DeviceID') == key.source_id, 'devices')
    source_channels = _live_rows(source.get('Channels'), 10000, 'devices')
    device_channel = _unique_live_match(source_channels,
        lambda c: c.get('ID') == key.channel_id or c.get('GuideNumber') == number, 'devices')
    require('GuideNumber' not in device_channel or device_channel['GuideNumber'] == number,
            'live_identity_conflict', 'devices')
    number_only = 'ID' not in device_channel
    if not number_only:
        require(device_channel['ID'] == key.channel_id, 'live_identity_conflict', 'devices')
    else:
        require(key.channel_id == number and device_channel.get('GuideNumber') == number
                and sum(c.get('number') == number and c['source_id'] == key.source_id for c in catalog) == 1,
                'live_identity_conflict', 'devices')
    # Custom M3U entries can advertise the exact GuideNumber instead of the
    # internal ChannelID in both playlist attributes and the native route.
    # This is a second explicit identity proof, not a fallback for mismatches.
    number_alias = (key.source_id.startswith('M3U-') and number != key.channel_id
                    and re.fullmatch(r'[0-9]{1,8}(?:[.][0-9]{1,4})?', number) is not None
                    and device_channel.get('ID') == key.channel_id
                    and device_channel.get('GuideNumber') == number
                    and sum(c.get('GuideNumber') == number or c.get('ID') == number
                            for c in source_channels) == 1)
    duplicate_id = sum(c['id'] == key.channel_id for c in catalog) > 1
    number_needs_source = number_only and sum(c.get('number') == number for c in catalog) > 1
    return LiveChannelEvidence(key, number, catalog, inventories, number_alias, number_only,
                               duplicate_id, number_needs_source)


def live_url(origin, key, channels, devices, playlist, *, check=lambda: None):
    """Resolve a playlist with no verified source scope for its request."""
    evidence = live_channel_evidence(key, channels, devices)
    return live_playlist_url(origin, evidence, playlist, check=check)


def live_playlist_url(origin, evidence, playlist, *, scoped=False, stream_format=DEFAULT_LIVE_FORMAT,
                      check=lambda: None):
    key, number = evidence.key, evidence.number
    require(type(stream_format) is str and stream_format in LIVE_STREAM_FORMATS)
    stream = LIVE_STREAM_FORMATS[stream_format]
    require(stream_format != 'hls' or scoped, 'live_route_missing', 'playlist')
    require(scoped or not evidence.number_needs_source, 'live_identity_conflict', 'devices')
    require(not scoped or key.source_id != 'ANY', 'live_identity_conflict', 'channels')

    accepted = None
    unambiguous_alias = None
    route_ids = (key.channel_id, number) if evidence.number_alias else (key.channel_id,)
    sources = (key.source_id,) if scoped else (key.source_id, 'ANY')
    allowed_options = ('codec=copy', 'format=' + stream_format)
    for attrs, value in m3u(playlist, check=check):
        advertised_id = attrs.get('channel-id') in route_ids
        try:
            raw = urlsplit(value)
            parts = path_segments(raw.path)
        except (PlaybackError, ValueError):
            require(not scoped and not advertised_id, 'live_route_missing', 'playlist')
            continue
        path = tuple(raw.path.split('/')[1:])
        channel_route = path[0:3:2] == ('devices', 'channels') and path[4:] == stream.path
        selected_route = len(parts) >= 4 and parts[0:3:2] == ('devices', 'channels') and parts[3] in route_ids
        if not (scoped or advertised_id or selected_route):
            continue
        # The export request specifies original video. Older exports can omit
        # either query parameter on their advertised links.
        _, separator, query = value.partition('?')
        options = query.split('&', 2) if separator else []
        require(channel_route and parts[1] in sources
                and (not raw.scheme or raw.netloc)
                and len(options) == len(set(options))
                and all(option in allowed_options for option in options),
                'live_route_missing', 'playlist')
        try:
            url = media_url(origin, value)
        except PlaybackError:
            raise PlaybackError('live_route_missing', 'playlist') from None
        route_id = parts[3]
        if route_id == key.channel_id:
            # tvg-id is an external guide ID, not a backend-channel authority.
            require('channel-id' not in attrs or attrs['channel-id'] == key.channel_id,
                    'live_identity_conflict', 'playlist')
            require('tvg-chno' not in attrs or attrs['tvg-chno'] == number,
                    'live_identity_conflict', 'playlist')
            if scoped and evidence.number_only:
                require(attrs.get('tvg-chno') == number, 'live_identity_conflict', 'playlist')
        elif evidence.number_alias and route_id == number:
            require(attrs.get('channel-id') == number and attrs.get('tvg-chno') == number,
                    'live_identity_conflict', 'playlist')
            if parts[1] == 'ANY':
                # An ambiguous unscoped alias is not evidence against an
                # otherwise exact source-scoped route in the same playlist.
                if unambiguous_alias is None:
                    unambiguous_alias = (
                        sum(c.get('number') == number or c['id'] == number for c in evidence.catalog) == 1
                        and sum(c.get('GuideNumber') == number or c.get('ID') == number
                                for d in evidence.inventories
                                for c in _live_rows(d.get('Channels'), 10000, 'devices')) == 1)
                if not unambiguous_alias:
                    continue
        else:
            require(not advertised_id and (not scoped or attrs.get('tvg-chno') != number),
                    'live_identity_conflict', 'playlist')
            continue
        if parts[1] == 'ANY':
            require(not evidence.duplicate_id, 'live_route_ambiguous', 'playlist')
        require(accepted is None, 'live_route_ambiguous', 'playlist')
        accepted = (url, parts[1] != 'ANY')
    require(accepted is not None,
            'live_route_ambiguous' if unambiguous_alias is False else 'live_route_missing', 'playlist')
    return accepted


def live_label(key, channels):
    """Fresh station display only; never selected EPG title or tune identity."""
    matches = [r for r in rows(channels) if r.get('id') == key.channel_id and r.get('source_id') == key.source_id]
    require(len(matches) == 1, 'live_identity_conflict', 'channels')
    def label(value):
        if type(value) is not str:
            return None
        # Escape invalid Unicode units for the SDK without altering provider data.
        safe = ''.join(f'\\u{ord(c):04X}' if 0xD800 <= ord(c) <= 0xDFFF else c for c in value[:512])
        return display_text(safe, 512)
    number = label(matches[0].get('number'))
    require(number is not None, 'live_identity_conflict', 'channels')
    name = label(matches[0].get('name'))
    return display_text(number + (' ' + name if name and name != number else ''), 512)
