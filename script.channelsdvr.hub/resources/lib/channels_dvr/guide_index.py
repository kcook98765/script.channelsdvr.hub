"""Pure immutable interval products; construction is CPU work, not admission.

Call build_index on the metadata worker. Inputs retain exact builtin tuple refs;
no SDK, repositories, clients or I/O belong here. matches_input is a constant-time
request receipt, NOT evidence that a session accepted metadata. Runtime must also
require a positive cache-origin receipt before installing or authorizing actions.

Cancellation is cooperative at most every 1024 loop elements and around sorts and
freezes. Builtin sort, allocation, tuple freeze and CPython refcount release are
not preemptible; running this on a thread is not a hard latency guarantee.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from types import MappingProxyType
from typing import Callable, Iterator, Mapping, TypeVar

from .python_compat import dataclass
from .models import Channel, ChannelKey, Event
from .guide_delivery import GuideDelivery, airing_key
from .guide_limits import DAY_SECONDS, DAY_EVENT_LIMIT
from .search import ProgrammeSearchIndex

_SEAL = object()
_CHUNK = 1024
T = TypeVar("T")


def _noop() -> None:
    pass


@dataclass(frozen=True, eq=False, slots=True)
class IndexInput:
    events: tuple[Event, ...]
    channels: tuple[Channel, ...]
    namespace: str
    version: str
    horizon: tuple[int, int]
    fetched_at: int
    work_generation: int
    ticket: object
    owner: object
    metadata_generation: int | None = None
    delivery: tuple[GuideDelivery, ...] = ()
    group_numbers: bool = False
    viewport_keys: frozenset[ChannelKey] | None = None
    native_roster: bool = False


@dataclass(frozen=True, eq=False, init=False, slots=True)
class Schedule:
    events: tuple[Event, ...]
    starts: tuple[int, ...]
    ends: tuple[int, ...]
    prefix_max: tuple[int, ...]
    positions: Mapping[tuple[str, int], int]
    first_ids: Mapping[str, int]
    end_times: tuple[int, ...]
    last_ended: tuple[int, ...]
    size: int
    tree: tuple[int, ...]
    fragments: Mapping | None

    def __init__(self) -> None:
        raise TypeError("Schedules are factory-owned")

    def overlapping(self, left: int, right: int, reverse: bool = False) -> Iterator[int]:
        first = bisect_right(self.prefix_max, left)
        last = bisect_left(self.starts, right)

        # A recursive nested generator captures itself and this Schedule in a
        # closure cycle, surviving exhaustion until arbitrary-thread cyclic GC.
        # The depth-first stack contains only scalar nodes, at most O(log n).
        # A live iterator is still a borrow; exhaust/close/drop clears its frame.
        # Push the later child first to preserve lazy forward/reverse ordering.
        stack = [(1, 0, self.size)]
        while stack:
            node, lo, hi = stack.pop()
            if hi <= first or lo >= last or self.tree[node] <= left:
                continue
            if hi - lo == 1:
                yield lo
                continue
            mid = (lo + hi) // 2
            if reverse:
                stack.append((2 * node, lo, mid))
                stack.append((2 * node + 1, mid, hi))
            else:
                stack.append((2 * node + 1, mid, hi))
                stack.append((2 * node, lo, mid))


@dataclass(frozen=True, eq=False, slots=True)
class NumberSchedule:
    members: tuple[ChannelKey, ...]
    observations: tuple[Event, ...]
    schedule: Schedule
    conflicts: frozenset[int]


@dataclass(frozen=True, eq=False, init=False, slots=True)
class IndexProduct:
    source: IndexInput
    events: tuple[Event, ...]
    channels: tuple[Channel, ...]
    schedules: Mapping[ChannelKey, Schedule]
    numbers: Mapping[tuple[str, str], NumberSchedule]
    single_numbers: Mapping[ChannelKey, NumberSchedule]
    input_events: int
    indexed_events: int
    tree_entries: int
    search_index: ProgrammeSearchIndex | None
    native: object | None
    _seal: object

    def __init__(self) -> None:
        raise TypeError("Index products are factory-owned")


def matches_input(product: object, source: IndexInput) -> bool:
    """Exact process-local builder receipt, not a security or acceptance token."""
    return (type(product) is IndexProduct and getattr(product, "_seal", None) is _SEAL
            and getattr(product, "source", None) is source)


def _key(key: ChannelKey) -> bool:
    return (type(key) is ChannelKey and type(key.namespace) is str
            and type(key.source_id) is str and type(key.channel_id) is str)


def _tick(index: int, check: Callable[[], None]) -> None:
    if index % _CHUNK == 0:
        check()


def _freeze(items: list[T], check: Callable[[], None]) -> tuple[T, ...]:
    # Allocation/copy inside this builtin call cannot be cancelled mid-call.
    check()
    result = tuple(items)
    check()
    return result


def _schedule(events: list[Event], check: Callable[[], None]) -> Schedule:
    unique: dict[tuple[str, int], Event] = {}
    for index, event in enumerate(events):
        _tick(index, check)
        unique.setdefault((event.id, event.start), event)
    check()
    ordered = sorted(unique.values(), key=lambda e: (e.start, e.id))
    check()
    # Release the dedup dictionary on the worker, never transfer a mutable alias.
    del unique
    starts: list[int] = []
    positions: dict[tuple[str, int], int] = {}
    first_ids: dict[str, int] = {}
    for index, event in enumerate(ordered):
        _tick(index, check)
        starts.append(event.start)
        positions[(event.id, event.start)] = index
        first_ids.setdefault(event.id, index)
    check()
    ends = [0] * len(ordered)
    successor = None
    for offset, index in enumerate(range(len(ordered) - 1, -1, -1)):
        _tick(offset, check)
        event = ordered[index]
        if index + 1 < len(ends) and starts[index + 1] > event.start:
            successor = starts[index + 1]
        if event.end is not None and event.end > event.start:
            ends[index] = event.end
        else:
            ends[index] = min(event.start + 1800, successor
                              if successor is not None else event.start + 1800)
    return _timed_schedule(ordered, starts, ends, positions, first_ids, None, check)


def fragment_schedule(pieces, check=_noop):
    """Index visible fragments while retaining the original airing objects."""
    check()
    ordered = sorted(pieces, key=lambda piece: (piece[0], piece[2].start, piece[2].id))
    events, starts, ends = [], [], []
    fragments = {}
    for index, (start, end, event) in enumerate(ordered):
        _tick(index, check)
        starts.append(start)
        ends.append(end)
        events.append(event)
        fragments.setdefault(airing_key(event), []).append(index)
    mapping = MappingProxyType({key: tuple(indices) for key, indices in fragments.items()})
    return _timed_schedule(events, starts, ends, {}, {}, mapping, check)


def _timed_schedule(ordered, starts, ends, positions, first_ids, fragments, check):
    prefix: list[int] = []
    maximum = None
    ended: list[tuple[int, int]] = []
    for index, end in enumerate(ends):
        _tick(index, check)
        maximum = end if maximum is None else max(maximum, end)
        prefix.append(maximum)
        ended.append((end, index))
    check()
    ended.sort()
    check()
    end_times: list[int] = []
    last_ended: list[int] = []
    last = -1
    for offset, (end, index) in enumerate(ended):
        _tick(offset, check)
        end_times.append(end)
        last = max(last, index)
        last_ended.append(last)
    size = 1 << (max(1, len(ends)) - 1).bit_length()
    # prefix[-1] is a maximum, not the sentinel minimum used by the old oracle.
    minimum = 0
    for index, end in enumerate(ends):
        _tick(index, check)
        minimum = end if index == 0 else min(minimum, end)
    check()
    tree = [minimum - 1] * (2 * size)
    check()
    for index, end in enumerate(ends):
        _tick(index, check)
        tree[size + index] = end
    for offset, index in enumerate(range(size - 1, 0, -1)):
        _tick(offset, check)
        tree[index] = max(tree[2 * index], tree[2 * index + 1])
    result = object.__new__(Schedule)
    object.__setattr__(result, "events", _freeze(ordered, check))
    object.__setattr__(result, "starts", _freeze(starts, check))
    object.__setattr__(result, "ends", _freeze(ends, check))
    object.__setattr__(result, "prefix_max", _freeze(prefix, check))
    object.__setattr__(result, "end_times", _freeze(end_times, check))
    object.__setattr__(result, "last_ended", _freeze(last_ended, check))
    object.__setattr__(result, "tree", _freeze(tree, check))
    object.__setattr__(result, "size", size)
    check()
    object.__setattr__(result, "positions", MappingProxyType(positions))
    object.__setattr__(result, "first_ids", MappingProxyType(first_ids))
    object.__setattr__(result, "fragments", fragments)
    check()
    return result


def number_identity(channel: Channel) -> tuple[str, str]:
    return channel.key.namespace, channel.number


def number_schedule(members: tuple[ChannelKey, ...], observations: tuple[Event, ...],
                    check: Callable[[], None] = _noop, *, sources=None) -> NumberSchedule:
    """The first exact airing observed at each start owns the displayed cell."""
    winners: dict[int, Event] = {}
    conflicts: set[int] = set()
    for index, event in enumerate(observations):
        _tick(index, check)
        first = winners.setdefault(event.start, event)
        if (first.channel, first.id) != (event.channel, event.id):
            conflicts.add(event.start)
    first = next(iter(winners.values()), None)
    schedule = sources.get(first.channel) if sources is not None and first is not None else None
    # The winning source often supplies the entire row. Borrow its interval
    # index when the winners are exactly the objects it already indexes.
    if schedule is not None and len(schedule.events) == len(winners):
        for index, event in enumerate(schedule.events):
            _tick(index, check)
            if winners.get(event.start) is not event:
                schedule = None
                break
    else:
        schedule = None
    if schedule is None:
        schedule = _schedule(list(winners.values()), check)
    return NumberSchedule(members, observations if len(members) > 2 else (), schedule, frozenset(conflicts))


def _number_schedules(channels, schedules, events, check):
    members = {}
    keys = {}
    for index, channel in enumerate(channels):
        _tick(index, check)
        number = number_identity(channel)
        keys[channel.key] = number
        members.setdefault(number, []).append(channel.key)
    repeated = {number for number, group in members.items() if len(group) > 1}
    # Source schedules already have unique (ID, start) in time order. Only a
    # same-start tie needs a different index for the browser view of one key.
    tied = set()
    for key, schedule in schedules.items():
        check()
        for index in range(1, len(schedule.starts)):
            _tick(index, check)
            if schedule.starts[index - 1] == schedule.starts[index]:
                tied.add(key)
                break
    if not repeated and not tied:
        return {}, {}
    by_number, by_key = {}, {}
    for index, event in enumerate(events):
        _tick(index, check)
        number = keys.get(event.channel)
        if number in repeated:
            by_number.setdefault(number, []).append(event)
        if event.channel in tied:
            by_key.setdefault(event.channel, []).append(event)
    numbers = {number: number_schedule(tuple(members[number]), tuple(items), check, sources=schedules)
               for number, items in by_number.items()}
    singles = {key: number_schedule((key,), tuple(items), check) for key, items in by_key.items()}
    return numbers, singles


def build_index(source: IndexInput, *, check: Callable[[], None] = _noop) -> IndexProduct:
    """Worker-only CPU factory; preserve input tuple refs and old query semantics.

    The check function belongs to the worker implementation; it is never part of
    IndexInput or a transported owner callback. No metadata permission is minted.
    """
    check()
    if (type(source) is not IndexInput or type(source.events) is not tuple
            or type(source.channels) is not tuple or type(source.namespace) is not str
            or type(source.version) is not str or type(source.horizon) is not tuple
            or len(source.horizon) != 2 or any(type(t) is not int for t in source.horizon)
            or source.horizon[0] >= source.horizon[1] or type(source.fetched_at) is not int
            or source.fetched_at < 0 or type(source.work_generation) is not int
            or source.work_generation < 0 or type(source.ticket) is not object
            or type(source.owner) is not object or type(source.group_numbers) is not bool
            or (source.viewport_keys is not None and (
                type(source.viewport_keys) is not frozenset or source.metadata_generation is not None))
            or type(source.delivery) is not tuple
            or type(source.native_roster) is not bool or source.native_roster and not source.group_numbers
            or (source.metadata_generation is not None and (
                type(source.metadata_generation) is not int or source.metadata_generation < 0))):
        raise ValueError("invalid_index_input")
    previous_end = None
    for window in source.delivery:
        check()
        if (type(window) is not GuideDelivery or type(window.start) is not int or type(window.end) is not int
                or window.start >= window.end or (previous_end is not None and window.start < previous_end)
                or type(window.delivered) is not frozenset or type(window.suppressed) is not frozenset
                or type(window.clean) is not bool or (window.airings is not None and type(window.airings) is not frozenset)):
            raise ValueError("invalid_guide_delivery")
        previous_end = window.end
    viewport_channels = []
    for index, channel in enumerate(source.channels):
        _tick(index, check)
        if (type(channel) is not Channel or not _key(channel.key)
                or type(channel.number) is not str or type(channel.name) is not str
                or type(channel.groups) is not tuple):
            raise ValueError("invalid_index_catalog")
        for offset, group in enumerate(channel.groups):
            _tick(offset, check)
            if type(group) is not str:
                raise ValueError("invalid_index_catalog")
        if source.viewport_keys is not None and channel.key in source.viewport_keys:
            viewport_channels.append(channel)
    grouped: dict[ChannelKey, list[Event]] = {}
    for index, event in enumerate(source.events):
        _tick(index, check)
        if (type(event) is not Event or not _key(event.channel) or type(event.id) is not str
                or type(event.start) is not int
                or (event.end is not None and type(event.end) is not int)
                or type(event.title) is not str or type(event.description) is not str):
            raise ValueError("invalid_index_event")
        if source.viewport_keys is not None and (event.action_qualified or event.channel not in source.viewport_keys):
            raise ValueError("invalid_viewport_event")
        grouped.setdefault(event.channel, []).append(event)
    schedules: dict[ChannelKey, Schedule] = {}
    indexed = tree_entries = 0
    for key, events in grouped.items():
        check()
        schedule = _schedule(events, check)
        schedules[key] = schedule
        indexed += len(schedule.events)
        tree_entries += len(schedule.tree)
    check()
    product = object.__new__(IndexProduct)
    object.__setattr__(product, "source", source)
    object.__setattr__(product, "events", source.events)
    object.__setattr__(product, "channels", source.channels)
    object.__setattr__(product, "schedules", MappingProxyType(schedules))
    channels = source.channels if source.viewport_keys is None else viewport_channels
    numbers, singles = _number_schedules(channels, schedules, source.events, check) if source.group_numbers else ({}, {})
    object.__setattr__(product, "numbers", MappingProxyType(numbers))
    object.__setattr__(product, "single_numbers", MappingProxyType(singles))
    native = None
    if source.native_roster:
        from .guide_native import build_native
        native = build_native(source, channels, schedules, check)
    object.__setattr__(product, "native", native)
    object.__setattr__(product, "input_events", len(source.events))
    object.__setattr__(product, "indexed_events", indexed)
    object.__setattr__(product, "tree_entries", tree_entries)
    search_index = None
    if source.metadata_generation is not None and source.horizon[1] - source.horizon[0] == DAY_SECONDS:
        search_index = ProgrammeSearchIndex(source.events, source.channels, max_events=DAY_EVENT_LIMIT)
        check()
    object.__setattr__(product, "search_index", search_index)
    object.__setattr__(product, "_seal", _SEAL)
    check()
    return product
