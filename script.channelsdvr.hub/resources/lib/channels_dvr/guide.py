"""Pure UTC timeline geometry and identity-based remote navigation.

Intervals are half-open. Unknown ends get a labelled, provisional 30 minute
display extent, clipped to the next start; they are never playback durations.
Two occupied-until lanes preserve ordinary overlaps. Further overlaps merge
into an explicitly labelled lane-1 aggregate; a selected airing is pinned in
lane 0 and never merged. Visible rows share the budget before overscan. Dense
rows may be incomplete (truncated=True), including gaps; omitted data is not
represented as a gap. No Kodi imports.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone, tzinfo
from itertools import accumulate
import re
from types import MappingProxyType
from typing import Mapping

from .models import Channel, ChannelKey, Event
from .channel_preferences import GROUP_FAVOURITES, GROUP_HIDDEN
from .guide_index import (IndexInput, IndexProduct, Schedule, matches_input,
                          number_identity, number_schedule)
from .guide_index import _schedule as _prepare_schedule
from .guide_limits import SLOT
from .guide_native import action_overlay, allows_action, focus_fragment, joined_schedule, selection_index
from .guide_projection import ChannelProjection
from .ui_text import FALLBACK, text
from .repository import MockRepository


# One factory-owned, immutable empty value, prepared at module import only.
# No runtime controller/query calls the builder, even for an empty snapshot.
_EMPTY_SCHEDULE = _prepare_schedule([], lambda: None)
_EMPTY_SCHEDULES: Mapping[ChannelKey, Schedule] = MappingProxyType({})
_CHANNEL_NUMBER = re.compile(r'([0-9]+)(?:[.-]([0-9]+))?')
BY_SOURCE = 'Hub by source'
# Worker products cover the ordinary lineup and the single-member view. A
# local hide can leave two or more siblings. Bound that exceptional rebind.
_FILTERED_NUMBER_BUDGET = 4096


def _channel_number_key(channel):
    match = _CHANNEL_NUMBER.fullmatch(channel.number.strip())
    if match is None:
        return (1,)
    # Compare numeric components without converting arbitrary backend strings to ints.
    major = match[1].lstrip('0')
    minor = (match[2] or '').lstrip('0')
    return (0, len(major), major, len(minor), minor)


@dataclass(frozen=True)
class Selection:
    channel: ChannelKey | None
    event_id: str | None
    anchor: int
    event_start: int | None = None


@dataclass(frozen=True)
class Cell:
    channel: ChannelKey
    event_id: str | None
    row: int
    x: float
    width: float
    lane: int
    title: str
    start: int
    end: int
    selected: bool
    continues_left: bool = False
    continues_right: bool = False
    overflow: bool = False
    event_start: int | None = None


class _Schedule:
    """Snapshot-owned interval index; queries do not sort or scan the horizon."""

    def __init__(self, events):
        # First observation wins for duplicate airing identities, not repeated IDs.
        unique: dict[tuple[str, int], Event] = {}
        for event in events:
            unique.setdefault((event.id, event.start), event)
        self.events = tuple(sorted(unique.values(), key=lambda e: (e.start, e.id)))
        self.starts = tuple(e.start for e in self.events)
        ends = [0] * len(self.events)
        successor = None
        for i in range(len(ends) - 1, -1, -1):
            event = self.events[i]
            if i + 1 < len(ends) and self.starts[i + 1] > event.start:
                successor = self.starts[i + 1]
            if event.end is not None and event.end > event.start:
                ends[i] = event.end
            else:
                ends[i] = min(event.start + 1800, successor
                              if successor is not None else event.start + 1800)
        self.ends = tuple(ends)
        self.prefix_max = tuple(accumulate(ends, max))
        self.positions = {(e.id, e.start): i for i, e in enumerate(self.events)}
        self.first_ids: dict[str, int] = {}
        for i, event in enumerate(self.events):
            self.first_ids.setdefault(event.id, i)
        ended = sorted((end, i) for i, end in enumerate(ends))
        self.end_times = tuple(end for end, _ in ended)
        self.last_ended = tuple(accumulate((i for _, i in ended), max))
        self.size = 1 << (max(1, len(ends)) - 1).bit_length()
        tree = [min(ends, default=0) - 1] * (2 * self.size)
        tree[self.size:self.size + len(ends)] = ends
        for i in range(self.size - 1, 0, -1):
            tree[i] = max(tree[2 * i], tree[2 * i + 1])
        self.tree = tuple(tree)

    def overlapping(self, left, right, reverse=False):
        """Yield lazily, pruning ended subtrees even beneath a long overlap.

        Prefix maxima and starts bound the query with bisect. The max-end tree
        avoids a linear scan through expired short events beneath a long one.
        Each yielded match costs at most logarithmic traversal; consumers stop
        after their rendering work budget plus one lookahead.
        """
        first = bisect_right(self.prefix_max, left)
        last = bisect_left(self.starts, right)

        def visit(node, lo, hi):
            if hi <= first or lo >= last or self.tree[node] <= left:
                return
            if hi - lo == 1:
                yield lo
                return
            mid = (lo + hi) // 2
            children = ((2 * node, lo, mid), (2 * node + 1, mid, hi))
            for child in reversed(children) if reverse else children:
                yield from visit(*child)

        yield from visit(1, 0, self.size)


def local_stamp(value: int, zone: tzinfo | None = None) -> datetime:
    return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=value)).astimezone(zone)


def time_label(value: int, zone: tzinfo | None = None) -> str:
    """Offset is displayed so repeated DST hours are distinguishable."""
    return local_stamp(value, zone).strftime("%a %d %b %H:%M %z")


class GuideController:
    """Data-only guide model with legacy sync and explicit prepared runtime modes.

    Runtime MUST pass deferred=True at every construction route. Pending queries
    use the constant empty index; raw cells are geometry, not permission to label
    accepted EMPTY or enable actions. The runtime coordinator owns live origin,
    current presentation, freshness and action admission, and pins repositories
    while retaining an old display. No session/permission state is cached here.
    """

    rows = 6
    span = 7200
    max_cells = 192

    def __init__(self, repository: MockRepository, *, projection: ChannelProjection | None = None,
                  deferred: bool = False, strings=FALLBACK, channel_order='provider', group_numbers=False):
        if type(deferred) is not bool:
            raise ValueError("deferred must be boolean")
        if type(group_numbers) is not bool or (group_numbers and not deferred):
            raise ValueError("number grouping requires prepared schedules")
        self.repository = repository
        self.strings = strings
        self.deferred = deferred
        self.group_numbers = group_numbers
        self._current_product: IndexProduct | None = None
        self.group = "All"
        self.source_filter: tuple[str, str] | None = None
        self.channels: tuple[Channel, ...] = ()
        self.provider_channels: tuple[Channel, ...] = ()
        self.channel_order = 'number' if channel_order == 'number' else 'provider'
        self.projection = projection if projection is not None else ChannelProjection(strings)
        self._rows_snapshot: tuple[Channel, ...] | None = None
        self._rows_group: str | None = None
        self._rows_view = None
        self._rows: dict[ChannelKey, int] = {}
        self._members: tuple[tuple[ChannelKey, ...], ...] = ()
        self._overlays = {}
        self.channel_preferences = None
        self._bind_channels()
        self.top = 0
        self.viewport = repository.now - repository.now % 1800
        self.selection = Selection(None, None, repository.now)
        self.truncated = False
        self.timeline_limit = None
        self._snapshot: tuple[Event, ...] | None = None
        self._schedules: Mapping[ChannelKey, _Schedule | Schedule] = _EMPTY_SCHEDULES
        self._empty = _EMPTY_SCHEDULE
        if self.channels:
            self._at(self.channels[0].key, repository.now)

    @property
    def current_product(self) -> IndexProduct | None:
        """Borrowed installed reference, including when repository refs mismatch.

        Before swap/clear/controller destruction, the caller must offer this
        reference to the worker's bounded retirement slot and obtain its hold.
        This controller does not implement that worker or its acknowledgement.
        """
        return self._current_product

    def _matches_repository(self, product: object, expected: IndexInput) -> bool:
        # Factory validation already walked E. Only exact refs/scalars here;
        # in particular () identity alone is never an accepted-empty receipt.
        return (type(expected) is IndexInput and type(product) is IndexProduct
                and matches_input(product, expected)
                and type(product.events) is tuple and type(product.channels) is tuple
                and product.events is expected.events is self.repository.events
                and product.channels is expected.channels is self.repository.channels
                and expected.horizon == self.repository.horizon
                and type(product.schedules) is MappingProxyType)

    @property
    def prepared_ready(self) -> bool:
        """Exact installed data binding only; NOT canBrowse/TTL/action authority."""
        product = self._current_product
        return (self.deferred and product is not None
                and self._schedules is product.schedules
                and self._matches_repository(product, product.source))

    def adopt_prepared(self, product: IndexProduct, expected: IndexInput, *, fallback=None) -> bool:
        """Install an exact factory receipt, project the channels and restore focus.

        Owner-thread API. Runtime must validate its full submitted context and
        accepted origin first; expected is the EXACT submitted IndexInput object,
        not an equal reconstruction. Failure changes no display state. Successful
        adoption rebinds/clamps selection with the installed indexed queries.

        TWO-PHASE retirement REQUIRED before replacing a different current product:
        caller offers current_product to the bounded worker slot, which must hold
        it before this call. After success, release ALL owner references/holders,
        THEN commit retirement so the worker may drop its hold. If the slot is
        occupied, defer adoption. Rejection leaves the old product installed;
        reconcile/release the offer according to the caller's worker protocol.
        O(1) reference assignment is NOT O(1) destruction: without that prior hold,
        replacing the last old reference may free O(E) objects on this thread.
        No unbounded retired-product cache or worker/permission logic lives here.
        """
        if (not self.deferred or not self._matches_repository(product, expected)
                or (self.group_numbers and not expected.group_numbers)):
            return False
        old = fallback if fallback is not None else self
        old_row = old._rows.get(self.selection.channel, old.top)
        self._current_product = product
        self._schedules = product.schedules
        self._snapshot = product.events
        if product.native is not None or self._rows_view is not None:
            self._rows_snapshot = None
        elif self.by_number:
            if expected.viewport_keys is None or self.number_limit:
                self._rows_snapshot = None
            else:
                # Catalog rows stay put across saved pages. Only their small
                # set of loaded number overlays needs to be replaced.
                self._overlays = {}
                for key in expected.viewport_keys:
                    row = self._rows.get(key)
                    if row is None:
                        continue
                    channel = self.channels[row]
                    members = self._members[row]
                    overlay = (product.single_numbers.get(key) if len(members) == 1
                               else product.numbers.get(number_identity(channel)))
                    if overlay is not None and overlay.members == members:
                        self._overlays[channel.key] = overlay
        members = fallback.members(self.selection.channel) if fallback is not None else ()
        self.refresh(fallback_row=old_row, fallback_members=members)
        return True

    def detach_product(self) -> IndexProduct | None:
        """Transfer the installed reference and clear prepared data, not selection.

        Owner-thread API with the SAME prior worker retirement hold/owner-release/
        commit contract as adopt_prepared. Retain the return value until its worker
        hold is established; ignoring it can cause O(E) last-reference destruction
        on owner. Controller destruction needs the same protocol. No disposal is
        claimed off-thread by this method; caller owns lifetime of DTO holders too.
        """
        product = self._current_product
        self._current_product = None
        self._schedules = _EMPTY_SCHEDULES
        self._snapshot = None
        self._rows_snapshot = None
        self._overlays = {}
        return product

    @property
    def groups(self):
        local = (GROUP_FAVOURITES, GROUP_HIDDEN) if self.channel_preferences is not None else ()
        by_source = (BY_SOURCE,) if self.group_numbers else ()
        return (*self.repository.groups, *by_source, *local)

    @property
    def by_number(self):
        return self.group_numbers and self.group == 'All' and self.source_filter is None

    @property
    def native(self):
        if (self._current_product is not None and self.source_filter is None
                and self.group not in (BY_SOURCE, GROUP_HIDDEN) and self.prepared_ready):
            return self._current_product.native

    def apply_channel_preferences(self, projected, *, refresh=True):
        if self.channel_preferences != projected:
            self.channel_preferences = projected
            self._rows_snapshot = None
            if refresh:
                self.refresh(fallback_row=self._rows.get(self.selection.channel, 0))

    def set_source_filter(self, source: tuple[str, str] | None, *, refresh=True) -> None:
        if self.source_filter != source:
            self.source_filter = source
            self._rows_snapshot = None
            if refresh:
                self.refresh(fallback_row=self._rows.get(self.selection.channel, 0))

    def set_channel_order(self, value) -> None:
        order = 'number' if value == 'number' else 'provider'
        if order != self.channel_order:
            self.channel_order = order
            self._rows_snapshot = None
            self.refresh(fallback_row=self._rows.get(self.selection.channel, 0))

    def _bind_channels(self) -> None:
        projection = self.projection.update(self.repository.channels)
        native = self.native
        view = self.viewport if native is not None else None
        if projection.channels is not self._rows_snapshot or self.group != self._rows_group or view != self._rows_view:
            # Freeze mutable collections at this explicit snapshot/filter boundary.
            choices = self.channel_preferences
            collection = 'All' if self.group == BY_SOURCE else self.group
            if choices is None:
                self.channels = tuple(self.repository.channels_for(collection))
            else:
                favourites, hidden = choices
                if self.group == GROUP_HIDDEN:
                    self.channels = tuple(c for c in projection.channels if c.key in hidden)
                elif self.group == GROUP_FAVOURITES:
                    self.channels = tuple(c for c in projection.channels
                                          if c.key in favourites and c.key not in hidden)
                else:
                    self.channels = tuple(c for c in self.repository.channels_for(collection)
                                          if c.key not in hidden)
            if self.source_filter is not None:
                self.channels = tuple(c for c in self.channels
                                      if (c.key.namespace, c.key.source_id) == self.source_filter)
            self.provider_channels = self.channels
            if native is not None:
                roster = native.roster(view, view + self.span)
                self.channels = tuple(c for c in self.channels if c.key in roster and 'Hidden' not in c.groups)
            self._exact_channels = projection.by_key
            if self.by_number or self.channel_order == 'number':
                self.channels = tuple(sorted(self.channels, key=_channel_number_key))
            self._bind_rows()
            self._rows_snapshot, self._rows_group = projection.channels, self.group
            self._rows_view = view

    def _bind_rows(self):
        self._overlays = {}
        self._unprojected = set()
        self.number_limit = False
        rows = []
        if self.by_number:
            groups = {}
            for channel in self.channels:
                groups.setdefault(number_identity(channel), []).append(channel)
            product = self._current_product if self.prepared_ready else None
            native = self.native
            remaining = _FILTERED_NUMBER_BUDGET
            for number, channels in groups.items():
                members = tuple(c.key for c in channels)
                overlay = None
                if native is not None:
                    # Time-window membership only changes rows; fragment
                    # geometry already follows the exact source by interval.
                    hidden = self.channel_preferences[1] if self.channel_preferences is not None else ()
                    number_keys = native.number_members.get(number, ())
                    if any(key in hidden for key in number_keys):
                        pieces = [piece for key in number_keys if key not in hidden
                                  for piece in native.pieces.get(key, ())]
                        if len(pieces) > remaining:
                            self.number_limit = True
                            self._unprojected.update(members)
                            rows.extend((channel, (channel.key,)) for channel in channels)
                            continue
                        remaining -= len(pieces)
                        overlay = joined_schedule(pieces)
                    else:
                        overlay = native.numbers.get(number)
                elif product is not None:
                    if len(members) == 1:
                        overlay = product.single_numbers.get(members[0])
                    else:
                        overlay = product.numbers.get(number)
                        if overlay is not None and overlay.members != members:
                            size = len(overlay.observations)
                            if size > remaining:
                                self.number_limit = True
                                self._unprojected.update(members)
                                rows.extend((channel, (channel.key,)) for channel in channels)
                                continue
                            remaining -= size
                            allowed = set(members)
                            overlay = number_schedule(members, tuple(e for e in overlay.observations
                                                                     if e.channel in allowed))
                if overlay is not None:
                    self._overlays[channels[0].key] = overlay
                rows.append((channels[0], members))
            self.channels = tuple(channel for channel, _ in rows)
        else:
            rows = [(channel, (channel.key,)) for channel in self.channels]
        self._members = tuple(members for _, members in rows)
        self._rows = {}
        for row, members in enumerate(self._members):
            for key in members:
                self._rows.setdefault(key, row)

    def members(self, key):
        row = self._rows.get(key)
        return self._members[row] if row is not None else ()

    def _member_at(self, key, anchor):
        native = self.native
        if native is not None and not native.at(key, anchor):
            return next((member for member in self.members(key) if native.at(member, anchor)), key)
        return key

    def viewport_keys(self, extra=0):
        first = max(0, self.top - extra)
        last = self.top + self.rows + extra
        return tuple(key for members in self._members[first:last] for key in members)

    def _row_loaded(self, key):
        product = self._current_product
        keys = product.source.viewport_keys if product is not None else None
        return keys is None or all(member in keys for member in self.members(key))

    def at_edge(self, direction):
        row = self._rows.get(self.selection.channel)
        if not self.channels:
            return direction > 0
        return row == (0 if direction < 0 else len(self.channels) - 1)

    def channel(self, key):
        return self._exact_channels.get(key) if key in self._rows else None

    def _overlay(self, key):
        row = self._rows.get(key)
        return self._overlays.get(self.channels[row].key) if row is not None else None

    def _row_schedule(self, key):
        if not self._row_loaded(key):
            return self._empty
        overlay = self._overlay(key)
        native = self.native
        if native is not None:
            return overlay or native.channels.get(key, self._empty)
        return overlay.schedule if overlay is not None and self.prepared_ready else self._schedule(key)

    def event_action_allowed(self, event, *, watch=False):
        """Check the Guide binding before existing action validation and consent."""
        if event is None or not event.action_qualified or event.channel not in self._rows:
            return False
        if self.native is not None:
            return allows_action(self, event, watch)
        if not self.by_number:
            return True
        if event.channel in self._unprojected:
            return False
        overlay = self._overlay(event.channel)
        if not watch and len(self.members(event.channel)) > 1:
            return False
        if overlay is None:
            return True
        index = overlay.schedule.positions.get((event.id, event.start))
        return (event.start not in overlay.conflicts and index is not None
                and overlay.schedule.events[index] is event)

    def watch_channel(self):
        event = self.selected_event() if self.group_numbers else None
        if (self.by_number or self.native is not None or event is not None) and not self.event_action_allowed(event, watch=True):
            return None
        return self.channel(self.selection.channel)

    def timer_channel(self):
        event = self.selected_event() if self.group_numbers else None
        if (self.by_number or self.native is not None or event is not None) and not self.event_action_allowed(event):
            return None
        return self.channel(self.selection.channel)

    def selected_listing_conflict(self, event):
        """Use the same observed cross-source conflict as the action gate."""
        if self.native is not None and self.by_number:
            overlay = action_overlay(self, event)
        else:
            overlay = self._overlay(event.channel) if self.by_number and self.prepared_ready else None
        return overlay is not None and event.start in overlay.conflicts

    def gap_label(self, key, start, end=None):
        """Report response evidence at a pivot or throughout one drawn gap."""
        if not self.group_numbers:
            return 'no_listing'
        if not self._row_loaded(key):
            return 'guide_gap_unknown'
        product = self._current_product if self.prepared_ready else None
        delivery = product.source.delivery if product is not None else ()
        cursor, limit = start, start + 1 if end is None else end
        label = None
        members = self.members(key)
        for window in delivery:
            if window.end <= cursor:
                continue
            if cursor < window.start:
                break
            observed = window.gap_label(members)
            if label is not None and observed != label:
                break
            label, cursor = observed, window.end
            if cursor >= limit:
                return label
        return 'guide_gap_unknown'

    def _events(self, channel: ChannelKey) -> tuple[Event, ...]:
        return self._schedule(channel).events

    def _schedule(self, channel: ChannelKey) -> _Schedule | Schedule:
        if self.deferred:
            return (self._schedules.get(channel, self._empty)
                    if self.prepared_ready else self._empty)
        snapshot = self.repository.events
        if snapshot is not self._snapshot:
            grouped: dict[ChannelKey, list[Event]] = {}
            for event in snapshot:
                grouped.setdefault(event.channel, []).append(event)
            self._schedules = {key: _Schedule(events) for key, events in grouped.items()}
            self._snapshot = snapshot
        return self._schedules.get(channel, self._empty)

    def extent(self, event: Event) -> int:
        schedule = self._row_schedule(event.channel)
        index = schedule.positions.get((event.id, event.start))
        if index is not None and schedule.events[index] == event:
            return schedule.ends[index]
        if event.end is not None and event.end > event.start:
            return event.end
        schedule = self._schedule(event.channel)
        later = bisect_right(schedule.starts, event.start)
        return min(event.start + 1800, schedule.starts[later]
                   if later < len(schedule.starts) else event.start + 1800)

    def _selected_index(self, schedule):
        return selection_index(schedule, self.selection, self._schedule)

    def selected_event(self) -> Event | None:
        if self.selection.channel is None or self.selection.event_id is None:
            return None
        key = self.selection.channel
        if key not in self._rows:
            return None
        schedule = self._row_schedule(key)
        index = self._selected_index(schedule)
        return schedule.events[index] if index is not None else None

    def _at(self, channel: ChannelKey, anchor: int) -> None:
        if self.timeline_limit is not None and not self.repository.horizon[0] <= anchor < self.repository.horizon[1]:
            self.selection = Selection(channel, None, anchor)
            return
        schedule = self._row_schedule(channel)
        # Most recent start wins navigation at an overlap, without hiding others.
        index = next(schedule.overlapping(anchor, anchor + 1, reverse=True), None)
        event = schedule.events[index] if index is not None else None
        self.selection = Selection(event.channel if event else self._member_at(channel, anchor),
                                   event.id if event else None, anchor,
                                   event.start if event else None)

    def _clamp_time(self, value: int) -> int:
        start, end = self.repository.horizon
        return max(start, min(value, end - 1))

    def _reveal(self) -> None:
        self._reveal_time(self.selection.anchor)

    def _reveal_time(self, anchor) -> None:
        if not self.viewport <= anchor < self.viewport + self.span:
            self.viewport = anchor - anchor % 1800
        start, end = self.repository.horizon
        self.viewport = max(start, min(self.viewport, end - self.span))

    def vertical(self, direction: int) -> None:
        if not self.channels:
            return
        key = self.selection.channel
        current = self._rows.get(key, 0)
        index = max(0, min(current + direction, len(self.channels) - 1))
        if index != current or key not in self._rows:
            self._at(self.channels[index].key, self.selection.anchor)
        self._reveal_row(index)

    def _reveal_row(self, index):
        self.top = max(0, min(self.top, index))
        if index >= self.top + self.rows:
            self.top = index - self.rows + 1

    def focus_channel(self, key: ChannelKey) -> bool:
        # Keep the visible time window and pivot; do not tune or fetch.
        index = self._rows.get(key)
        if index is None:
            return False
        if index != self._rows.get(self.selection.channel):
            self._at(key, self.selection.anchor)
        self._reveal_row(index)
        return True

    def page(self, direction: int) -> None:
        """Move the viewport a page, keeping the UTC anchor and screen row."""
        top = self.top
        self.vertical(direction * self.rows)
        self.top = max(0, min(top + direction * self.rows, len(self.channels) - self.rows))

    def continues_right(self) -> bool:
        if self.selection.event_id is None:
            return False
        schedule = self._row_schedule(self.selection.channel)
        index = self._selected_index(schedule)
        return index is not None and schedule.starts[index] < self.viewport+self.span < schedule.ends[index]

    def pan_right_continuation(self) -> bool:
        """Pan exactly one tick without re-resolving an overlapping airing."""
        next_view = self.viewport + 1800
        if not self.continues_right() or next_view + self.span > self.repository.horizon[1]:
            return False
        self.viewport = next_view
        self.selection = replace(self.selection, anchor=max(self.selection.anchor, next_view))
        if self.native is not None:
            self.refresh(keep_view=True)
        return True

    def shift_slot(self, direction: int, first: int, limit: int) -> bool:
        """Slide the clock once, even when some visible listings are not loaded."""
        if direction not in (-1, 1):
            return False
        target = self.viewport + direction * SLOT
        if self._focus_bypassed_airing(direction, first, limit):
            self.timeline_limit = limit
            return True
        if not first <= target < limit:
            return False
        self.timeline_limit = limit
        self.restore_slot(target, min(limit-1, max(target, self.selection.anchor + direction*SLOT)))
        return True

    def _focus_bypassed_airing(self, direction: int, first: int, limit: int) -> bool:
        """Visit a visible neighbour before panning away from a short listing."""
        current = self.selected_event()
        if current is None:
            return False
        schedule = self._row_schedule(current.channel)
        index = self._selected_index(schedule) + direction
        if not 0 <= index < len(schedule.events):
            return False
        item = schedule.events[index]
        loaded_start, loaded_end = self.repository.horizon
        begin = max(first, self.viewport, loaded_start, schedule.starts[index])
        end = min(limit, self.viewport + self.span, loaded_end, schedule.ends[index])
        if begin >= end:
            return False
        anchor = self.selection.anchor
        step = anchor + direction * SLOT
        # Test the real interval, not its clipped pixel width. A normal show
        # continuing off the screen is not suddenly a short programme.
        neighbour = begin if direction > 0 else end - 1
        shares_slot = neighbour // SLOT == anchor // SLOT
        skipped = schedule.ends[index] <= step if direction > 0 else schedule.starts[index] > step
        if not (shares_slot or skipped):
            return False
        self.selection = Selection(item.channel, item.id, neighbour, item.start)
        return True

    def restore_slot(self, viewport: int, anchor: int, *, keep=False) -> None:
        self.viewport = viewport
        key = self.selection.channel
        start, end = self.repository.horizon
        if self.native is not None and start <= anchor < end:
            self.refresh(anchor, fallback_row=self._rows.get(key, self.top), keep_view=True)
        elif key is not None and start <= anchor < end:
            if not (keep and anchor == self.selection.anchor and self.selected_event() is not None):
                self._at(key, anchor)
        else:
            self.selection = Selection(key, None, anchor)

    def horizontal(self, direction: int) -> bool:
        """Move or pan locally; True means a continuation needs data to the right."""
        key = self.selection.channel
        if key is None:
            return False
        schedule = self._row_schedule(key)
        events = schedule.events
        selected = self.selected_event()
        if direction > 0 and self.continues_right():
            return not self.pan_right_continuation()
        if selected is not None:
            index = self._selected_index(schedule) + direction
        elif direction > 0:
            index = bisect_right(schedule.starts, self.selection.anchor)
        else:
            ended = bisect_right(schedule.end_times, self.selection.anchor) - 1
            index = schedule.last_ended[ended] if ended >= 0 else -1
        event = events[index] if 0 <= index < len(events) else None
        if event is not None:
            # Stay in this viewport when the neighbour is already visible as
            # a continuation, instead of scrolling to its off-screen start.
            start = self.viewport if schedule.starts[index] < self.viewport < schedule.ends[index] else schedule.starts[index]
            anchor = self._clamp_time(start)
            self.selection = Selection(event.channel, event.id, anchor, event.start)
        else:
            self._at(key, self._clamp_time(self.selection.anchor + direction * 1800))
        entered_inside = event is not None and schedule.starts[index] < self.viewport + self.span
        if self.native is not None:
            self.refresh(fallback_row=self._rows.get(key, self.top))
        else:
            self._reveal()
        return direction > 0 and entered_inside and self.continues_right() and not self.pan_right_continuation()

    def jump(self, timestamp: int) -> None:
        anchor = self._clamp_time(timestamp)
        if self.native is not None:
            self.viewport = anchor - anchor % SLOT
            self.refresh(anchor, fallback_row=self.top)
            return
        if self.selection.channel is not None:
            self._at(self.selection.channel, anchor)
        else:
            self.selection = Selection(None, None, anchor)
        self.viewport = anchor - anchor % 1800
        self._reveal()

    def focus_event(self, event: Event, *, visible=False, reveal_source=False, fragment_start=None) -> bool:
        """Explicit search-to-guide selection by complete airing identity.

        Reject removed/filtered/out-of-horizon airings without changing position.
        In an overlap, don't re-resolve by time and accidentally choose a sibling.
        A displayed mouse hit anchors at the visible edge of a continuing airing.
        """
        row = self._rows.get(event.channel)
        schedule = self._row_schedule(event.channel)
        fragments = getattr(schedule, 'fragments', None)
        if row is not None and fragments is not None:
            anchor = focus_fragment(schedule, event, self.viewport, self.span, visible, fragment_start)
            if anchor is not None:
                self.selection = Selection(event.channel, event.id, self._clamp_time(anchor), event.start)
                self._reveal_row(row)
                self.refresh(fallback_row=row)
                return True
        if row is None and not (reveal_source and self.native is not None and not visible):
            return False
        index = schedule.positions.get((event.id, event.start))
        if index is None or schedule.events[index].channel != event.channel:
            if not (reveal_source and not visible and (self.by_number or self.native is not None)):
                return False
            exact = self._schedule(event.channel)
            index = exact.positions.get((event.id, event.start))
            begin, end = self.repository.horizon
            if (index is None or exact.events[index] is not event or event.start >= end
                    or exact.ends[index] <= begin):
                return False
            self.set_group(BY_SOURCE)
            return self.focus_event(event)
        current = schedule.events[index]
        if not self._in_horizon(current):
            return False
        anchor = max(current.start, self.viewport) if visible else current.start
        if visible and (anchor >= self.viewport + self.span or anchor >= self.extent(current)):
            return False
        self.selection = Selection(current.channel, current.id, self._clamp_time(anchor), current.start)
        self._reveal_row(row)
        self._reveal()
        return True

    def _in_horizon(self, event):
        start, end = self.repository.horizon
        return event.start < end and self.extent(event) > start

    def focus_cell(self, channel: ChannelKey, event_id: str | None, start: int, event_start=None) -> bool:
        """Resolve a displayed hit by exact airing ID (or a genuine gap)."""
        if channel not in self._rows:
            return False
        schedule = self._row_schedule(channel)
        if event_id is not None:
            if event_start is not None:
                indices = (getattr(schedule, 'fragments', None) or {}).get((channel, event_id, event_start), ())
                return any(schedule.starts[index] == start and
                           self.focus_event(schedule.events[index], visible=True, fragment_start=start)
                           for index in indices)
            index = schedule.positions.get((event_id, start))
            return (index is not None and schedule.events[index].channel == channel
                    and self.focus_event(schedule.events[index], visible=True))
        anchor = self._clamp_time(start)
        if self.native is not None and not any(self.native.at(member, anchor) for member in self.members(channel)):
            return False
        if next(schedule.overlapping(anchor, anchor + 1), None) is not None:
            return False
        self.selection = Selection(self._member_at(channel, anchor), None, anchor)
        self.refresh()
        return True

    def bookmark(self) -> tuple[str, Selection, int, int]:
        return self.group, self.selection, self.top, self.viewport

    def restore_bookmark(self, bookmark: tuple[str, Selection, int, int]) -> None:
        self.group, self.selection, self.top, self.viewport = bookmark
        self.refresh()

    def refresh(self, anchor: int | None = None, *, fallback_row=0, fallback_members=(), keep_view=False) -> None:
        """Rebind an accepted repository snapshot without merging channel IDs.

        Keep the exact selected airing when its identity and viewing anchor are
        still valid; otherwise resolve at the intended time on an eligible key.
        No network, cache or GUI work belongs in this controller.
        """
        if anchor is not None and type(anchor) is not int:
            raise ValueError("anchor must be integer UTC seconds")
        previous = self.selection
        target = self._clamp_time(previous.anchor if anchor is None else anchor)
        members = fallback_members or self.members(previous.channel)
        if self.group not in self.groups:
            self.group = "All"
        if self.native is not None and not keep_view:
            self._reveal_time(target)
        self._bind_channels()
        key = self._eligible_member(previous.channel, members)
        row = self._rows.get(key)
        if row is None:
            row = max(0, min(fallback_row, len(self.channels) - 1))
            key = self.channels[row].key if self.channels else None
        current = self.selected_event() if key == previous.channel else None
        if key is None:
            self.selection = Selection(None, None, target)
        elif (current is not None and target == previous.anchor
              and current.start <= target < self.extent(current)):
            self.selection = Selection(key, current.id, target, current.start)
        else:
            self._at(key, target)
        self.top = max(0, min(self.top, row, max(0, len(self.channels) - self.rows)))
        if row >= self.top + self.rows:
            self.top = row - self.rows + 1
        if not keep_view:
            self._reveal()

    def _eligible_member(self, key, members):
        return key if key in self._rows else next((member for member in members if member in self._rows), None)

    def set_group(self, group: str) -> None:
        if group not in self.groups:
            raise ValueError("Unknown local group")
        previous = self.selection
        members = self.members(previous.channel)
        self.group = group
        self._bind_channels()
        key = self._eligible_member(previous.channel, members)
        if key is None:
            key = self.channels[0].key if self.channels else None
        if key is None:
            self.selection = Selection(None, None, self.selection.anchor)
        else:
            if key != previous.channel or self.selected_event() is None:
                self._at(key, previous.anchor)
        index = self._rows.get(key, 0) if key is not None else 0
        self.top = max(0, min(self.top, index, max(0, len(self.channels) - self.rows)))
        if index >= self.top + self.rows:
            self.top = index - self.rows + 1

    def _row_cells(self, index: int, budget: int) -> tuple[list[Cell], int]:
        """Bound both output and candidate work; pin selection before iteration."""
        if budget <= 0:
            self.truncated = True
            return [], 0
        key = self.channels[index].key
        schedule = self._row_schedule(key)
        left = self.viewport
        known_left = max(left, self.repository.horizon[0])
        right = min(left + self.span, self.repository.horizon[1])
        if known_left >= right:
            return [], 0
        result: list[Cell] = []
        native = self.native
        members = self.members(key)
        row_selected = index == self._rows.get(self.selection.channel)
        selected = self._selected_index(schedule) if row_selected and self.selection.event_id is not None else None
        pin = (selected if selected is not None and schedule.starts[selected] < right
               and schedule.ends[selected] > known_left else None)

        def gap_parts(start, end):
            return native.gaps(members, start, end) if native is not None else ((start, end),)

        def cell(start, end, event=None, lane=0, chosen=False, overflow=False):
            title = (event.title + (" [?]" if event.end is None else "") if event is not None
                     else text(self.strings, self.gap_label(key, start, end)))
            if overflow:
                title = text(self.strings, 'overlapping_listings')
            identity = event.channel if event else self._member_at(self.selection.channel if row_selected else key, start)
            return Cell(identity, event.id if event else None, index - self.top,
                        (max(known_left, start) - left) / self.span,
                        (min(right, end) - max(known_left, start)) / self.span, lane, title,
                        start, end, chosen,
                        start < left, end > right, overflow,
                        event.start if event is not None and getattr(schedule, 'fragments', None) is not None else None)

        if pin is not None:
            result.append(cell(schedule.starts[pin], schedule.ends[pin], schedule.events[pin], chosen=True))
        elif (row_selected and self.selection.event_id is None
              and known_left <= self.selection.anchor < right):
            at = bisect_right(schedule.starts, self.selection.anchor)
            start = max(known_left, schedule.prefix_max[at - 1] if at else known_left)
            end = min(right, schedule.starts[at] if at < len(schedule.starts) else right)
            for start, end in gap_parts(start, end):
                if start <= self.selection.anchor < end:
                    result.append(cell(start, end, chosen=True))
                    break

        def gap(start, end):
            for begin, stop in gap_parts(start, end):
                if any(c.selected and c.event_id is None and c.start == begin and c.end == stop
                       for c in result):
                    continue
                if len(result) >= budget:
                    self.truncated = True
                    break
                result.append(cell(begin, stop))

        cursor = known_left
        lane_end = [known_left, known_left]
        lane_one: int | None = None
        matches = schedule.overlapping(known_left, right)
        exhausted = False
        visited = 0
        for _ in range(budget):
            event_index = next(matches, None)
            if event_index is None:
                exhausted = True
                break
            visited += 1
            event = schedule.events[event_index]
            start, end = schedule.starts[event_index], schedule.ends[event_index]
            if start > cursor:
                # Prefer an actual airing over a gap when only one slot remains.
                if len(result) + 1 < budget or event_index == pin:
                    gap(cursor, start)
                else:
                    self.truncated = True
            cursor = max(cursor, end)
            if event_index == pin:
                lane_end[0] = max(lane_end[0], min(right, end))
                continue
            free_zero = (max(left, start) >= lane_end[0] and
                         (pin is None or end <= schedule.starts[pin] or start >= schedule.ends[pin]))
            lane = 0 if free_zero else 1
            if lane == 1 and max(left, start) < lane_end[1]:
                # Chronological insertion means only the last lane-1 cell can
                # overlap. Unioning it cannot collide with another lane-1 cell.
                assert lane_one is not None  # A busy lane has a materialized cell.
                previous = result[lane_one]
                result[lane_one] = cell(previous.start, max(previous.end, end),
                                        lane=1, overflow=True)
            elif len(result) < budget:
                result.append(cell(start, end, event, lane))
                if lane == 1:
                    lane_one = len(result) - 1
            else:
                self.truncated = True
                break
            lane_end[lane] = max(lane_end[lane], min(right, end))
        else:
            exhausted = next(matches, None) is None
            if not exhausted:
                self.truncated = True
        if exhausted and cursor < right:
            gap(cursor, right)
        return result, max(visited, len(result))

    def cells(self, overscan: int = 1) -> tuple[Cell, ...]:
        """Reserve a fair share for every visible row, then spend on overscan.

        Each row visits at most its share of candidates plus one lookahead.
        Selection is materialized first, even if it lies beyond that prefix.
        The returned order is channel/time/lane, independent of priority order.
        """
        result = []
        self.truncated = False
        remaining = self.max_cells
        visible = list(range(self.top, min(len(self.channels), self.top + self.rows)))
        extra = []
        if overscan > 0 and visible:
            if self.top > 0:
                extra.append(self.top - 1)
            if visible[-1] + 1 < len(self.channels):
                extra.append(visible[-1] + 1)
        for indices in (visible, extra):
            for offset, index in enumerate(indices):
                share = remaining // (len(indices) - offset)
                cells, spent = self._row_cells(index, share)
                result.extend(cells)
                remaining -= spent
        return tuple(sorted(result, key=lambda c: (c.row, c.x, c.lane)))
