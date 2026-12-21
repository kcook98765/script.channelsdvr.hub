"""Worker-only bridge from local preview rows to a bounded Guide index."""
from __future__ import annotations

from dataclasses import field, replace
from hashlib import sha256
import json
from time import monotonic

from .artwork import MAX_REFERENCES, ArtBuilder, event_key
from .artwork_refs import cache_poster_reference
from .guide_disk_cache import BLOCK, MAX_DAYS, MAX_ROWS, MAX_SLOT_PAGE_ROWS, GuideDiskCache, browse_until, cache_scope
from .guide_delivery import GuideDelivery
from .guide_limits import COMPACT_SLOTS, SLOT
from .guide_storage_budget import StoragePaused
from .metadata_models import GuideChannelLookup, GuideWindowCoverage, merge_guide_duplicate, public_channels
from .metadata_repository import GUIDE_COMPLETE_RESULTS, GUIDE_WINDOW_COUNTS
from .normalization import DataState
from .models import ChannelKey, Event
from .python_compat import dataclass


COMPACT_ARCHIVE_MIN_CHANNELS = 4_000
_COMPACT_SLOT_MAX_AGE = 60.0
_COMPACT_ROW_LIMIT = MAX_SLOT_PAGE_ROWS
_OK = (DataState.READY, DataState.EMPTY)


@dataclass(frozen=True)
class ArchiveSource:
    profile: str
    version: str
    channels: tuple
    now: int
    days: int = MAX_DAYS
    cache_only: bool = False
    storage_mode: str = 'auto'
    viewport_keys: tuple[ChannelKey, ...] | None = None
    native_roster: bool = False


@dataclass(frozen=True)
class _VerifiedSlot:
    start: int
    observed: float
    rows: tuple
    delivery: GuideDelivery


@dataclass(frozen=True)
class CompactPreviewMemo:
    """One borrowed display receipt, not an independent source of coverage."""
    binding: tuple
    visible: frozenset
    lookup: GuideChannelLookup
    slots: tuple
    token: object = field(default_factory=object, repr=False, compare=False)


class CompactPreviewConflict(ValueError):
    """Mixed slot observations disagree; retire the old reuse token only."""


def read_page(config, source, start, check, *, delivery=None):
    """A complete window or a miss. These DTOs are display-only."""
    stop = min(start + BLOCK, browse_until(source.now,source.days))
    if stop <= start:
        return None
    keys = { (c.key.source_id, c.key.channel_id): c.key for c in source.channels }
    if not keys:
        return None
    scope = cache_scope(config, {'identity_verified': True, 'version': source.version}, keys.values())
    catalog_keys = keys
    exact = None
    if source.viewport_keys is not None:
        keys = {(key.source_id, key.channel_id): key for key in source.viewport_keys
                if keys.get((key.source_id, key.channel_id)) == key}
        exact = tuple(keys)
    cache = GuideDiskCache(source.profile, source.days, storage_mode=source.storage_mode)
    observed = [] if delivery is not None else None
    native = []
    if source.native_roster:
        stop = min(stop, start + COMPACT_SLOTS * SLOT)
        page_end = []
        rows = cache.page(scope, start, stop, source.now, check, include_art=True, fill_slots=True,
                          page_end=page_end, viewport_keys=exact, native_delivery=native)
        if rows is not None:
            stop, = page_end
    else:
        rows = cache.page(scope, start, stop, source.now, check, include_art=True, delivery=observed,
                          viewport_keys=exact)
    if rows is None and not source.native_roster and start % SLOT == 0:
        stop = min(stop, start + COMPACT_SLOTS * SLOT)
        page_end = []
        rows = cache.page(scope, start, stop, source.now, check, include_art=True,
                          delivery=observed, fill_slots=True, page_end=page_end, viewport_keys=exact)
        if rows is not None:
            stop, = page_end
    if rows is None:
        return None
    events=[]
    for i, (device, channel, program, begin, end, title, description, poster) in enumerate(rows):
        if i % 128 == 0:
            check()
        key = keys.get((device,channel))
        if key is not None:
            events.append(Event(program,key,begin,end,title,description,
                                archive_art=cache_poster_reference(poster), action_qualified=False))
    if delivery is not None:
        for begin, end, rows in observed:
            received, suppressed = set(), set()
            for device, channel, matched, unusable in rows:
                key = keys.get((device, channel))
                if key is not None:
                    if matched:
                        received.add(key)
                    if unusable:
                        suppressed.add(key)
            delivery.append(GuideDelivery(begin, end, frozenset(received), frozenset(suppressed)))
        for begin, end, verified, rows, ids in native:
            received = frozenset(catalog_keys[device, channel] for device, channel, matched, _ in rows
                                 if matched and (device, channel) in catalog_keys)
            suppressed = frozenset(catalog_keys[device, channel] for device, channel, _, unusable in rows
                                   if unusable and (device, channel) in catalog_keys)
            airings = frozenset((keys[device, channel], programme, start)
                                for device, channel, programme, start in ids if (device, channel) in keys)
            delivery.append(GuideDelivery(begin, end, received, suppressed,
                                          verified and bool(received) and not suppressed, airings))
    return tuple(events), (start, stop)


def prefer_saved_preview(config, profile, snapshot, events, check):
    """Keep a complete saved slot ahead of a damaged live response for that slot."""
    keys = {(c.key.source_id, c.key.channel_id): c.key for c in snapshot.channels.items}
    scope = cache_scope(config, {'identity_verified': True, 'version': snapshot.version}, keys.values())
    cache = GuideDiskCache(profile)
    saved = {}
    revisions = {}
    conflicts = set()
    protected = []
    expanded = False
    counts = dict(snapshot.events.counts)
    for start, fields in zip(range(*snapshot.horizon, SLOT), GUIDE_WINDOW_COUNTS):
        if counts.get(fields[-1]) in GUIDE_COMPLETE_RESULTS:
            continue
        check()
        stop = start + SLOT
        revision_facts = {}
        delivery = []
        rows = cache.page(scope, start, stop, snapshot.fetched_at, check,
                          include_art=True, complete_slot=True, revision_facts=revision_facts,
                          delivery=delivery)
        if rows is None:
            continue
        if not any(begin <= start and end >= stop and
                   {(source, channel) for source, channel, matched, unusable in observed
                    if matched and not unusable} >= keys.keys()
                   for begin, end, observed in delivery):
            continue
        wide = len(rows) > MAX_ROWS
        if (expanded or wide) and len(saved) + len(rows) + len(events) > _COMPACT_ROW_LIMIT:
            continue  # Keep a large saved window from displacing usable live rows.
        expanded = expanded or wide
        protected.append((start, stop))
        for i, (device, channel, program, begin, end, title, description, poster) in enumerate(rows):
            if i % 128 == 0:
                check()
            key = keys.get((device, channel))
            if key is None:
                continue
            identity = key, program, begin
            event = Event(program, key, begin, end, title, description,
                          archive_art=cache_poster_reference(poster), action_qualified=False)
            revision = revision_facts.get((device, channel, program, begin))
            older = revisions.get(identity)
            if ((identity in saved and saved[identity] != event)
                    or (older is not None and revision is not None and older != revision)):
                conflicts.add(identity)
            if revision is not None:
                revisions[identity] = revision
            saved.setdefault(identity, event)
    if not protected:
        return events
    output = [event for key, event in saved.items() if key not in conflicts]
    for i, event in enumerate(events):
        if i % 128 == 0:
            check()
        if (event.channel, event.id, event.start) in saved:
            continue
        if any(event.start < stop and event.end > start for start, stop in protected):
            continue
        if len(output) == _COMPACT_ROW_LIMIT:
            return events
        output.append(event)
    return tuple(output)


def adopt_archive(self, result, context):
    """Owner admission for browse-only data; never call LiveDataSession.apply."""
    from .guide_cache_policy import scroll_relevant
    from .guide_index import matches_input
    from .live_loader import RetirementBundle
    w = self.window
    src = result.index_source
    page = result.index_product
    current = self._archive_source(context.config) if context is not None else None
    if (context is not None and context.archive is result.archive and src is not None and page is not None
            and self._same_context(context) and w._metadata_loader.owns_result(result, context.receipt)
            and w._recording_ui._current_config() == context.config
            and result.archive.channels is w.repository.channels
            and w._live_session.actual_version == result.archive.version
            and current is not None and current.days == result.archive.days
            and current.profile == result.archive.profile
            and (context.row_filters is None
                 or context.row_filters == (w.guide.source_filter, w.guide.channel_preferences))
            and (src.viewport_keys is None or src.viewport_keys.issuperset(w.guide.viewport_keys()))
            and matches_input(page, src)):
        if context.rows_refresh:
            if src.horizon[0] == w.guide.repository.horizon[0]:
                return self._adopt(result, page, src)
        elif context.viewport_scroll:
            # Preserve a better current page after repeated input or reversal.
            if scroll_relevant(w.guide, src.horizon,
                               dense=len(result.archive.channels) >= COMPACT_ARCHIVE_MIN_CHANNELS):
                return self._adopt(result, page, src)
        else:
            anchor = self._staged_anchor(context, src.horizon)
            if anchor is not None:
                w._intended_anchor = anchor
                return self._adopt(result, page, src)
    token = w._metadata_loader.offer_retirement(RetirementBundle(result=result))
    if token is not None:
        size_failed = (result.guide_size is not None and context is not None
                       and context.archive is result.archive and self._same_context(context)
                       and w._metadata_loader.owns_result(result, context.receipt)
                       and w._recording_ui._current_config() == context.config)
        if size_failed:
            self.guide_size = result.guide_size
        self.result = self.context = None
        self._needs_prepare = False
        w._metadata_loader.commit_retirement(token)
        return size_failed
    return False


def compact_preview(config, source, start, client, check, memo=None, *, clock=monotonic, delivery=None):
    """Offer a candidate page/memo. The loader must use only an adopted memo."""
    stop = min(start + COMPACT_SLOTS * SLOT, browse_until(source.now, source.days))
    if (start % SLOT or not source.now - source.now % SLOT <= start < stop
            or client.namespace != config.namespace):
        return None
    check()
    status = client.verify_status()
    if (not isinstance(status, dict) or status.get('identity_verified') is not True
            or status.get('version') != source.version):
        return None
    check()
    payload = client.public_channels()
    check()
    full = public_channels(payload, client.namespace, include_hidden=True, quarantine_conflicts=True)
    visible = frozenset(c.key for c in full.items if "Hidden" not in c.groups)
    if full.state not in _OK or visible != {c.key for c in source.channels}:
        return None
    lookup = GuideChannelLookup.from_channels(full.items, client.namespace, full.quarantined)
    visible_ids = {(key.source_id, key.channel_id) for key in visible}
    # The normalizer has already validated ID and station text. Its lookup
    # distinguishes only presence; a nonempty Station A -> B repoint must not
    # reuse listings even though the full visible key set is unchanged.
    station_rows = {(r["source_id"], r["id"], "station_id" in r, r.get("station_id", ""))
                    for r in payload if (r["source_id"], r["id"]) in visible_ids}
    stations = sha256(json.dumps(sorted(station_rows), ensure_ascii=True).encode()).digest()
    binding = (config, source.profile, source.version, source.days, stations)
    reused = ({slot.start: slot for slot in memo.slots}
              if memo is not None and memo.binding == binding and memo.visible == visible
              and memo.lookup == lookup else {})
    events = {}
    slots = []
    cached_times = set()
    display = []
    windows = []
    memo_rows = posters = 0
    keep = True
    # Reserve the previous references first so retaining a slot means we can
    # reuse its exact immutable display DTO (rather than rewriting poster data).
    # Sum retained refs across all slots, including repeats of the same airing.
    now = clock()
    wanted = range(start, stop, SLOT)
    reused = {t: slot for t, slot in reused.items() if t in wanted
              and 0 <= now - slot.observed <= _COMPACT_SLOT_MAX_AGE}
    memo_posters = sum(bool(preview.archive_art) for slot in reused.values()
                       for _event, preview in slot.rows)
    for instant in wanted:
        check()
        slot = reused.get(instant)
        fresh = slot is None or not 0 <= clock() - slot.observed <= _COMPACT_SLOT_MAX_AGE
        if fresh:
            payload = client.guide_window(instant, SLOT)
            observed = clock()
            check()
            art = ArtBuilder()
            coverage = GuideWindowCoverage()
            page = lookup.display_window(payload, instant, SLOT, art=art, coverage=coverage)
            del payload
            if page.state not in _OK:
                return None
            refs = art.freeze().references
            window = GuideDelivery.from_rows(instant, SLOT, coverage, visible, page=page.items,
                                             clean=not coverage.suppressed and not full.quarantined)
            rows = ((e, None) for e in page.items if e.channel in visible)
            slot_rows = []
        else:
            cached_times.add(instant)
            observed = slot.observed
            rows = iter(slot.rows)
            window = slot.delivery
        for index, (event, preview) in enumerate(rows):
            if index % 128 == 0:
                check()
            key = (event.channel, event.id, event.start)
            saved = events.get(key)
            previous = saved[0] if saved is not None else None
            if saved is not None and merge_guide_duplicate(previous, event) is None:
                if saved[1] != fresh:
                    raise CompactPreviewConflict("compact_preview_memo_conflict")
                return None
            if saved is not None and fresh and not saved[1]:
                # Prefer fresh evidence when detecting a further disagreement.
                events[key] = event, True
            if previous is None and len(events) >= _COMPACT_ROW_LIMIT:
                return None
            memo_rows += 1
            if keep and memo_rows > _COMPACT_ROW_LIMIT:
                keep = False
                slots.clear()
                if fresh:
                    slot_rows.clear()
            if preview is None and (keep or previous is None):
                poster = (cache_poster_reference(refs.get(event_key(event)))
                          if refs and memo_posters < MAX_REFERENCES else "")
                memo_posters += bool(poster)
                preview = Event(event.id, event.channel, event.start, event.end,
                                event.title, event.description, archive_art=poster, action_qualified=False)
            if fresh and keep:
                slot_rows.append((event, preview))
            if previous is None:
                events[key] = event, fresh
                if preview.archive_art:
                    if posters < MAX_REFERENCES:
                        posters += 1
                    else:
                        preview = replace(preview, archive_art="")
                display.append(preview)
        if keep:
            slots.append(_VerifiedSlot(instant, observed, tuple(slot_rows), window) if fresh else slot)
        windows.append(window)
    check()
    if client.verify_status() != status:
        return None
    check()
    output = tuple(display), (start, stop)
    now = clock()
    # Verify age even if the candidate could not retain a new memo (for
    # example, many repeated airings). Never renew an old observation.
    if any(not 0 <= now - reused[t].observed <= _COMPACT_SLOT_MAX_AGE for t in cached_times):
        return None
    if delivery is not None:
        delivery.extend(windows)
    return (output, CompactPreviewMemo(binding, visible, lookup, tuple(slots)) if keep else None)


def fill_page(config, source, start, make_client, check, *, delivery=None):
    if len(source.channels) >= COMPACT_ARCHIVE_MIN_CHANNELS:
        result = compact_preview(config, source, start, make_client(config), check, delivery=delivery)
        return result[0] if result is not None else None
    from .guide_cache_refresh import refresh_one
    end = min(start+BLOCK,browse_until(source.now,source.days))
    cache = GuideDiskCache(source.profile, source.days, storage_mode=source.storage_mode)
    if start>=end:
        return None
    try:
        for block in range(start-start%BLOCK,end,BLOCK):
            check()
            refresh_one(cache,config,make_client(config),source.now,check=check,preferred=block)
    except StoragePaused:
        # A cache miss can still use the bounded, browse-only live preview.
        result = compact_preview(config, source, start, make_client(config), check, delivery=delivery)
        return result[0] if result is not None else None
    return read_page(config,source,start,check,delivery=delivery)
