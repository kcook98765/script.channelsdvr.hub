"""Pure, route-specific public metadata adapters; no transport or cache writes.

Contracts target build 2026.08.07.0346. Populated files/jobs remain synthetic
contracts, not live qualification. Epoch values are seconds, without unit guessing.
Warnings and count keys are static codes; input values only enter model fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import math
from typing import Generic, TypeVar, cast

from .models import AiringFacts, Channel, ChannelKey, Event, Job, PassAiringFacts, Recording, recording_duration
from .normalization import DataState
from .source_labels import clean_source_name
from .guide_catalog_sources import infer, logo_hint
from .artwork import ArtBuilder, channel_key, event_key, recording_key, job_key
from .guide_limits import valid_duration
from .artwork_refs import cache_poster_reference

T = TypeVar("T")


@dataclass(frozen=True)
class MetadataBatch(Generic[T]):
    items: tuple[T, ...]
    state: DataState
    warnings: tuple[str, ...] = ()
    counts: tuple[tuple[str, int], ...] = ()
    # Internal full-key exclusions; never emitted in diagnostics.
    quarantined: frozenset[ChannelKey] = frozenset()


@dataclass(frozen=True)
class _RecordingPage(MetadataBatch[Recording]):
    # Private identity evidence for the recording collector; never diagnostics.
    rejected_ids: frozenset[str] = field(default_factory=frozenset, compare=False, repr=False)


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("invalid_object")
    return cast("dict[str, object]", value)


def _text(value: object, *, required: bool = False) -> str:
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError("invalid_text")
    return value


def _integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("invalid_integer")
    return value


def _optional_integer(value: object) -> int | None:
    return None if value is None else _integer(value)


def _optional_text(value: object) -> str | None:
    return None if value is None else _text(value)


def _boolean(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("invalid_boolean")
    return value


def _warn(warnings: list[str], code: str) -> None:
    if code not in warnings:
        warnings.append(code)


def _batch(items: list[T], counts: dict[str, int], warnings: list[str],
           *, partial: bool = False, malformed: bool = False) -> MetadataBatch[T]:
    state = (DataState.MALFORMED if malformed else DataState.PARTIAL if partial
             else DataState.READY if items else DataState.EMPTY)
    return MetadataBatch(tuple(items), state, tuple(warnings), tuple(counts.items()))


def public_channels(payload: object, namespace: str, *,
                    include_hidden: bool = False, art: ArtBuilder | None = None,
                    quarantine_conflicts: bool = False) -> MetadataBatch[Channel]:
    """Validate atomically, deduplicate full keys, then apply visibility locally."""
    counts = dict(raw_rows=0, accepted=0, channels=0, hidden=0, filtered=0,
                  duplicates=0, conflicts=0, invalid_rows=0, missing_names=0)
    warnings: list[str] = []
    channels: dict[ChannelKey, Channel] = {}
    logos: dict[ChannelKey, str] = {}
    labels: dict[ChannelKey, set[str]] = {}
    stations: dict[ChannelKey, str | None] = {}
    excluded: set[ChannelKey] = set()
    art_values: dict[ChannelKey, object] = {}
    if (not isinstance(payload, list) or not isinstance(namespace, str)
            or not namespace.strip() or type(include_hidden) is not bool
            or type(quarantine_conflicts) is not bool):
        return _batch([], counts, ["invalid_channels_shape"], malformed=True)
    counts["raw_rows"] = len(payload)
    for value in payload:
        try:
            row = _object(value)
            key = ChannelKey(namespace, _text(row.get("source_id"), required=True),
                             _text(row.get("id"), required=True))
            number = _text(row.get("number"), required=True)
            name = _text(row.get("name", ""))
            hidden = _boolean(row.get("hidden", False))
            favorite = _boolean(row.get("favorited", False))
            station = _text(row["station_id"]) if "station_id" in row else None
            if not name:
                name = number
                counts["missing_names"] += 1
                _warn(warnings, "missing_channel_name")
            groups: tuple[str, ...] = ("Hidden" if hidden else "Visible",)
            if favorite:
                groups += ("Favorites",)
            if station is not None:
                groups += ("Guide station present" if station else "Guide station missing",)
            else:
                groups += ("Guide station unqualified",)
            channel = Channel(key, number, name, groups)
        except ValueError:
            counts["invalid_rows"] += 1
            continue
        # Gather presentation evidence separately, even for identity duplicates.
        # Hidden or conflicting channel records must not supply a label.
        if ((include_hidden or not hidden) and channels.get(key, channel) == channel
                and stations.get(key, station) == station):
            label = clean_source_name(row.get("source_name"), key.source_id)
            if label:
                names = labels.setdefault(key, set())
                if len(names) < 2:
                    names.add(label)
        if not include_hidden:
            logo = logo_hint(row.get('logo_url'))
            if key not in channels:
                logos[key] = logo
            elif logos.get(key) != logo:
                logos[key] = ''  # Conflicting duplicate metadata is not evidence.
        if key in channels:
            counts["duplicates"] += 1
            if channels[key] != channel or stations[key] != station:
                excluded.add(key)
                counts["conflicts"] += 1
                _warn(warnings, "conflicting_channel")
            continue
        channels[key] = channel
        stations[key] = station
        if art is not None:
            art_values[key] = row.get('logo_url')
    if counts["invalid_rows"]:
        _warn(warnings, "invalid_channel")
        return _batch([], counts, warnings, malformed=True)
    if quarantine_conflicts and excluded:
        # Scope the Guide to positively identified channels. Strict action
        # readers keep their default global PARTIAL behavior.
        for key in excluded:
            channels.pop(key)
            logos.pop(key, None)
            labels.pop(key, None)
            art_values.pop(key, None)
        counts["quarantined_channels"] = len(excluded)
        _warn(warnings, "guide_channels_quarantined")
    source_names: dict[tuple[str, str], set[str]] = {}
    for key, candidates in labels.items():
        names = source_names.setdefault((key.namespace, key.source_id), set())
        if len(names) < 2:
            names.update(candidates)
    if art is not None:
        for key, value in art_values.items():
            art.add(channel_key(key), value)
    counts["accepted"] = len(channels)
    counts["hidden"] = sum("Hidden" in c.groups for c in channels.values())
    items = [c for c in channels.values() if include_hidden or "Hidden" not in c.groups]
    hints = infer(channels.values(), logos) if logos and (quarantine_conflicts or not excluded) else {}
    for index, channel in enumerate(items):
        names = source_names.get((channel.key.namespace, channel.key.source_id), ())
        if len(names) == 1 or channel.key in hints:
            items[index] = replace(channel, source_name=next(iter(names)) if len(names) == 1 else '',
                                   inferred_source_id=hints.get(channel.key, ''))
    counts["channels"] = len(items)
    counts["filtered"] = counts["accepted"] - len(items)
    batch = _batch(items, counts, warnings, partial=bool(excluded and not quarantine_conflicts))
    return replace(batch, quarantined=frozenset(excluded)) if quarantine_conflicts and excluded else batch


def _guide_display_text(value: object, limit: int) -> str:
    # Optional display-only fields never change guide coverage/admission.
    if type(value) is not str or len(value) > limit:
        return ''
    try:
        return _text(value).strip()
    except ValueError:
        return ''


def _guide_quality(value: object) -> float | None:
    # Preserve the provider's score without inventing a denominator.
    if type(value) in (int, float) and 0 < value <= 100 and math.isfinite(value):
        return float(value)
    return None


def _display_number(value, low, high):
    return value if type(value) is int and low <= value <= high else None


def _display_list(value, limit):
    if type(value) is not list:
        return ()
    output = {}
    for item in value[:24]:
        name = _guide_display_text(item, 80)
        if name and name.isprintable():
            output.setdefault(name.casefold(), name)
            if len(output) >= limit:
                break
    return tuple(output.values())


def _airing_kind(airing):
    categories = _display_list(airing.get('Categories'), 24)
    if 'Movie' in categories:
        return 'movie'
    season = _display_number(airing.get('SeasonNumber'), 0, 999)
    episode = _display_number(airing.get('EpisodeNumber'), 1, 9999)
    series_id = _guide_display_text(airing.get('SeriesID'), 256)
    if ('Series' in categories or (season is not None and episode is not None)
            or (series_id and (episode is not None or _guide_display_text(airing.get('EpisodeTitle'), 160)))):
        return 'series'
    return None


def _airing_facts(airing, *, description=False, pass_match=PassAiringFacts()):
    return AiringFacts(
        kind=_airing_kind(airing),
        release_year=_display_number(airing.get('ReleaseYear'), 1870, 2200),
        genres=_display_list(airing.get('Genres'), 3),
        season=_display_number(airing.get('SeasonNumber'), 0, 999),
        episode=_display_number(airing.get('EpisodeNumber'), 1, 9999),
        cast=_display_list(airing.get('Cast'), 6),
        directors=_display_list(airing.get('Directors'), 3),
        description=(_guide_display_text(airing.get('FullSummary'), 4096)
                     or _guide_display_text(airing.get('Summary'), 4096)) if description else '',
        pass_match=pass_match)


# These optional provider fields distinguish archived revisions only. Keep
# their exact scalar values within the same bounded text policy as other IDs.
_ARCHIVE_EPISODE_FIELDS = ('EpisodeID', 'EpisodeId', 'EpisodePart', 'EpisodePartNumber',
                           'Part', 'PartNumber', 'PartCount', 'EpisodeDetail', 'EpisodeDetails',
                           'EpisodeDescription')


def _archive_episode(airing):
    fields = []
    for name in _ARCHIVE_EPISODE_FIELDS:
        value = airing.get(name)
        if ((type(value) is str and 0 < len(value) <= 512)
                or (type(value) is int and 0 <= value < 2**63)):
            fields.append((name, value))
    return tuple(fields)


def _pass_token(value, limit):
    # Pass comparisons are exact. Never trim, fold case or keep a partial list.
    return (value if type(value) is str and 0 < len(value) <= limit
            and value.isprintable() and value == value.strip() else None)


def _pass_tokens(value):
    if type(value) is list and len(value) <= 64 and all(_pass_token(item, 128) for item in value):
        return tuple(sorted(set(value)))
    return None


def merge_guide_duplicate(first: Event, duplicate: Event) -> Event | None:
    """Require matching display data and keep only shared action evidence."""
    if first.action_qualified != duplicate.action_qualified:
        if first.action_qualified:
            first = replace(first, action_qualified=False)
        else:
            duplicate = replace(duplicate, action_qualified=False)
    if first != duplicate:
        return None
    left, right = first.facts.pass_match, duplicate.facts.pass_match
    if left == right:
        return first
    agreed = PassAiringFacts(left.series_id if left.series_id == right.series_id else None,
                             left.team_ids if left.team_ids == right.team_ids else None,
                             left.tags if left.tags == right.tags else None)
    return replace(first, facts=replace(first.facts, pass_match=agreed))


@dataclass(frozen=True)
class GuideWindowCoverage:
    """Transient exact-key observations for one parsed response."""

    delivered: set[ChannelKey] = field(default_factory=set)
    suppressed: set[ChannelKey] = field(default_factory=set)


@dataclass(frozen=True)
class GuideChannelLookup:
    """One verified-inventory join snapshot; never shared between reads/servers."""

    namespace: str
    known: frozenset[ChannelKey]
    station_present: frozenset[ChannelKey]
    quarantined: frozenset[ChannelKey]

    @classmethod
    def from_channels(cls, channels: tuple[Channel, ...], namespace: str,
                      quarantined: frozenset[ChannelKey] = frozenset()) -> GuideChannelLookup:
        known: set[ChannelKey] = set()
        station_present: set[ChannelKey] = set()
        for channel in channels:
            if channel.key.namespace == namespace:
                known.add(channel.key)
                if "Guide station present" in channel.groups:
                    station_present.add(channel.key)
        return cls(namespace, frozenset(known), frozenset(station_present), quarantined)

    def window(self, payload: object, time_s: int, duration: int = 1800, *,
               require_station: bool = False, art: ArtBuilder | None = None,
               coverage: GuideWindowCoverage | None = None) -> MetadataBatch[Event]:
        return _guide_window(payload, self, time_s, duration, require_station=require_station,
                             display=False, art=art, coverage=coverage)

    def display_window(self, payload: object, time_s: int, duration: int = 1800, *,
                       art: ArtBuilder | None = None,
                       coverage: GuideWindowCoverage | None = None,
                       archive_revisions=False) -> MetadataBatch[Event]:
        """Admit exact, valid stationless airings for display with action eligibility disabled."""
        return _guide_window(payload, self, time_s, duration, require_station=True,
                             display=True, art=art, coverage=coverage, archive_revisions=archive_revisions)


def guide_window(payload: object, channels: tuple[Channel, ...], namespace: str,
                  time_s: int, duration: int = 1800, *,
                  require_station: bool = False, art: ArtBuilder | None = None,
                  quarantined: frozenset[ChannelKey] = frozenset()) -> MetadataBatch[Event]:
    """Strict full-key joins and half-open overlap for the supported Guide windows.

    Current development HDHR build policy: an explicitly blank Station leaves
    joined airings unqualified, even with ProgramIDs. This known setup gap is a
    warning, not a schema/transport failure. With require_station, other joined
    rows need a public Guide station present group or nonempty guide Station.
    Without it, omitted Station retains the generic sparse parsing contract.
    Action readers must pass require_station=True. Guide display uses display_window.
    This is not a universal no-EPG rule for other sources or XMLTV setups.
    """
    lookup = GuideChannelLookup.from_channels(channels, namespace, quarantined)
    return lookup.window(payload, time_s, duration, require_station=require_station, art=art)


def _guide_window(payload: object, lookup: GuideChannelLookup, time_s: int, duration: int, *,
                  require_station: bool, display: bool, art: ArtBuilder | None,
                  coverage: GuideWindowCoverage | None = None, archive_revisions=False) -> MetadataBatch[Event]:
    archive_posters = {}
    namespace, known = lookup.namespace, lookup.known
    station_present, quarantined = lookup.station_present, lookup.quarantined
    counts = dict(raw_rows=0, joined_rows=0, rows_with_airings=0, airings_seen=0,
                  accepted=0, events=0, unknown_duration=0, missing_program_id=0,
                  unjoined=0, invalid_rows=0, invalid_airings=0, filtered=0,
                  duplicates=0, conflicts=0, station_missing_rows=0,
                  unqualified_airings=0, station_unqualified_rows=0)
    warnings: list[str] = []
    try:
        start = _integer(time_s)
        if not valid_duration(duration):
            raise ValueError("invalid_window")
        _boolean(require_station)
        _text(namespace, required=True)
    except ValueError:
        return _batch([], counts, ["invalid_guide_window"], malformed=True)
    if not isinstance(payload, list):
        return _batch([], counts, ["invalid_guide_shape"], malformed=True)
    end = start + duration
    events: dict[tuple[ChannelKey, str, int], Event] = {}
    partial = False
    counts["raw_rows"] = len(payload)
    for value in payload:
        covered_key = key = None
        field = "row_shape"
        try:
            row = _object(value)
            field = "channel_shape"
            channel = _object(row.get("Channel"))
            field = "channel_device_id"
            device_id = _text(channel.get("DeviceID"), required=True)
            field = "channel_id"
            key = ChannelKey(namespace, device_id, _text(channel.get("ChannelID"), required=True))
            if key in quarantined:
                counts["quarantined_guide_rows"] = counts.get("quarantined_guide_rows", 0) + 1
                continue
            if coverage is not None and key in known:
                covered_key = key
            airings = row.get("Airings")
            for field in ("Number", "Name", "Station"):
                if field in channel:
                    _text(channel[field])
            if not isinstance(airings, list):
                field = "row_airings"
                raise ValueError("invalid_airings")
        except ValueError:
            if covered_key is not None:
                coverage.suppressed.add(covered_key)
            counts["invalid_rows"] += 1
            reason = "channel_" + field.lower() if field in ("Number", "Name", "Station") else field
            counts[reason] = counts.get(reason, 0) + 1
            identity = ("invalid_row_identity_unknown" if key is None else
                        "invalid_row_identity_joined" if key in known else "invalid_row_identity_unmatched")
            counts[identity] = counts.get(identity, 0) + 1
            _warn(warnings, "invalid_guide_row")
            partial = True
            continue
        counts["airings_seen"] += len(airings)
        counts["rows_with_airings"] += bool(airings)
        if key not in known:
            counts["unjoined"] += 1
            _warn(warnings, "unknown_guide_channel")
            partial = True
            continue
        counts["joined_rows"] += 1
        if coverage is not None:
            coverage.delivered.add(key)
        if art is not None:
            art.add(channel_key(key), channel.get('Image'))
        station = channel.get("Station")
        if station == "":
            counts["station_missing_rows"] += 1
            _warn(warnings, "guide_station_missing")
            qualified = False
        elif require_station and key not in station_present and not station:
            counts["station_unqualified_rows"] += 1
            _warn(warnings, "guide_station_unqualified")
            qualified = False
        else:
            qualified = True
        if not qualified:
            counts["unqualified_airings"] += len(airings)
            if not display:
                if coverage is not None and airings:
                    coverage.suppressed.add(key)
                continue
        for value in airings:
            field = "airing_shape"
            try:
                airing = _object(value)
                field = "airing_program_id"
                program_id = airing.get("ProgramID")
                if program_id is None or program_id == "":
                    counts["missing_program_id"] += 1
                    _warn(warnings, "missing_program_id")
                    raise ValueError("missing_program_id")
                event_id = _text(program_id, required=True)
                field = "airing_title"
                title = _text(airing.get("Title"), required=True)
                field = "airing_time"
                event_start = _integer(airing.get("Time"))
                event_end: int | None = None
                raw_duration = airing.get("Duration")
                if raw_duration is not None:
                    field = "airing_duration"
                    length = _integer(raw_duration)
                    if length == 0:
                        raise ValueError("invalid_duration")
                    event_end = event_start + length
                else:
                    counts["unknown_duration"] += 1
                    _warn(warnings, "unknown_guide_duration")
                    if not qualified:
                        if coverage is not None:
                            coverage.suppressed.add(key)
                        partial |= display
                        continue
                field = "airing_summary"
                summary = _text(airing.get("Summary", ""))
                field = "airing_full_summary"
                full_summary = _text(airing.get("FullSummary", ""))
                field = "airing_metadata"
                pass_match = PassAiringFacts(_pass_token(airing.get('SeriesID'), 512),
                                             _pass_tokens(airing.get('TeamIDs')), _pass_tokens(airing.get('Tags')))
                event = Event(event_id, key, event_start, event_end, title,
                              full_summary or summary,
                              _guide_display_text(airing.get('EpisodeTitle'), 160),
                              _guide_display_text(airing.get('ContentRating'), 24),
                              _guide_quality(airing.get('QualityRating')),
                              _airing_facts(airing, pass_match=pass_match),
                              action_qualified=qualified,
                              archive_episode=_archive_episode(airing) if archive_revisions else ())
            except ValueError:
                if coverage is not None:
                    coverage.suppressed.add(key)
                counts["invalid_airings"] += 1
                counts[field] = counts.get(field, 0) + 1
                _warn(warnings, "invalid_guide_airing")
                partial |= qualified or display
                continue
            counts["accepted"] += 1
            identity = (key, event.id, event.start)
            if identity in events:
                counts["duplicates"] += 1
                first = events[identity]
                merged = merge_guide_duplicate(first, event)
                if archive_revisions:
                    poster = cache_poster_reference(airing.get('Image'))
                    if (first.archive_episode != event.archive_episode or first.facts != event.facts
                            or first.facts.pass_match.series_id != event.facts.pass_match.series_id
                            or archive_posters[identity] != poster):
                        merged = None
                if merged is None:
                    if coverage is not None:
                        coverage.suppressed.add(key)
                    counts["conflicts"] += 1
                    _warn(warnings, "conflicting_event")
                    partial = True
                else:
                    events[identity] = merged
                continue
            # Store even out-of-window identities so dedup remains first-wins.
            events[identity] = event
            if archive_revisions:
                archive_posters[identity] = cache_poster_reference(airing.get('Image'))
            if art is not None and event.start < end and (event.end > start if event.end is not None else event.start >= start):
                art.add(event_key(event), airing.get('Image'))
    items = [e for e in events.values() if e.start < end and
             (e.end > start if e.end is not None else e.start >= start)]
    counts["events"] = len(items)
    counts["filtered"] = len(events) - len(items)
    if display and not counts["joined_rows"] and counts.get("quarantined_guide_rows"):
        partial = True
    return _batch(items, counts, warnings, partial=partial)


def files_page(payload: object, namespace: str, *, art: ArtBuilder | None = None) -> MetadataBatch[Recording]:
    """Validate one page, not catalog completeness.

    READY/EMPTY describe only this page. A total larger than its item count is
    normal paging, including an empty page with a positive total. The collector
    must track offsets and scan completeness separately; one page proves neither.
    """
    counts = dict(raw_rows=0, total=0, accepted=0, recordings=0, invalid_rows=0,
                  unknown_duration=0, fractional_duration=0, unknown_watched=0,
                  unknown_resume=0, duplicates=0, conflicts=0)
    warnings: list[str] = []
    try:
        envelope = _object(payload)
        rows = envelope.get("items")
        total = _integer(envelope.get("total"))
        _text(namespace, required=True)
        if not isinstance(rows, list):
            raise ValueError("invalid_items")
    except ValueError:
        return _batch([], counts, ["invalid_files_shape"], malformed=True)
    counts["total"], counts["raw_rows"] = total, len(rows)
    partial = total < len(rows)
    if partial:
        _warn(warnings, "files_total_mismatch")
    recordings: dict[str, Recording] = {}
    rejected: set[str] = set()
    for value in rows:
        try:
            row = _object(value)
            recording_id = _text(row.get("ID"), required=True)
            created = _integer(row.get("CreatedAt"))
            airing = _object(row.get("Airing"))
            show = _text(airing.get("Title"), required=True)
            episode_title = _optional_text(airing.get("EpisodeTitle"))
            show_id = _optional_text(airing.get("SeriesID"))
            season = _optional_integer(airing.get("SeasonNumber"))
            episode = _optional_integer(airing.get("EpisodeNumber"))
            categories = airing.get("Categories", [])
            if not isinstance(categories, list):
                raise ValueError("invalid_categories")
            movie = "Movie" in [_text(c) for c in categories]
            raw_duration = row.get("Duration")
            length: int | float | None = None
            fractional = False
            if raw_duration is not None:
                length = recording_duration(raw_duration)
                fractional = type(length) is float and not length.is_integer()
            resume, resume_known = 0, False
            # AdminFile PlaybackTime is top-level; Resume/PlayedAt are unqualified.
            if "PlaybackTime" in row:
                resume = _integer(row["PlaybackTime"])
                resume_known = True
            progress_program = None
            if (row.get('Completed') is True and row.get('Processed') is True
                    and length is not None and length > 0
                    and all(k not in row or row[k] is False for k in
                            ('Corrupt', 'Failed', 'Deleted', 'Recording'))):
                program = airing.get('ProgramID')
                if type(program) is str and program.strip() and len(program) <= 512:
                    progress_program = program
            recording = Recording(
                recording_id, episode_title or show, show, season, episode, movie,
                created, length, watched=False, resume=resume, namespace=namespace,
                provenance="unknown", show_id=show_id, watched_known=False,
                resume_known=resume_known, facts=_airing_facts(airing, description=True),
                progress_program=progress_program)
        except ValueError:
            counts["invalid_rows"] += 1
            _warn(warnings, "invalid_file")
            partial = True
            continue
        counts["accepted"] += 1
        if length is None:
            counts["unknown_duration"] += 1
            _warn(warnings, "unknown_file_duration")
        if fractional:
            counts["fractional_duration"] += 1
        counts["unknown_watched"] += 1
        _warn(warnings, "unknown_file_watched")
        if not resume_known:
            counts["unknown_resume"] += 1
            _warn(warnings, "unknown_file_resume")
        if recording_id in rejected:
            counts["duplicates"] += 1
            continue
        if recording_id in recordings:
            counts["duplicates"] += 1
            old = recordings[recording_id]
            if old != recording or old.facts != recording.facts:
                counts["conflicts"] += 1
                _warn(warnings, "conflicting_file")
                partial = True
                rejected.add(recording_id)
                del recordings[recording_id]
            continue
        recordings[recording_id] = recording
        if art is not None:
            art.add(recording_key(recording), airing.get('Image'), ('Recordings', repr((
                recording.namespace, recording.provenance, recording.id))))
    counts["recordings"] = len(recordings)
    result = _batch(list(recordings.values()), counts, warnings, partial=partial)
    return (_RecordingPage(result.items, result.state, result.warnings, result.counts,
                           rejected_ids=frozenset(rejected))
            if rejected else result)


def scheduled_jobs(payload: object, namespace: str, *, art: ArtBuilder | None = None) -> MetadataBatch[Job]:
    """Keep scheduled intervals unchanged; channel joins and padding are unknown."""
    counts = dict(raw_rows=0, accepted=0, jobs=0, invalid_rows=0,
                  unknown_channel_join=0, unknown_padding=0, duplicates=0, conflicts=0)
    warnings: list[str] = []
    if not isinstance(payload, list) or not isinstance(namespace, str) or not namespace.strip():
        return _batch([], counts, ["invalid_jobs_shape"], malformed=True)
    counts["raw_rows"] = len(payload)
    jobs: dict[str, Job] = {}
    partial = False
    for value in payload:
        try:
            row = _object(value)
            job_id = _text(row.get("id"), required=True)
            start, end = _integer(row.get("start_time")), _integer(row.get("end_time"))
            if end <= start:
                raise ValueError("invalid_interval")
            item = _object(row.get("item", {}))
            name = _text(row.get("name", ""))
            title = _text(row.get("title", ""))
            item_title = _text(item.get("title", ""))
            label = _text(name or title or item_title, required=True)
            program_id = _optional_text(item.get("program_id"))
            job = Job(job_id, label, start, end, (),
                      (program_id,) if program_id else (), padding_known=False,
                      reported_failed=row.get("failed") is True)
        except ValueError:
            counts["invalid_rows"] += 1
            _warn(warnings, "invalid_job")
            partial = True
            continue
        counts["accepted"] += 1
        counts["unknown_channel_join"] += 1
        counts["unknown_padding"] += 1
        _warn(warnings, "unknown_job_channel_join")
        _warn(warnings, "unknown_job_padding")
        if job_id in jobs:
            counts["duplicates"] += 1
            if jobs[job_id] != job:
                counts["conflicts"] += 1
                _warn(warnings, "conflicting_job")
                partial = True
                # Keep the first row's established identity, but never project a
                # failure badge from contradictory rows for the same job.
                if jobs[job_id].reported_failed:
                    jobs[job_id] = replace(jobs[job_id], reported_failed=False)
            continue
        jobs[job_id] = job
        if art is not None:
            art.add(job_key(namespace, job), item.get('image_url'), ('Scheduled', job.id))
    counts["jobs"] = len(jobs)
    return _batch(list(jobs.values()), counts, warnings, partial=partial)
