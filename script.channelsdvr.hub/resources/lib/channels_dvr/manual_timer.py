"""Pure manual timer validation for the qualified Channels DVR calendar shape.

This module does not dispatch or automatically roll back operations. Channel
numbers are backend selectors, not source pins. A missing POST receipt is
never enough to adopt a job. UI and transport must separately gate writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
import re

from .python_compat import ZoneInfo
from .recording_commands import (
    MAX_LEAD, MIN_LEAD, RecordingError, _digest, ensure_cancel_future, internal_jobs,
    public_jobs, seconds, text,
)


def resolve_local_start(wall: datetime, zone: tzinfo, *, fold: int | None = None) -> int:
    """Resolve a local minute; the repeated hour requires the user's explicit choice."""
    if (type(wall) is not datetime or wall.tzinfo is not None or wall.fold
            or wall.second or wall.microsecond or not (zone is timezone.utc or (ZoneInfo is not None and isinstance(zone, ZoneInfo)))
            or (fold is not None and (type(fold) is not int or fold not in (0, 1)))):
        raise ValueError("invalid_local_start")
    if not 2000 <= wall.year < 2100:
        raise ValueError("invalid_local_start")
    if zone is timezone.utc:
        if fold == 1:
            raise ValueError("invalid_local_start")
        return int(datetime(wall.year, wall.month, wall.day, wall.hour, wall.minute, tzinfo=timezone.utc).timestamp())
    candidates = {}
    for candidate in (0, 1):
        aware = datetime(wall.year, wall.month, wall.day, wall.hour, wall.minute, tzinfo=zone, fold=candidate)
        instant = aware.astimezone(timezone.utc)
        restored = instant.astimezone(zone)
        local = datetime(restored.year, restored.month, restored.day, restored.hour, restored.minute, restored.second)
        if local == wall and restored.fold == candidate:
            candidates[candidate] = int(instant.timestamp())
    if not candidates:
        raise ValueError("skipped_local_start")
    if len(candidates) > 1 and fold is None:
        raise ValueError("ambiguous_local_start")
    choice = 0 if fold is None else fold
    if choice not in candidates:
        raise ValueError("invalid_local_start")
    return candidates[choice]


def _matches_fields(row: dict, fields: dict) -> bool:
    return all(type(row.get(k)) is type(v) and row[k] == v for k, v in fields.items())


@dataclass(frozen=True, init=False, repr=False)
class ManualTimer:
    channel: str
    title: str
    start: int
    duration: int

    @classmethod
    def build(cls, channel: str, title: str, wall: datetime, zone: ZoneInfo,
              duration_minutes: int, *, public_channels: object, now: float,
              fold: int | None = None) -> "ManualTimer":
        if (type(channel) is not str or not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,6})?", channel)
                or type(public_channels) is not list
                or any(type(row) is not dict or type(row.get("number")) is not str
                       for row in public_channels)):
            raise ValueError("unqualified_channel")
        matches = [row for row in public_channels if row["number"] == channel]
        if len(matches) != 1 or matches[0].get("id") != channel:
            raise ValueError("unqualified_channel")
        if type(duration_minutes) is not int or not 1 <= duration_minutes <= 240:
            raise ValueError("invalid_duration")
        timer = object.__new__(cls)
        object.__setattr__(timer, "channel", channel)
        object.__setattr__(timer, "title", text(title, 128))
        object.__setattr__(timer, "start", resolve_local_start(wall, zone, fold=fold))
        object.__setattr__(timer, "duration", duration_minutes * 60)
        timer.ensure_future(now)
        return timer

    @property
    def job_id(self) -> str:
        return f"{self.start}-ch{self.channel}"

    @property
    def end(self) -> int:
        return self.start + self.duration

    def ensure_future(self, now: float, margin: float = 0) -> None:
        """Use the same conservative scheduling window as guide recordings."""
        seconds(now, 946684800, 4102444800)
        if not MIN_LEAD + margin <= self.start - now <= MAX_LEAD:
            raise RecordingError("near_start")

    def payload(self) -> dict:
        return {"Name": self.title, "Time": self.start, "Duration": self.duration,
                "Channels": [self.channel],
                "Airing": {"Source": "manual", "Channel": self.channel,
                           "Time": self.start, "Duration": self.duration, "Title": self.title}}

    def body(self) -> dict:
        return self.payload()

    @property
    def binding_sha256(self) -> str:
        return _digest(self.payload())

    @classmethod
    def from_checkpoint(cls, data: object) -> "ManualTimer":
        """Reconstruct exact private data without granting lineup or write authority."""
        if type(data) is not dict or set(data) != {"channel", "title", "start", "duration"}:
            raise RecordingError("checkpoint_failed")
        channel, title, start, duration = (data[key] for key in ("channel", "title", "start", "duration"))
        if (type(start) is not int or not 946684800 <= start < 4102444800 or start % 60
                or type(duration) is not int or duration % 60):
            raise RecordingError("checkpoint_failed")
        utc = datetime.fromtimestamp(start, timezone.utc)
        wall = datetime(utc.year, utc.month, utc.day, utc.hour, utc.minute)
        return cls.build(channel, title, wall, timezone.utc, duration // 60,
                         public_channels=[{"id": channel, "number": channel}], now=start - 3600)

    def checkpoint_data(self) -> dict:
        return dict(channel=self.channel, title=self.title, start=self.start, duration=self.duration)

    def matches(self, row: object) -> bool:
        return self.matches_internal(row)

    def matches_internal(self, row: object) -> bool:
        if type(row) is not dict:
            return False
        fields = self.payload()
        airing = row.get("Airing")
        expected_airing = fields.pop("Airing")
        return (
            _matches_fields(row, {**fields, "ID": self.job_id})
            and row.get("Channel") in ("", None, self.channel)
            and all(row.get(key) is None or row[key] is False or row[key] == ""
                    for key in ("RuleID", "FileID", "DeviceID", "Recording", "Active", "Running",
                                "Skipped", "Failed", "Dead", "Error"))
            and type(airing) is dict and _matches_fields(airing, expected_airing)
            and all(key not in airing for key in ("ProgramID", "SeriesID"))
        )

    def preflight(self, internal_before: object, public_before: object, *, now: float) -> None:
        """Check both pre-write listings, rejecting disagreement and calendar overlap."""
        self.ensure_future(now)
        self._baseline(internal_before, public_before)

    def _baseline(self, internal_before: object, public_before: object) -> dict:
        private = internal_jobs(internal_before)
        public = public_jobs(public_before)
        if self.job_id in private or set(private) != set(public):
            raise RecordingError("baseline_conflict")
        for job_id, row in public.items():
            start, end = row["start_time"], row["end_time"]
            private_row = private[job_id]
            if start != private_row["Time"] or end != start + private_row["Duration"]:
                raise RecordingError("baseline_conflict")
            if start < self.end and end > self.start:
                raise RecordingError("baseline_conflict")
        return public

    def can_clean_up(self, *, response: object, detail: object, internal_before: object,
                     public_before: object, now: float) -> bool:
        """An exact new POST receipt plus current detail; not permission to cancel."""
        try:
            ensure_cancel_future(self.start, now)
            self._baseline(internal_before, public_before)
        except RecordingError:
            return False
        return self.matches_internal(response) and self.matches_internal(detail)

    def calendar_matches(self, *, response: object, detail: object, internal_before: object,
                         public_before: object, internal_after: object, public_after: object,
                         now: float) -> bool:
        if not self.can_clean_up(response=response, detail=detail, internal_before=internal_before,
                                 public_before=public_before, now=now):
            return False
        try:
            private = internal_jobs(internal_after)
            public = public_jobs(public_after)
            before = public_jobs(public_before)
        except RecordingError:
            return False
        return (set(private) == set(public) == (set(before) | {self.job_id})
                and all(public[job_id]["start_time"] == row["start_time"]
                        and public[job_id]["end_time"] == row["end_time"]
                        and private[job_id]["Time"] == row["start_time"]
                        and private[job_id]["Duration"] == row["end_time"] - row["start_time"]
                        for job_id, row in before.items())
                and self.matches_internal(private[self.job_id])
                and _matches_fields(public[self.job_id],
                                    {"start_time": self.start, "end_time": self.end}))
