"""Fixed, bounded metadata GETs only. Never opens a media descriptor URL."""
import json
from time import monotonic
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener

from .metadata_http import _NoRedirect, _origin, _unique_object, _finite_float, _reject_constant
from .newbuild_compatibility import supported_build
from .playback_descriptors import (PlaybackError, PlaybackDescriptor, LibraryRecording, LiveProviderScope,
    component, require, media_url, recording_episode, require_recording_file, resume_position, live_url, live_label)


_ROUTE_UNSUPPORTED = object()


class _MetadataBudget(PlaybackError):
    """A reading budget ended the attempt, not a parsed contradiction."""


def _json_preflight(text):
    """Conservative lexical budgets BEFORE DOM allocation, not a JSON decoder.

    Strings (including object keys), container starts and scalar tokens each
    consume a token. Only escapes/quotes and structural delimiters are classified;
    stdlib JSON remains the syntax, duplicate-key and numeric/type authority.
    State is constant space; an enormous string does not consume extra tokens.
    """
    quoted = escaped = atom = False
    depth = tokens = 0
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char.isspace() or char in ',:]}':
            atom = False
            if char in ']}':
                depth -= 1
                require(depth >= 0)
            continue
        if char == '"':
            quoted, atom = True, False
            tokens += 1
        elif char in '[{':
            depth += 1
            require(depth <= 32)
            tokens += 1
            atom = False
        elif not atom:
            tokens += 1
            atom = True
        if tokens > 100000:
            raise _MetadataBudget()


def _validate_json(value):
    """O(depth) iterator frames, never a worklist proportional to child count."""
    frames = [iter((value,))]
    count = 0
    while frames:
        try:
            node = next(frames[-1])
        except StopIteration:
            frames.pop()
            continue
        count += 1
        require(count <= 100000 and len(frames)-1 <= 32)
        if type(node) is dict:
            frames.append(iter(node.values()))
        elif type(node) is list:
            frames.append(iter(node))


class PlaybackMetadataClient:
    def __init__(self, config, cancelled=lambda: False, *, opener=None, clock=monotonic):
        self.config = config
        self.origin = _origin(config.origin)
        self.cancelled = cancelled
        self.clock = clock
        self.deadline = clock() + 25
        self.remaining = 8
        self.opener = opener if opener is not None else build_opener(ProxyHandler({}), _NoRedirect())

    def check(self):
        if self.cancelled():
            raise PlaybackError('cancelled')
        if self.clock() >= self.deadline:
            raise PlaybackError('timeout')

    def _get(self, path, *, playlist=False, optional_route=False):
        self.check()
        require(self.remaining > 0)
        self.remaining -= 1
        response = None
        cap = 2 * 1024 * 1024 if playlist else 4 * 1024 * 1024
        request_deadline = min(self.deadline, self.clock() + 5)
        try:
            response = self.opener.open(Request(self.origin + path, method='GET', headers={
                'Accept': 'audio/x-mpegurl, application/vnd.apple.mpegurl, text/plain' if playlist else 'application/json',
                'Accept-Encoding': 'identity'}), timeout=min(5, self.deadline-self.clock()))
            require(response.status == 200)
            require(all(v.strip().lower() == 'identity' for v in response.headers.get_all('Content-Encoding', [])))
            types = response.headers.get_all('Content-Type', [])
            mime = types[0].split(';', 1)[0].strip().lower() if len(types) == 1 else ''
            require(mime in ({'audio/x-mpegurl', 'application/x-mpegurl', 'application/vnd.apple.mpegurl',
                             'audio/mpegurl', 'text/plain'} if playlist else {'application/json'}))
            chunks, size = [], 0
            while True:
                self.check()
                if self.clock() >= request_deadline:
                    raise PlaybackError('timeout')
                chunk = response.read1(min(65536, cap + 1 - size))
                size += len(chunk)
                if size > cap:
                    raise _MetadataBudget()
                if not chunk:
                    break
                chunks.append(chunk)
            self.check()
            if self.clock() >= request_deadline:
                raise PlaybackError('timeout')
            wire = b''.join(chunks)
            if playlist:
                return wire
            text = wire.decode('utf-8')
            _json_preflight(text)
            self.check()
            value = json.loads(text, object_pairs_hook=_unique_object,
                               parse_float=_finite_float, parse_constant=_reject_constant)
            _validate_json(value)
            self.check()
            if self.clock() >= request_deadline:
                raise PlaybackError('timeout')
            return value
        except HTTPError as exc:
            if optional_route and exc.code in (404, 405, 501):
                exc.close()
                return _ROUTE_UNSUPPORTED
            code = 'file_missing' if exc.code == 404 and path.startswith('/dvr/files/') else 'network_error'
            exc.close()
            raise PlaybackError(code) from None
        except PlaybackError:
            raise
        except Exception:
            raise PlaybackError('network_error') from None
        finally:
            if response is not None:
                response.close()

    def status(self):
        value = self._get('/status')
        if type(value) is not dict or not supported_build(value.get('version')):
            raise PlaybackError('unsupported_build')
        return value['version']

    def _scoped_recording(self, selected, file):
        """Obtain fresh per-recording proof without depending on catalog size."""
        require_recording_file(selected, file)
        airing = file.get('Airing')
        require(type(airing) is dict and type(selected.progress_program) is str
                and bool(selected.progress_program.strip())
                and airing.get('ProgramID') == selected.progress_program)
        show = file.get('GroupID') or airing.get('SeriesID')
        categories = airing.get('Categories')
        movie = type(categories) is list and 'Movie' in categories
        rid = component(selected.file_id)
        if not movie and type(show) is str and show.strip():
            # This endpoint, unlike single episode retrieval, documents its
            # source filter. A scoped negative or contradictory result is final.
            group = self._get('/api/v1/shows/' + component(show) + '/episodes?source=recordings',
                              optional_route=True)
            if group is not _ROUTE_UNSUPPORTED:
                episode = recording_episode(selected, file, group)
                require(episode.get('show_id', show) == show
                        and episode.get('program_id') == selected.progress_program)
                return episode
        # Detail routes may omit source; exact ID or thumbnail URL alone would
        # still include imports. No redirect, no untrusted URL handoff.
        for kind in ('episodes', 'movies'):
            candidate = self._get('/api/v1/' + kind + '/' + rid, optional_route=True)
            if candidate is _ROUTE_UNSUPPORTED:
                continue
            episode = recording_episode(selected, file, [candidate])
            require(episode.get('program_id') == selected.progress_program)
            if episode.get('source') == 'recordings':
                return episode
            break  # recognized detail without a provenance field
        if movie:
            movies = self._get('/api/v1/movies?source=recordings', optional_route=True)
            if movies is not _ROUTE_UNSUPPORTED:
                episode = recording_episode(selected, file, movies)
                require(episode.get('program_id') == selected.progress_program)
                return episode
        return None

    def prepare(self, selection, attempt, *, include_recording_path=False):
        require(selection.identity.namespace == self.config.namespace)
        require(type(selection.resume) is bool and type(selection.partial) is bool
                and (not selection.partial or selection.kind == 'recording' and not selection.resume))
        version = self.status()
        require(selection.expected_build is None or selection.expected_build == version)
        start_offset = 0
        resolved_label = None
        live_scope = None
        recording_path = None
        if selection.kind == 'recording':
            require(type(selection.identity) is LibraryRecording)
            file = self._get('/dvr/files/' + component(selection.identity.file_id) + '?raw=false')
            episode = self._scoped_recording(selection.identity, file) if selection.partial else None
            if episode is None:
                try:
                    public = self._get('/api/v1/episodes?source=recordings')
                except _MetadataBudget:
                    # Complete browsing does not imply that the legacy whole
                    # collection fits inside the separate playback reader.
                    if selection.partial or selection.resume:
                        raise
                    episode = self._scoped_recording(selection.identity, file)
                    if episode is None:
                        raise
                else:
                    episode = recording_episode(selection.identity, file, public)
                    if selection.partial:
                        require(episode.get('program_id') == selection.identity.progress_program)
            url = media_url(self.origin, '/dvr/files/' + component(selection.identity.file_id) + '/hls')
            if selection.resume:
                start_offset = resume_position(episode, file, selection.identity)
            if include_recording_path is True and type(file.get('Path')) is str:
                recording_path = file['Path']
            mime, pinned = 'application/vnd.apple.mpegurl', False
        else:
            require(selection.kind == 'live' and not selection.resume)
            channels = self._get('/api/v1/channels')
            devices = self._get('/devices')
            playlist = self._get('/devices/ANY/channels.m3u?format=ts&codec=copy', playlist=True)
            # DVR activity is global, not a per-channel availability decision.
            # Kodi makes a single confirmed handoff. Channels arbitrates tuning.
            url, pinned = live_url(self.origin, selection.identity, channels, devices, playlist)
            resolved_label = live_label(selection.identity, channels)
            # live_url allows exactly this source or ANY, with no other device aliases.
            live_scope = LiveProviderScope(version, selection.identity.source_id if pinned else 'ANY')
            mime = 'video/mp2t'
        require(self.status() == version)
        self.check()
        qualified = (LibraryRecording(self.config.namespace, 'dvr', selection.identity.file_id)
                     if type(selection.identity) is LibraryRecording else None)
        return PlaybackDescriptor(selection, url, mime, attempt, self.clock(), source_pinned=pinned,
                                  recording=qualified, resolved_label=resolved_label, live_scope=live_scope,
                                  start_from_beginning=start_offset == 0, start_offset=start_offset,
                                  recording_path=recording_path)
