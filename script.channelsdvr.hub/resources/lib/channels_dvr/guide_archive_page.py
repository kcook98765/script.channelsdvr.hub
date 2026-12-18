"""Worker-only bridge from local preview rows to a bounded Guide index."""
from dataclasses import replace
from time import monotonic

from .artwork import MAX_REFERENCES, ArtBuilder, event_key
from .artwork_refs import cache_poster_reference
from .guide_disk_cache import BLOCK, MAX_DAYS, MAX_ROWS, GuideDiskCache, browse_until, cache_scope
from .guide_limits import COMPACT_SLOTS, SLOT
from .metadata_models import GuideChannelLookup, public_channels
from .normalization import DataState
from .models import Event
from .python_compat import dataclass


COMPACT_ARCHIVE_MIN_CHANNELS = 4_000
_COMPACT_SLOT_MAX_AGE = 60.0
_COMPACT_ROW_LIMIT = COMPACT_SLOTS * MAX_ROWS
_OK = (DataState.READY, DataState.EMPTY)


@dataclass(frozen=True)
class ArchiveSource:
    profile: str
    version: str
    channels: tuple
    now: int
    days: int = MAX_DAYS
    cache_only: bool = False


@dataclass(frozen=True)
class _VerifiedSlot:
    start: int
    observed: float
    rows: tuple


@dataclass(frozen=True)
class CompactPreviewMemo:
    """One borrowed display receipt, not an independent source of coverage."""
    binding: tuple
    visible: frozenset
    lookup: GuideChannelLookup
    slots: tuple


def read_page(config, source, start, check):
    """A complete window or a miss. These DTOs are display-only."""
    stop = min(start + BLOCK, browse_until(source.now,source.days))
    if stop <= start:
        return None
    keys = { (c.key.source_id, c.key.channel_id): c.key for c in source.channels }
    if not keys:
        return None
    scope = cache_scope(config, {'identity_verified': True, 'version': source.version}, keys.values())
    cache = GuideDiskCache(source.profile,source.days)
    rows = cache.page(scope, start, stop, source.now, check, include_art=True)
    if rows is None:
        return None
    events=[]
    for i, (device, channel, program, begin, end, title, description, poster) in enumerate(rows):
        if i % 128 == 0:
            check()
        key = keys.get((device,channel))
        if key is not None:
            events.append(Event(program,key,begin,end,title,description,
                                archive_art=cache_poster_reference(poster)))
    return tuple(events), (start, stop)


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
            and matches_input(page, src)):
        if context.viewport_scroll:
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
        self.result = self.context = None
        self._needs_prepare = False
        w._metadata_loader.commit_retirement(token)
    return False


def compact_preview(config, source, start, client, check, memo=None, *, clock=monotonic):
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
    binding = (config, source.profile, source.version, source.days)
    reused = ({slot.start: slot for slot in memo.slots}
              if memo is not None and memo.binding == binding and memo.visible == visible
              and memo.lookup == lookup else {})
    events = {}
    slots = []
    art = ArtBuilder()
    cached_times = set()
    for instant in range(start, stop, SLOT):
        check()
        slot = reused.get(instant)
        if slot is not None and 0 <= clock() - slot.observed <= _COMPACT_SLOT_MAX_AGE:
            cached_times.add(instant)
        else:
            payload = client.guide_window(instant, SLOT)
            observed = clock()
            check()
            page = lookup.window(payload, instant, SLOT, require_station=True, art=art)
            if page.state not in _OK:
                return None
            slot = _VerifiedSlot(instant, observed, tuple(
                (e, None) for e in page.items if e.channel in visible))
        slots.append(slot)
        for index, (event, _preview) in enumerate(slot.rows):
            if index % 128 == 0:
                check()
            key = (event.channel, event.id, event.start)
            if key in events:
                if events[key][0] != event:
                    return None
            elif len(events) >= _COMPACT_ROW_LIMIT:
                return None
            else:
                events[key] = (event, instant)
    check()
    if client.verify_status() != status:
        return None
    check()
    now = clock()
    if any(slot.start in cached_times and not 0 <= now - slot.observed <= _COMPACT_SLOT_MAX_AGE
           for slot in slots):
        return None
    refs = art.freeze().references
    # Keep sanitized refs in the memo, never provider URLs with queries or
    # embedded credentials. The view receives the same browse-only Event DTOs as
    # disk previews. Bound the memo by all slot rows (including repeated airings).
    keep = sum(len(slot.rows) for slot in slots) <= _COMPACT_ROW_LIMIT
    next_slots = []
    display = []
    posters = 0
    for slot in slots:
        new = []
        for index, (event, preview) in enumerate(slot.rows):
            if index % 128 == 0:
                check()
            if preview is None:
                poster = (cache_poster_reference(refs.get(event_key(event))) if refs else "")
                preview = Event(event.id, event.channel, event.start, event.end,
                                event.title, event.description, archive_art=poster)
                if keep:
                    new.append((event, preview))
            if events[(event.channel, event.id, event.start)][1] == slot.start:
                if preview.archive_art:
                    if posters < MAX_REFERENCES:
                        posters += 1
                    else:
                        preview = replace(preview, archive_art="")
                display.append(preview)
        if keep:
            next_slots.append(slot if slot.start in cached_times else
                              _VerifiedSlot(slot.start, slot.observed, tuple(new)))
    check()
    return ((tuple(display), (start, stop)),
            CompactPreviewMemo(binding, visible, lookup, tuple(next_slots)) if keep else None)


def fill_page(config, source, start, make_client, check):
    if len(source.channels) >= COMPACT_ARCHIVE_MIN_CHANNELS:
        result = compact_preview(config, source, start, make_client(config), check)
        return result[0] if result is not None else None
    from .guide_cache_refresh import refresh_one
    end = min(start+BLOCK,browse_until(source.now,source.days))
    cache = GuideDiskCache(source.profile,source.days)
    if start>=end:
        return None
    for block in range(start-start%BLOCK,end,BLOCK):
        check()
        refresh_one(cache,config,make_client(config),source.now,check=check,preferred=block)
    return read_page(config,source,start,check)
