"""A typed editor and a read-only projection over a frozen, bounded Guide sample."""

from __future__ import annotations

from dataclasses import dataclass, replace
from heapq import nsmallest
import re
from types import MappingProxyType

from .models import Channel, Event
from .series_models import channel_number

MAX_AIRINGS = 4096
MAX_CHANNELS = 4096
MAX_PICKER_CHANNELS = 60
PAGE_SIZE = 4
MAX_PREVIEW_ROWS = 24
MATCH_FIELD = {'series': 'SeriesID', 'team': 'TeamIDs', 'advanced': 'Title'}
TEAM_ID = re.compile(r'[A-Za-z0-9_.:-]{1,128}')


def valid_text(value):
    return (type(value) is str and 0 < len(value) <= 128
            and value.isprintable() and value == value.strip())


@dataclass(frozen=True)
class PassForm:
    family: str
    mode: str
    name: str = ''
    match: str = ''
    new_only: bool = True
    channel: str = ''
    team_name: str = ''
    team_locked: bool = False

    @classmethod
    def scope(cls, family, body):
        eq = body['EQ']
        return cls(family, 'edit', body['Name'], eq[MATCH_FIELD[family]],
                   eq.get('Tags') == 'New', eq.get('Channel', ''))

    @property
    def fields(self):
        if self.mode == 'edit':
            return ('match',) if self.family == 'advanced' else ('episodes', 'channel')
        if self.family == 'advanced':
            return ('match', 'name', 'episodes', 'channel')
        return ('name', 'episodes', 'channel') if self.team_locked else ('name', 'match', 'episodes', 'channel')

    @property
    def effective_name(self):
        return self.name or (self.match if self.family == 'advanced' else '')

    def ready(self, initial):
        if self.mode == 'trial' or (self.mode == 'edit' and self == initial):
            return False
        if type(self.new_only) is not bool or (self.channel != '' and not channel_number(self.channel)):
            return False
        if self.family == 'team' and not (type(self.match) is str and TEAM_ID.fullmatch(self.match)):
            return False
        if self.family == 'advanced' and not valid_text(self.match):
            return False
        return self.mode == 'edit' or valid_text(self.effective_name)

    def accepts(self, proposed):
        if type(proposed) is not PassForm or not proposed.ready(self):
            return False
        checked = self
        for field in self.fields:
            value = getattr(proposed, 'new_only' if field == 'episodes' else field)
            checked = checked.change(field, value)
        return proposed == checked

    def change(self, field, value):
        if field not in self.fields:
            return self
        if field == 'episodes' and type(value) is bool:
            return replace(self, new_only=value)
        if field == 'channel' and (value == '' or channel_number(value)):
            return replace(self, channel=value)
        if field == 'name' and valid_text(value):
            return replace(self, name=value)
        if field == 'match' and valid_text(value) and (self.family != 'team' or TEAM_ID.fullmatch(value)):
            return replace(self, match=value)
        return self


@dataclass(frozen=True)
class GuideMatch:
    event: Event
    channel: Channel


@dataclass(frozen=True)
class MatchPreview:
    state: str
    rows: tuple[GuideMatch, ...] = ()
    total: int = 0


@dataclass(frozen=True)
class LoadedGuide:
    state: str = 'unavailable'
    horizon: tuple[int, int] | None = None
    channels: tuple[Channel, ...] = ()
    airings: tuple[GuideMatch, ...] = ()

    @classmethod
    def capture(cls, origin, now, *, partial=False):
        start, end = origin.horizon
        if now >= end or len(origin.channels) > MAX_CHANNELS or not origin.channels:
            return cls()
        channels = {channel.key: channel for channel in origin.channels}
        airings = tuple(GuideMatch(event, channels[event.channel])
                        for event in origin.events[:MAX_AIRINGS]
                        if max(now, start) <= event.start < end and event.channel in channels)
        return cls('partial' if partial or len(origin.events) > MAX_AIRINGS else 'ready',
                   (max(now, start), end), origin.channels, airings)

    def picker(self):
        numbers = {}
        for channel in self.channels:
            if channel_number(channel.number):
                numbers[channel.number] = channel if channel.number not in numbers else None
        return MappingProxyType({number: channel for number, channel in numbers.items() if channel is not None})

    def preview(self, form, picker, *, title_contains=False):
        if not form.match:
            return MatchPreview('needs_match')
        if self.state in ('unavailable', 'loading'):
            return MatchPreview(self.state)
        selected = picker.get(form.channel)
        if form.channel and selected is None:
            return MatchPreview('channel_unknown')
        rows = []
        unknown = False
        covered = False
        for row in self.airings:
            if selected is not None and row.channel.key != selected.key:
                continue
            covered = True
            answer = _matches(form, row.event, title_contains=title_contains)
            unknown |= answer is None
            if answer is True:
                rows.append(row)
        if not covered:
            return MatchPreview('unavailable')
        if not rows and unknown:
            return MatchPreview('facts_unknown')
        state = 'partial' if unknown or self.state == 'partial' else 'ready'
        # Sort only enough to display the earliest few. Counts refer to the scanned sample.
        first = nsmallest(MAX_PREVIEW_ROWS, rows, key=lambda match: match.event.start)
        return MatchPreview(state, tuple(first), len(rows))


def _matches(form, event, *, title_contains=False):
    facts = event.facts.pass_match
    if form.family == 'advanced':
        exact = (form.match.casefold() in event.title.casefold() if title_contains else form.match == event.title)
    elif form.family == 'series':
        exact = None if facts.series_id is None else form.match == facts.series_id
    else:
        exact = None if facts.team_ids is None else form.match in facts.team_ids
    if exact is False or not form.new_only:
        return exact
    if facts.tags is None:
        return None
    return exact if 'New' in facts.tags else False
