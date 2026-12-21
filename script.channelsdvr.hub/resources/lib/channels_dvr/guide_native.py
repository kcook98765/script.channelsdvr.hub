"""Bounded default Guide presentation. Event identity stays with the index input."""

from dataclasses import dataclass
from types import MappingProxyType

from .guide_delivery import airing_key
from .guide_index import fragment_schedule, number_identity


def fragment_index(schedule, channel, event_id, start, anchor):
    return next((i for i in schedule.fragments.get((channel, event_id, start), ())
                 if schedule.starts[i] <= anchor < schedule.ends[i]), None)


def selection_index(schedule, selection, exact_schedule):
    channel, event_id, anchor, start = (selection.channel, selection.event_id,
                                        selection.anchor, selection.event_start)
    if getattr(schedule, 'fragments', None) is not None:
        return fragment_index(schedule, channel, event_id, start, anchor)
    if start is None:
        exact = exact_schedule(channel)
        first = exact.first_ids.get(event_id)
        if first is None:
            return None
        start = exact.starts[first]
    index = schedule.positions.get((event_id, start))
    return index if index is not None and schedule.events[index].channel == channel else None


def focus_fragment(schedule, event, viewport, span, visible, fragment_start):
    for index in schedule.fragments.get(airing_key(event), ()):
        start, stop = schedule.starts[index], schedule.ends[index]
        anchor = max(start, viewport) if visible else start
        if ((fragment_start is None or start == fragment_start) and anchor < stop
                and (not visible or anchor < viewport+span)):
            return anchor


def action_overlay(guide, event):
    product = guide.current_product
    number = number_identity(guide._exact_channels[event.channel])
    return product.numbers.get(number) or product.single_numbers.get(event.channel)


def allows_action(guide, event, watch):
    schedule = guide._row_schedule(event.channel)
    if (event.channel in guide._unprojected or schedule.fragments is None
            or fragment_index(schedule, *airing_key(event), guide.selection.anchor) is None):
        return False
    if not guide.by_number:
        return True
    number = number_identity(guide._exact_channels[event.channel])
    if not watch and guide.native.catalogue_counts[number] > 1:
        return False
    exact = action_overlay(guide, event)
    return exact is None or event.start not in exact.conflicts


def _coalesce(pieces):
    spans = {}
    for start, end, event in pieces:
        bounds = spans.setdefault(airing_key(event), [])
        if bounds and bounds[-1][1] == start:
            bounds[-1] = bounds[-1][0], end, event
        else:
            bounds.append((start, end, event))
    return [span for bounds in spans.values() for span in bounds]


def joined_schedule(pieces, check=lambda: None):
    winners = {}
    for i, (window, order, start, end, event) in enumerate(pieces):
        if i % 1024 == 0:
            check()
        key = window, event.start
        previous = winners.get(key)
        if previous is None or order < previous[1]:
            winners[key] = (window, order, start, end, event)
    return fragment_schedule(_coalesce((start, end, event) for _, _, start, end, event
                                       in sorted(winners.values(), key=lambda piece: piece[0])), check)


@dataclass(frozen=True)
class NativeGrid:
    windows: tuple
    pieces: object
    channels: object
    numbers: object
    number_members: object
    catalogue_counts: object

    def roster(self, start, end):
        observed = [keys for begin, stop, keys in self.windows if begin < end and start < stop]
        return frozenset().union(*observed)

    def at(self, key, anchor):
        return any(begin <= anchor < stop and key in keys for begin, stop, keys in self.windows)

    def gaps(self, members, start, end):
        return ((max(start, begin), min(end, stop)) for begin, stop, keys in self.windows
                if begin < end and start < stop and any(key in keys for key in members))


def build_native(source, loaded, schedules, check):
    begin, end = source.horizon
    intervals = []
    cursor = begin
    for window in source.delivery:
        start, stop = max(begin, window.start), min(end, window.end)
        if start >= stop:
            continue
        if cursor < start:
            intervals.append((cursor, start, None))
        intervals.append((start, stop, window))
        cursor = stop
    if cursor < end:
        intervals.append((cursor, end, None))

    roster = [set(window.delivered - window.suppressed) if window is not None and window.clean else set()
              for _, _, window in intervals]
    observed = any(window.airings is not None for window in source.delivery)
    pieces = {}
    for order, event in enumerate(source.events):
        if order % 1024 == 0:
            check()
        schedule = schedules[event.channel]
        index = schedule.positions[event.id, event.start]
        if schedule.events[index] is not event:
            continue
        end = schedule.ends[index]
        identity = airing_key(event)
        for interval, (left, right, window) in enumerate(intervals):
            start, stop = max(event.start, left), min(end, right)
            if start >= stop:
                continue
            if window is not None:
                if event.channel in window.suppressed:
                    continue
                if window.airings is not None and identity not in window.airings:
                    continue
            elif observed:
                # A nearby verified reply cannot establish airing delivery in a
                # window that has no response. A wholly unproven legacy snapshot
                # can still contribute its admitted positive observations.
                continue
            roster[interval].add(event.channel)
            pieces.setdefault(event.channel, []).append((interval, order, start, stop, event))
    exact = {}
    groups = {}
    for channel in loaded:
        check()
        if channel.key in pieces:
            exact[channel.key] = fragment_schedule(_coalesce((start, stop, event)
                                                    for _, _, start, stop, event in pieces[channel.key]), check)
        groups.setdefault(number_identity(channel), []).append(channel.key)
    numbers = {}
    for number, members in groups.items():
        check()
        if len(members) == 1:
            key, = members
            values = pieces.get(key, ())
            schedule = exact.get(key)
            # The ordinary single row can borrow its schedule if no same-time
            # observations could compete in one response.
            if schedule is not None and len({(p[0], p[4].start) for p in values}) == len(values):
                numbers[number] = schedule
                continue
        values = [piece for key in members for piece in pieces.get(key, ())]
        if values:
            numbers[number] = joined_schedule(values, check)
    counts = {}
    for channel in source.channels:
        number = number_identity(channel)
        counts[number] = counts.get(number, 0) + 1
    return NativeGrid(tuple((start, stop, frozenset(keys)) for (start, stop, _), keys in zip(intervals, roster)),
                      MappingProxyType({key: tuple(values) for key, values in pieces.items()}),
                      MappingProxyType(exact), MappingProxyType(numbers),
                      MappingProxyType({number: frozenset(keys) for number, keys in groups.items()}),
                      MappingProxyType(counts))
