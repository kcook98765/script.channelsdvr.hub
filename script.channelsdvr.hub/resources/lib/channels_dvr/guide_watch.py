"""Channel-only Watch hints for Guide displays without canonical listings."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from .guide_index import number_identity
from .guide_projection import ChannelProjection
from .guide_source_filter import SETTING


class WatchCatalog:
    """A status-admitted public channel read, independent of Guide events."""

    def __init__(self, snapshot, strings):
        self.version = snapshot.version
        self.fetched_at = snapshot.fetched_at
        self.channels = snapshot.channels.items
        self.strings = strings

    @cached_property
    def projection(self):
        return ChannelProjection(self.strings).update(self.channels)

    @cached_property
    def numbers(self):
        numbers = {}
        for channel in self.channels:
            if channel.key.source_id != 'ANY':
                numbers.setdefault(number_identity(channel), []).append(channel)
        return numbers


@dataclass(frozen=True)
class WatchOffer:
    catalog: WatchCatalog
    scope: tuple
    channels: tuple
    grouped: bool
    catalog_group: frozenset | None = None


def needs_channel_watch(window):
    runtime = window._guide_runtime
    guide = window.guide
    start, end = guide.repository.horizon
    return (runtime.preview_display or runtime.cached_display or not runtime.ready
            or not start <= guide.selection.anchor < end)


def offer(window):
    guide = window.guide
    session = window._live_session
    product = guide.current_product
    if product is None or product.source.owner is not session.incarnation:
        return None
    catalog = session.guide_watch_catalog()
    if catalog is None or product.source.version != catalog.version:
        return None
    key = guide.selection.channel
    shown = guide.channel(key)
    channel = catalog.projection.by_key.get(key)
    if shown is None or channel is None or shown.number != channel.number or key.source_id == 'ANY':
        return None
    source = guide.source_filter
    if source is not None and source != (key.namespace, key.source_id):
        return None
    grouped = guide.by_number and source is None
    channels = tuple(catalog.numbers[number_identity(channel)]) if grouped else (channel,)
    catalog_group = frozenset(channel.key for channel in channels) if grouped else None
    native = getattr(guide, 'native', None)
    if native is not None:
        channels = tuple(channel for channel in channels if native.at(channel.key, guide.selection.anchor))
        if not channels:
            return None
    try:
        saved_source = window.get_setting(SETTING)
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return None
    scope = (guide, product, window._route, guide.bookmark(), source, saved_source, window._guide_runtime.revision)
    return WatchOffer(catalog, scope, channels, grouped, catalog_group)
