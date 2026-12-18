"""Read-only match preparation for selected series and local Pass drafts."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Event as Signal, Lock, Thread
import time

from . import metadata_models as dto
from .live_loader import DevelopmentConfig
from .metadata_http import MetadataError
from .models import Event
from .normalization import DataState
from .pass_http import ChannelsPassClient, condition_digest, series_text
from .pass_browser import PreviewMatch, PreviewSnapshot, display_text, prepare_snapshot


class PreviewError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code if code in {"selection_changed", "schema_unqualified", "series_unsupported", "closed"} else "schema_unqualified"
        super().__init__(self.code)


def selected_series(channels_payload, guide_payload, namespace: str, selected: Event) -> str:
    """Fresh qualified full-key join including title/end/description; never infer IDs."""
    if type(selected) is not Event or not selected.action_qualified or selected.channel.namespace != namespace:
        raise PreviewError("selection_changed")
    all_channels = dto.public_channels(channels_payload, namespace, include_hidden=True)
    channels = dto.public_channels(channels_payload, namespace)
    events = dto.guide_window(guide_payload, all_channels.items, namespace, selected.start,
                              require_station=True)
    if (all_channels.state not in (DataState.READY, DataState.EMPTY)
            or channels.state not in (DataState.READY, DataState.EMPTY)
            or events.state not in (DataState.READY, DataState.EMPTY)):
        raise PreviewError("schema_unqualified")
    # Validate every known row first; visibility limits selection, not schema scope.
    visible_keys = {c.key for c in channels.items}
    matches = [e for e in events.items if e.channel in visible_keys and (e.channel, e.id, e.start) ==
               (selected.channel, selected.id, selected.start)]
    if len(matches) != 1 or matches[0] != selected:
        raise PreviewError("selection_changed")
    candidates = [a for row in guide_payload
                  if (row["Channel"].get("DeviceID"), row["Channel"].get("ChannelID")) ==
                  (selected.channel.source_id, selected.channel.channel_id)
                  for a in row["Airings"]
                  if (a.get("ProgramID"), a.get("Time")) == (selected.id, selected.start)]
    if len(candidates) != 1:
        raise PreviewError("schema_unqualified")
    try:
        return series_text(candidates[0].get("SeriesID"))
    except MetadataError:
        raise PreviewError("series_unsupported") from None


def _text(value, limit=256):
    if (type(value) is not str or not value.strip() or len(value) > limit
            or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise PreviewError("schema_unqualified")
    return value


def preview_count(payload: object, series_id: str) -> int:
    """All-or-error count of this bounded response, not a future-coverage promise."""
    series_text(series_id)
    if type(payload) is not list or len(payload) > 1000:
        raise PreviewError("schema_unqualified")
    for row in payload:
        if type(row) is not dict:
            raise PreviewError("schema_unqualified")
        _text(row.get("ProgramID"))
        _text(row.get("Title"), 4096)
        start, duration = row.get("Time"), row.get("Duration")
        if (type(start) is not int or not 0 <= start <= 4102444800
                or type(duration) is not int or not 1 <= duration <= 604800):
            raise PreviewError("schema_unqualified")
        if "SeriesID" in row and series_text(row["SeriesID"]) != series_id:
            raise PreviewError("schema_unqualified")
        channels = row.get("Channels")
        if "Channels" in row:
            if type(channels) is not list or not 1 <= len(channels) <= 256:
                raise PreviewError("schema_unqualified")
            for channel in channels:
                _text(channel)
            if "Channel" in row and row["Channel"] != "":
                _text(row["Channel"])
        else:
            _text(row.get("Channel"))
    return len(payload)


def preview_matches(payload: object, series_id: str, *, observed_at: int, strings=None, time_display=None) -> PreviewSnapshot:
    from .ui_text import FALLBACK
    display_strings = FALLBACK if strings is None else strings
    """Preserve the exact core validator; publish only after every row passes."""
    preview_count(payload, series_id)
    assert isinstance(payload, list)  # Narrow only after the unchanged exact-type validator.
    if type(observed_at) is not int or observed_at < 0:
        raise PreviewError("schema_unqualified")
    matches = []
    def number(value):
        return value if type(value) is int and 0 <= value <= 1000000 else None
    for index, row in enumerate(payload):
        matches.append(PreviewMatch(
            index, row["ProgramID"], row["Title"], display_text(row.get("EpisodeTitle"), 1024, display_strings),
            number(row.get("SeasonNumber")), number(row.get("EpisodeNumber")),
            row["Time"], row["Time"] + row["Duration"], row["Duration"],
            tuple(row.get("Channels", ())), row.get("Channel") or None,
            display_text(row.get("FullSummary"), 16384, display_strings) or display_text(row.get("Summary"), 16384, display_strings)))
    return prepare_snapshot(tuple(matches), observed_at, display_strings,
                            **({'stamp': time_display.stamp} if time_display else {}))


def _client(config):
    return ChannelsPassClient(config.origin, namespace=config.namespace,
                              expected_version=config.expected_version, request_budget=4)


_DRAFT_ROW_LIMIT = 24
_DRAFT_CHANNEL_LIMIT = 16


def _draft_airing(row):
    if type(row) is not dict:
        raise PreviewError("schema_unqualified")
    title = _text(row.get("Title"), 4096)
    start, duration = row.get("Time"), row.get("Duration")
    if (type(start) is not int or not 0 <= start <= 4102444800
            or duration is not None and (type(duration) is not int or not 1 <= duration <= 604800)):
        raise PreviewError("schema_unqualified")
    listed, single = row.get("Channels"), row.get("Channel")
    channels = []
    if listed is not None:
        if type(listed) is not list or len(listed) > 256:
            raise PreviewError("schema_unqualified")
        channels = [_text(channel) for channel in listed]
    if single not in (None, ""):
        single = _text(single)
        if single not in channels:
            channels.append(single)
    original_date = row.get("OriginalDate")
    if original_date not in (None, ""):
        _text(original_date, 64)
    return start, start + duration if duration is not None else None, title, original_date, channels


def _draft_preview_result(payload, observed_at, strings, stamp):
    """Display only DVR observations and qualify missing details and display caps."""
    from .ui_text import text

    if type(payload) is not list or len(payload) > 1000:
        raise PreviewError("schema_unqualified")
    airings = sorted((_draft_airing(row) for row in payload), key=lambda airing: airing[0])
    shown = airings[:_DRAFT_ROW_LIMIT]
    incomplete = len(shown) < len(airings)
    unavailable = text(strings, 'unavailable')
    rows, items = [], []
    for start, end, title, original_date, channels in shown:
        visible_channels = [display_text(ch, 256, strings) for ch in channels[:_DRAFT_CHANNEL_LIMIT]]
        incomplete |= end is None or not visible_channels or not all(visible_channels) or len(channels) > _DRAFT_CHANNEL_LIMIT
        dates = stamp(start) if end is None else f'{stamp(start)} – {stamp(end)}'
        station = ', '.join(ch or unavailable for ch in visible_channels)
        title = display_text(title, 160, strings) or unavailable
        rows.append(text(strings, 'pass_draft_preview_row', title=title,
                         dates=dates, channels=station or unavailable))
        items.append((title, dates + '  ·  ' + (station or unavailable)))
        date = display_text(original_date, 64, strings)
        if date:
            rows.append(text(strings, 'pass_draft_preview_original', date=date))
        rows.append('')
    count = (text(strings, 'pass_draft_preview_count', shown=len(shown), total=len(airings))
             if airings else text(strings, 'pass_draft_preview_empty'))
    lines = [count,
             text(strings, 'response_read', time=stamp(observed_at)), text(strings, 'pass_draft_preview_notice')]
    if incomplete:
        lines.append(text(strings, 'pass_draft_preview_incomplete'))
    return '\n'.join(lines), tuple(items), '\n'.join((*lines, '', *rows)).rstrip()


def draft_preview_text(payload, observed_at, strings, stamp):
    return _draft_preview_result(payload, observed_at, strings, stamp)[2]


class DraftPreviewRun:
    """Status then a separately authorized match; no GUI state is read on the worker."""
    def __init__(self, config, draft, strings, time_display):
        self.stop, self.done = Signal(), Signal()
        self.status_verified, self.match_permitted = Signal(), Signal()
        self.body = None
        self.summary, self.items = '', ()
        self.failure = 'pass_draft_preview_error'
        display_strings = dict(strings)

        def read():
            try:
                if self.stop.is_set():
                    return
                client = ChannelsPassClient(config.origin, namespace=config.namespace,
                                            expected_version=config.expected_version, request_budget=2)
                client.verify_status()
                self.status_verified.set()
                # Only the GUI owner can authorize use of the verified source.
                # A cancelled/stale editor exits without sending draft criteria.
                while not self.stop.is_set():
                    if self.match_permitted.wait(.05):
                        break
                if self.stop.is_set():
                    return
                payload = client.preview_draft(draft)
                if not self.stop.is_set():
                    self.summary, self.items, self.body = _draft_preview_result(
                        payload, int(time.time()), display_strings, time_display.stamp)
            except MetadataError as error:
                if error.code == 'response_timeout':
                    self.failure = 'pass_draft_preview_timeout'
                elif error.code == 'response_too_large':
                    self.failure = 'pass_draft_preview_size'
            except Exception:
                pass  # The owner only displays fixed messages, never provider errors or URLs.
            finally:
                self.done.set()

        self.thread = Thread(target=read, name='channels-draft-preview', daemon=True)


@dataclass(frozen=True)
class PreviewResult:
    generation: int
    event: Event = field(repr=False)
    server_binding: str = field(repr=False)
    condition_sha256: str = field(repr=False)
    count: int | None = None
    error: str | None = None
    snapshot: PreviewSnapshot | None = field(default=None, repr=False)


class PassPreviewWorker:
    """One explicit request per instance; close signals, never joins or does I/O."""
    def __init__(self, config: DevelopmentConfig, selected: Event, generation: int,
                 *, client_factory=_client, strings=None, time_display=None) -> None:
        from types import MappingProxyType
        from .ui_text import FALLBACK
        self._strings = MappingProxyType(dict(FALLBACK if strings is None else strings))
        self._time_display = time_display
        self.config, self.selected, self.generation = config, selected, generation
        self._factory = client_factory
        self._closed = Signal()
        self._lock = Lock()
        self._thread: Thread | None = None
        self._result: PreviewResult | None = None

    def start(self) -> None:
        if self._thread is not None or self._closed.is_set():
            return
        self._thread = Thread(target=self._run, name="channels-pass-preview", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        with self._lock:
            self._result = None

    def poll(self) -> PreviewResult | None:
        with self._lock:
            result, self._result = self._result, None
            return None if self._closed.is_set() else result

    def _check(self) -> None:
        if self._closed.is_set():
            raise PreviewError("closed")

    def _run(self) -> None:
        binding = digest = ""
        count, error = None, None
        snapshot = None
        try:
            self._check()
            client = self._factory(self.config)
            binding = client.server_binding_sha256
            client.verify_status()
            self._check()
            channels = client.public_channels()
            self._check()
            guide = client.guide_window(self.selected.start)
            self._check()
            series = selected_series(channels, guide, self.config.namespace, self.selected)
            digest = condition_digest(series)
            self._check()
            payload = client.preview(series)
            self._check()
            observed_at = int(time.time())
            snapshot = preview_matches(payload, series, observed_at=observed_at, strings=self._strings, time_display=self._time_display)
            count = len(snapshot.matches)
            self._check()
        except (MetadataError, PreviewError) as failure:
            error = failure.code
        except Exception:
            error = "schema_unqualified"
        with self._lock:
            if not self._closed.is_set():
                self._result = PreviewResult(self.generation, self.selected, binding, digest,
                                             count if error is None else None, error,
                                             snapshot if error is None else None)
