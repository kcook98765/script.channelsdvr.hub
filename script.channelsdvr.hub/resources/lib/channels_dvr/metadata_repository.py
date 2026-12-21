"""Bounded read-only composition for a worker's plain-data boundary (no GUI).

The requested guide horizon is not universal server coverage. Offset scans are
not atomic snapshots: even a complete stable-total scan cannot prove consistency
under concurrent server changes, and partial data must not replace a full cache.
Identity verification belongs to load_metadata; standalone collectors require an
already verified client. Sort/order and the raw request budget belong to client.
"""

from __future__ import annotations

import time
from typing import Protocol, TypeVar

from dataclasses import replace
from .python_compat import dataclass, field
from . import metadata_models as dto
from .metadata_http import MetadataError
from .metadata_models import MetadataBatch
from .models import Channel, ChannelKey, Event, Job, Recording
from .playback_descriptors import PlaybackError, component, episode_progress, rows
from .normalization import DataState
from .newbuild_compatibility import parse_build
from .artwork import ArtBuilder, ArtInventory
from .guide_job_flags import Flags, NO_FLAGS, observations
from .guide_delivery import GuideDelivery
from .recordings_older import MAX_VISIBLE, SLICE_PAGES
from .guide_limits import COMPACT_SLOTS, DAY_SLOTS, DAY_EVENT_LIMIT, SLOT, guide_batches, valid_slots
from .guide_sync_report import FOREGROUND_RESULTS, GuideAttempt

T = TypeVar("T")
_SUCCESS = (DataState.READY, DataState.EMPTY)
_SCAN_WARNING = "offset_scan_not_snapshot_consistent"
# Four Guide calls, status, channel inventory, Jobs and optional saved positions
# fit alongside this ceiling in the existing 24-request read-only transport.
RECORDING_PAGE_CAP = 16
RECORDING_SCAN_SECONDS = 3.0
_MALFORMED_CODES = frozenset({
    "content_type", "content_encoding", "malformed_json", "response_too_large",
})
# Fixed diagnostic vocabulary and a soft stop for scheduling after row damage.
GUIDE_WINDOW_FIELDS = ("rows", "visible_with_rows", "events", "invalid_rows",
                       "invalid_airings", "unjoined", "result")
GUIDE_WINDOW_COUNTS = tuple(tuple(f"window_{index}_{field}" for field in GUIDE_WINDOW_FIELDS)
                            for index in range(1, COMPACT_SLOTS + 1))
_GUIDE_REJECTION_FIELDS = (
    "row_shape", "channel_shape", "channel_device_id", "channel_id",
    "channel_number", "channel_name", "channel_station", "row_airings",
    "invalid_row_identity_unknown", "invalid_row_identity_joined", "invalid_row_identity_unmatched",
    "airing_shape", "airing_program_id", "airing_title", "airing_time", "airing_duration",
    "airing_summary", "airing_full_summary", "airing_metadata",
)
GUIDE_WINDOW_REJECTIONS = tuple(tuple(f"window_{index}_{field}" for field in _GUIDE_REJECTION_FIELDS)
                                for index in range(1, COMPACT_SLOTS + 1))
GUIDE_WINDOW_RESULTS = ("ready", "empty", "row_rejected", "envelope_rejected",
                        "read_failed", "response_oversized", "conflict", "time_budget", "not_attempted")
(_WINDOW_READY, _WINDOW_EMPTY, _WINDOW_ROW_REJECTED, _WINDOW_ENVELOPE_REJECTED,
 _WINDOW_READ_FAILED, _WINDOW_OVERSIZED, _WINDOW_CONFLICT, _WINDOW_TIME_BUDGET,
 _WINDOW_NOT_ATTEMPTED) = range(len(GUIDE_WINDOW_RESULTS))
GUIDE_COMPLETE_RESULTS = frozenset((_WINDOW_READY, _WINDOW_EMPTY))
GUIDE_PREVIEW_RESULTS = GUIDE_COMPLETE_RESULTS | {_WINDOW_ROW_REJECTED, _WINDOW_TIME_BUDGET}
_GUIDE_CONTINUE_SECONDS = 5.0


class MetadataClient(Protocol):
    """Only closed reads; transport origins are deliberately absent."""

    @property
    def namespace(self) -> str: ...

    def verify_status(self) -> object: ...
    def public_channels(self) -> object: ...
    def guide_window(self, time_s: int, duration: int = 1800) -> object: ...
    def files_page(self, limit: int = 100, offset: int = 0) -> object: ...
    def scheduled_jobs(self) -> object: ...
    def recording_episodes(self) -> object: ...


@dataclass(frozen=True)
class DevelopmentSnapshot:
    namespace: str
    version: str
    fetched_at: int
    horizon: tuple[int, int]
    channels: MetadataBatch[Channel]
    events: MetadataBatch[Event]
    recordings: MetadataBatch[Recording]
    jobs: MetadataBatch[Job]
    artwork: ArtInventory = field(default_factory=ArtInventory, compare=False, repr=False, kw_only=True)
    # Keep source presence for DVR-hidden rows without exposing the rows in Guide.
    channel_source_ids: tuple[str, ...] | None = field(default=None, repr=False, kw_only=True)
    guide_job_flags: Flags = field(default_factory=lambda: NO_FLAGS, repr=False, kw_only=True)
    guide_delivery: tuple[GuideDelivery, ...] = field(default=(), repr=False, kw_only=True)


def _limits(page_size: int, max_pages: int) -> None:
    if (type(page_size) is not int or not 1 <= page_size <= 100
            or type(max_pages) is not int or not 1 <= max_pages <= RECORDING_PAGE_CAP):
        raise MetadataError("invalid_argument")


def _warnings(target: list[str], codes: tuple[str, ...]) -> None:
    for code in codes:
        if code not in target:
            target.append(code)


def _failure(error: MetadataError) -> tuple[DataState, str]:
    # Never retain exception messages, URLs, HTTP bodies or arbitrary error codes.
    if error.code == "unsupported":
        return DataState.UNSUPPORTED, "metadata_unsupported"
    if error.code in _MALFORMED_CODES:
        return DataState.MALFORMED, "metadata_malformed"
    return DataState.OUTAGE, "metadata_outage"


def _batch(items: tuple[T, ...], state: DataState, warnings: list[str],
           counts: dict[str, int]) -> MetadataBatch[T]:
    return MetadataBatch(items, state, tuple(warnings), tuple(counts.items()))


def collect_recordings(client: MetadataClient, *, page_size: int = 100,
                       max_pages: int = 4, art: ArtBuilder | None = None,
                       progress=lambda *args: None) -> MetadataBatch[Recording]:
    """Scan at most 1600 raw rows; advance offsets by raw, not deduplicated, rows.

    pages counts attempted reads, total is the first valid reported total, and
    complete is 1 only for a fully traversed READY/EMPTY chain. It is not atomic.
    """
    _limits(page_size, max_pages)
    counts = dict(pages=0, raw_rows=0, unique=0, total=0, complete=0,
                  duplicates=0, conflicts=0, invalid_rows=0)
    warnings = [_SCAN_WARNING]
    records: dict[tuple[str, str, str], Recording] = {}
    rejected: set[str] = set()
    total: int | None = None
    offset = 0
    state = DataState.PARTIAL
    # A slow file endpoint must not delay publication of Guide/Jobs for whole
    # chains of per-request timeouts. Stop scheduling new requests after this
    # soft deadline; an in-flight request is governed by transport timeout.
    deadline = time.monotonic() + RECORDING_SCAN_SECONDS
    for index in range(max_pages):
        # A large catalogue uses fixed windows, not an ever-growing prefix.
        if total is not None and total > MAX_VISIBLE and index >= SLICE_PAGES:
            warnings.append("files_page_limit")
            break
        if index and time.monotonic() >= deadline:
            warnings.append("files_time_limit")
            break
        counts["pages"] += 1
        try:
            payload = client.files_page(limit=page_size, offset=offset)
        except MetadataError as error:
            state, warning = _failure(error)
            warnings.append(warning)
            if records:
                state = DataState.PARTIAL
            break
        # Enforce the raw envelope and limit BEFORE normalization/deduplication.
        rows = payload.get("items") if isinstance(payload, dict) else None
        reported = payload.get("total") if isinstance(payload, dict) else None
        if isinstance(rows, list):
            counts["raw_rows"] += len(rows)
        if (not isinstance(rows, list) or len(rows) > page_size
                or type(reported) is not int or reported < 0):
            warnings.append("invalid_files_page")
            state = DataState.PARTIAL if records else DataState.MALFORMED
            break
        page = dto.files_page(payload, client.namespace, art=art)
        _warnings(warnings, page.warnings)
        counts["invalid_rows"] += dict(page.counts).get("invalid_rows", 0)
        # An all-conflict page can be malformed while still identifying prior
        # rows that no longer have a trustworthy identity.
        page_rejected = getattr(page, 'rejected_ids', ())
        rejected.update(page_rejected)
        for identity in page_rejected:
            records.pop((client.namespace, 'unknown', identity), None)
        if page.state == DataState.MALFORMED:
            state = DataState.PARTIAL if records else DataState.MALFORMED
            break
        changed = total is not None and total != reported
        if total is None:
            total = reported
            counts["total"] = total
        added = 0
        for item in page.items:
            if item.id in rejected:
                continue
            key = (item.namespace, item.provenance, item.id)
            if key in records:
                counts["duplicates"] += 1
                old = records[key]
                if old != item or old.facts != item.facts:
                    counts["conflicts"] += 1
                    _warnings(warnings, ("conflicting_file",))
                    rejected.add(item.id)
                    del records[key]
            else:
                records[key] = item
                added += 1
        counts["duplicates"] += dict(page.counts).get("duplicates", 0)
        counts["conflicts"] += dict(page.counts).get("conflicts", 0)
        if changed:
            warnings.append("files_total_changed")
            break
        if page.state not in _SUCCESS:
            state = (DataState.PARTIAL if records else DataState.MALFORMED)
            break
        if counts["conflicts"]:
            break
        if rows and not added:
            warnings.append("files_no_progress")
            break
        offset += len(rows)
        progress('sync_recordings_count', len(records))
        if offset > total:
            warnings.append("files_total_mismatch")
            break
        if offset == total:
            if len(records) != total:
                warnings.append("files_total_mismatch")
                break
            counts["complete"] = 1
            state = DataState.READY if records else DataState.EMPTY
            break
        if not rows:
            warnings.append("files_early_empty")
            break
    else:
        warnings.append("files_page_limit")
    counts["unique"] = len(records)
    return _batch(tuple(records.values()), state, warnings, counts)


def _join_progress(client: MetadataClient, batch: MetadataBatch[Recording]) -> MetadataBatch[Recording]:
    # Independent optional feed. Never downgrade or replace the normal library.
    if batch.state not in _SUCCESS or not any(r.progress_program for r in batch.items):
        return batch
    try:
        episodes = rows(client.recording_episodes())
    except (MetadataError, PlaybackError):
        return replace(batch, warnings=(*batch.warnings, 'recording_progress_unavailable'))
    wanted = {r.id for r in batch.items if r.progress_program and r.namespace == client.namespace}
    selected = {}
    incomplete = False
    for entry in episodes:
        identity = entry.get('id')
        if type(identity) is not str or not identity.strip():
            incomplete = True
        elif identity in wanted:
            # Even byte-identical duplicates do not prove a unique recording.
            selected[identity] = entry if identity not in selected else None
    result = []
    for record in batch.items:
        if record.progress_program and record.namespace == client.namespace and record.id in selected:
            episode = selected[record.id]
            try:
                if (episode is None or episode.get('source', 'recordings') != 'recordings'
                        or episode.get('program_id') != record.progress_program):
                    raise PlaybackError('resume_unavailable')
                component(record.id)
                position = episode_progress(episode, record.duration)
            except PlaybackError:
                incomplete = True
            else:
                record = replace(record, continue_position=position)
        result.append(record)
    warnings = (*batch.warnings, 'recording_progress_incomplete') if incomplete else batch.warnings
    return replace(batch, items=tuple(result), warnings=warnings)


def _guide(client: MetadataClient, all_channels: MetadataBatch[Channel],
           visible: MetadataBatch[Channel], time_s: int,
            windows: int, art: ArtBuilder | None = None,
           progress=lambda *args: None, *, delivery: list[GuideDelivery] | None = None,
           attempts: list[GuideAttempt] | None = None) -> MetadataBatch[Event]:
    starts, duration = guide_batches(time_s, windows)
    counts = dict(requested_windows=len(starts), completed_windows=0, delivered_windows=0, rows=0,
                  events=0, visible_filtered=0, duplicates=0, conflicts=0)
    warnings: list[str] = []
    if all_channels.state not in _SUCCESS:
        return _batch((), all_channels.state, ["guide_channels_unavailable"], counts)
    counts.update(lineup_entries=len(all_channels.items), visible_lineup_entries=len(visible.items),
                  visible_with_rows=0, visible_with_accepted_airings=0, visible_with_suppressed_airings=0)
    if all_channels.quarantined:
        warnings.append("guide_channels_quarantined")
    if not visible.items:
        return _batch((), DataState.EMPTY, [*warnings, "guide_no_visible_channels"], counts)
    counts.update((fields[-1], _WINDOW_NOT_ATTEMPTED) for fields in GUIDE_WINDOW_COUNTS[:len(starts)])
    visible_keys = {c.key for c in visible.items}
    delivered: set[ChannelKey] = set()
    accepted: set[ChannelKey] = set()
    suppressed: set[ChannelKey] = set()
    events: dict[tuple[ChannelKey, str, int], Event] = {}

    def finish(state):
        if attempts is not None:
            for attempt, fields in zip(attempts, GUIDE_WINDOW_COUNTS):
                if not attempt.result:
                    attempt.result = FOREGROUND_RESULTS[GUIDE_WINDOW_RESULTS[counts[fields[-1]]]]
        counts.update(events=len(events), visible_with_rows=len(delivered),
                      visible_with_accepted_airings=len(accepted), visible_with_suppressed_airings=len(suppressed),
                      incomplete_windows=len(starts) - counts["completed_windows"],
                      display_only_events=sum(not event.action_qualified for event in events.values()))
        if counts["delivered_windows"]:
            counts["visible_without_rows"] = len(visible_keys) - len(delivered)
        return _batch(tuple(events.values()), state, warnings, counts)

    state = DataState.EMPTY
    partial = False
    compact = duration == SLOT
    deadline = time.monotonic() + _GUIDE_CONTINUE_SECONDS
    progress('sync_guide_count', 0, len(starts))
    lookup = dto.GuideChannelLookup.from_channels(
        all_channels.items, client.namespace, all_channels.quarantined)
    if attempts is not None:
        attempts.extend(GuideAttempt() for _ in starts)
    for index, start in enumerate(starts):
        fields = GUIDE_WINDOW_COUNTS[index]
        if compact and partial and time.monotonic() >= deadline:
            warnings.append("guide_time_limit")
            for skipped in GUIDE_WINDOW_COUNTS[index:len(starts)]:
                counts[skipped[-1]] = _WINDOW_TIME_BUDGET
            break
        attempt = attempts[index] if attempts is not None else None
        try:
            payload = (attempt.read(client, start, duration) if attempt is not None else
                       client.guide_window(start, duration=duration))
        except MetadataError as error:
            if attempt is not None:
                attempt.failed_read(error)
            counts[fields[-1]] = (_WINDOW_OVERSIZED if error.code == "response_too_large" else
                                  _WINDOW_ENVELOPE_REJECTED if error.code in _MALFORMED_CODES else
                                  _WINDOW_READ_FAILED)
            state, warning = ((DataState.OUTAGE, "guide_response_oversized")
                              if error.code == "response_too_large" else _failure(error))
            _warnings(warnings, (warning,))
            if events or partial:
                state = DataState.PARTIAL
            break
        coverage = dto.GuideWindowCoverage()
        page = (attempt.normalize(lookup, payload, start, duration, art, coverage) if attempt is not None else
                lookup.display_window(payload, start, duration=duration, art=art, coverage=coverage))
        present = coverage.delivered & visible_keys
        if not isinstance(payload, list):
            counts[fields[-1]] = _WINDOW_ENVELOPE_REJECTED
            _warnings(warnings, page.warnings)
            state = DataState.PARTIAL if events or partial else page.state
            break
        counts["delivered_windows"] += 1
        delivered.update(present)
        del payload
        _warnings(warnings, page.warnings)
        for key, value in page.counts:
            # Keep normalizer row observations, including station setup gaps;
            # summed window counts do not represent unique channel coverage.
            target = "rows" if key == "raw_rows" else key
            counts[target] = counts.get(target, 0) + value
        visible_events = 0
        window_conflict = False
        for event in page.items:
            if event.channel not in visible_keys:
                counts["visible_filtered"] += 1
                continue
            visible_events += 1
            identity = (event.channel, event.id, event.start)
            if identity in events:
                counts["duplicates"] += 1
                merged = dto.merge_guide_duplicate(events[identity], event)
                if merged is None:
                    counts["conflicts"] += 1
                    _warnings(warnings, ("conflicting_event",))
                    window_conflict = True
                    coverage.suppressed.add(event.channel)
                else:
                    events[identity] = merged
            else:
                if windows == DAY_SLOTS and len(events) == DAY_EVENT_LIMIT:
                    warnings.append("guide_day_limit")
                    if attempt is not None:
                        attempt.result = FOREGROUND_RESULTS['listing_limit']
                    return finish(DataState.PARTIAL)
                events[identity] = event
                accepted.add(event.channel)
        suppressed.update(coverage.suppressed & visible_keys)
        row_rejected = page.state not in _SUCCESS
        page_counts = dict(page.counts)
        outcome = (_WINDOW_CONFLICT if window_conflict or page_counts["conflicts"] else
                   _WINDOW_ROW_REJECTED if row_rejected else
                   _WINDOW_EMPTY if page.state == DataState.EMPTY else _WINDOW_READY)
        if delivery is not None:
            delivery.append(GuideDelivery.from_rows(
                start, duration, coverage, visible_keys, page=page.items,
                clean=(outcome in GUIDE_COMPLETE_RESULTS and not coverage.suppressed
                       and not all_channels.quarantined and not page_counts.get('quarantined_guide_rows'))))
        counts.update(zip(fields, (page_counts["raw_rows"], len(present), visible_events,
                                   page_counts["invalid_rows"], page_counts["invalid_airings"],
                                   page_counts["unjoined"], outcome)))
        if attempt is not None:
            attempt.visible_listings = visible_events
        counts.update((output, page_counts[reason])
                      for output, reason in zip(GUIDE_WINDOW_REJECTIONS[index], _GUIDE_REJECTION_FIELDS)
                      if reason in page_counts)
        if row_rejected and not compact:
            # Legacy day reads retain their original stop condition.
            state = DataState.PARTIAL if events else page.state
            break
        partial |= row_rejected or window_conflict
        if outcome in GUIDE_COMPLETE_RESULTS:
            counts["completed_windows"] += 1
        progress('sync_guide_count', counts['completed_windows'], len(starts))
        state = DataState.PARTIAL if partial else DataState.READY if events else DataState.EMPTY
    return finish(state)


def load_metadata(client: MetadataClient, *, time_s: int, guide_windows: int = 1,
                  page_size: int = 100, max_pages: int = RECORDING_PAGE_CAP,
                  progress=lambda *args: None, guide_attempts: list[GuideAttempt] | None = None) -> DevelopmentSnapshot:
    """Explicit status first, then independent bounded resources, without retries.

    Guide and jobs run before up to 16 recording pages. At most 24 reads
    include identity, inventory and optional progress. Smaller libraries stop at their total.
    No implicit device/source browsing, cache replacement or GUI binding occurs.
    """
    _limits(page_size, max_pages)
    if (type(time_s) is not int or time_s < 0 or type(guide_windows) is not int
            or not valid_slots(guide_windows)):
        raise MetadataError("invalid_argument")
    progress('live_loading')
    status = client.verify_status()  # MetadataError must propagate unchanged.
    if (not isinstance(status, dict) or status.get("identity_verified") is not True
            or not isinstance(status.get("version"), str) or not status["version"]):
        raise MetadataError("identity_mismatch")
    version = status["version"]
    art = ArtBuilder()
    try:
        payload = client.public_channels()
    except MetadataError as error:
        state, warning = _failure(error)
        all_channels: MetadataBatch[Channel] = MetadataBatch((), state, (warning,))
        channels = all_channels
    else:
        all_channels = dto.public_channels(payload, client.namespace, include_hidden=True,
                                           quarantine_conflicts=True)
        channels = dto.public_channels(payload, client.namespace, art=art, quarantine_conflicts=True)
    delivery: list[GuideDelivery] = []
    events = _guide(client, all_channels, channels, time_s, guide_windows, art, progress,
                    delivery=delivery, attempts=guide_attempts)
    flags = NO_FLAGS
    try:
        raw_jobs = client.scheduled_jobs()
        jobs = dto.scheduled_jobs(raw_jobs, client.namespace, art=art)
    except MetadataError as error:
        state, warning = _failure(error)
        jobs = MetadataBatch((), state, (warning,))
    else:
        # Public job flags use channel numbers rather than full keys. Removed
        # ambiguous entries must not lend a false unique-number proof.
        if not all_channels.quarantined:
            flags = observations(raw_jobs, all_channels, jobs)
    progress('sync_recordings')
    recordings = collect_recordings(client, page_size=page_size, max_pages=max_pages, art=art, progress=progress)
    recordings = _join_progress(client, recordings)
    return DevelopmentSnapshot(client.namespace, version, int(time.time()),
                               (time_s, time_s + guide_windows * 1800),
                               channels, events, recordings, jobs, artwork=art.freeze(),
                               channel_source_ids=tuple(dict.fromkeys(c.key.source_id for c in all_channels.items)),
                               guide_job_flags=flags, guide_delivery=tuple(delivery))


# Summary is an allowlisted diagnostic projection, even for constructed snapshots.
_SAFE_WARNINGS = frozenset({
    _SCAN_WARNING, "metadata_unsupported", "metadata_malformed", "metadata_outage",
    "invalid_files_page", "files_total_changed", "files_no_progress",
    "files_early_empty", "files_page_limit", "files_time_limit", "guide_channels_unavailable",
    "guide_no_visible_channels", "guide_day_limit", "guide_channels_quarantined",
    "guide_response_oversized", "guide_time_limit",
    "invalid_channels_shape", "missing_channel_name", "conflicting_channel",
    "invalid_channel", "invalid_guide_window", "invalid_guide_shape",
    "invalid_guide_row", "unknown_guide_channel", "guide_station_missing",
    "guide_station_unqualified",
    "missing_program_id", "unknown_guide_duration", "invalid_guide_airing",
    "conflicting_event", "invalid_files_shape", "files_total_mismatch",
    "invalid_file", "unknown_file_duration", "fractional_duration_unknown",
    "unknown_file_watched", "unknown_file_resume", "conflicting_file",
    "recording_progress_unavailable", "recording_progress_incomplete",
    "invalid_jobs_shape", "invalid_job", "unknown_job_channel_join",
    "unknown_job_padding", "conflicting_job",
})
_SAFE_COUNTS = frozenset("""
    pages raw_rows unique total complete duplicates conflicts invalid_rows
    requested_windows completed_windows delivered_windows incomplete_windows rows events visible_filtered accepted
    lineup_entries visible_lineup_entries visible_with_rows visible_without_rows
    visible_with_accepted_airings visible_with_suppressed_airings display_only_events
    channels hidden filtered missing_names joined_rows rows_with_airings
    quarantined_channels quarantined_guide_rows
    airings_seen unknown_duration missing_program_id unjoined invalid_airings
    station_missing_rows station_unqualified_rows unqualified_airings recordings fractional_duration
    unknown_watched unknown_resume jobs unknown_channel_join unknown_padding
""".split()).union(key for window in (*GUIDE_WINDOW_COUNTS, *GUIDE_WINDOW_REJECTIONS) for key in window)


def safe_snapshot_summary(snapshot: DevelopmentSnapshot) -> dict[str, object]:
    """Safe version, requested UTC seconds and resource diagnostics; no model data."""
    version = snapshot.version if parse_build(snapshot.version) is not None else 'unavailable'
    resources: dict[str, object] = {}
    for name, batch in (("channels", snapshot.channels), ("events", snapshot.events),
                        ("recordings", snapshot.recordings), ("jobs", snapshot.jobs)):
        resources[name] = {
            "state": batch.state.value,
            "item_count": len(batch.items),
            "counts": {k: v for k, v in batch.counts
                       if k in _SAFE_COUNTS and type(v) is int},
            "warnings": [w for w in batch.warnings if w in _SAFE_WARNINGS],
        }
    return {"version": version, "fetched_at": snapshot.fetched_at,
            "requested_horizon": snapshot.horizon, "resources": resources}
