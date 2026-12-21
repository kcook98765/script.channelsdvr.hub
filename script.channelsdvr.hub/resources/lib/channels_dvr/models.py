"""Immutable, source-aware offline records; timestamps are UTC epoch seconds."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math


@dataclass(frozen=True)
class ChannelKey:
    namespace: str
    source_id: str
    channel_id: str


@dataclass(frozen=True)
class Channel:
    key: ChannelKey
    number: str
    name: str
    groups: tuple[str, ...] = ()
    # Server-provided display label only; not identity, admission or telemetry.
    source_name: str = field(default="", compare=False, repr=False)
    inferred_source_id: str = field(default="", compare=False, repr=False)


@dataclass(frozen=True)
class PassAiringFacts:
    """Exact optional Guide fields. None means absent or unrecognized."""
    series_id: str | None = None
    team_ids: tuple[str, ...] | None = None
    tags: tuple[str, ...] | None = None


@dataclass(frozen=True)
class AiringFacts:
    """Optional Guide facts for display, library hints and local pass previews."""
    release_year: int | None = None
    genres: tuple[str, ...] = ()
    season: int | None = None
    episode: int | None = None
    cast: tuple[str, ...] = ()
    directors: tuple[str, ...] = ()
    description: str = ''
    kind: str | None = None
    pass_match: PassAiringFacts = field(default_factory=PassAiringFacts, compare=False, repr=False)


@dataclass(frozen=True)
class Event:
    id: str
    channel: ChannelKey
    start: int
    end: int | None
    title: str
    description: str = ""
    episode_title: str = ""
    content_rating: str = ""
    quality_rating: float | None = None
    facts: AiringFacts = field(default_factory=AiringFacts, compare=False, repr=False)
    archive_art: str = field(default="", compare=False, repr=False)
    # Station eligibility only. Workers still have to requalify actions.
    action_qualified: bool = True
    archive_episode: tuple = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class Recording:
    id: str
    title: str
    show: str | None
    season: int | None
    episode: int | None
    is_movie: bool
    created: int
    duration: int | float | None
    watched: bool = False
    resume: int = 0
    namespace: str = ""
    provenance: str = "unknown"
    show_id: str | None = None
    watched_known: bool = True
    resume_known: bool = True
    facts: AiringFacts = field(default_factory=AiringFacts, compare=False, repr=False)
    # Read-only discovery hints, not authority for playback. Public progress
    # only exists after a one-server, exact-ID/programme join on the worker.
    progress_program: str | None = field(default=None, repr=False)
    continue_position: int | None = None


def recording_duration(value: object) -> int | float:
    """Known nonnegative seconds, preserving integer/float type and precision.

    Zero is display metadata, not a completed-playback admission. The fresh
    playback resolver separately requires strictly positive completed duration.
    Timestamps, progress, Event/Job and journal schemas are not duration fields.
    """
    if type(value) is int and value >= 0:
        return value
    if type(value) is float and math.isfinite(value) and value >= 0:
        return value
    raise ValueError('invalid_recording_duration')


@dataclass(frozen=True)
class Job:
    id: str
    title: str
    start: int
    end: int
    candidates: tuple[ChannelKey, ...]
    event_ids: tuple[str, ...] = ()
    padding_before: int = 0
    padding_after: int = 0
    padding_known: bool = True
    reported_failed: bool = False


@dataclass(frozen=True)
class RecordingGroup:
    show: str | None
    season: int | None
    is_movie: bool
    recordings: tuple[Recording, ...]
    namespace: str = ""
    provenance: str = "unknown"
    show_id: str | None = None


class MatchStatus(str, Enum):
    MATCHED = "matched"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class JobMatch:
    status: MatchStatus
    event: Event | None
    candidates: tuple[Event, ...] = ()
