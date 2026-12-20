"""Advance one bounded six-hour block on an admitted read-only client."""
from .artwork import ArtBuilder
from .guide_disk_cache import BLOCK, MAX_ROWS, cache_scope
from .guide_delivery import GuideDelivery
from .guide_limits import DAY_SECONDS, DEFAULT_RESPONSE_PRESET, SLOT
from .guide_storage_budget import StoragePaused
from .metadata_http import MetadataError
from .metadata_models import GuideChannelLookup, GuideWindowCoverage, public_channels
from .normalization import DataState

_OK = (DataState.READY, DataState.EMPTY)
# A large lineup can still have sparse schedules; count actual short airings
# before choosing a request size, never infer coverage from the channel count.
_PROBE_LINEUP = 4_000


def refresh_one(cache, config, client, now, *, interval=DAY_SECONDS, check=lambda: None, preferred=None):
    """One cancellable unit, at most 16 reads; no timer or UI ownership."""
    check()
    cache.require_storage()
    cache.prune_expired(now, check)
    status = client.verify_status()
    if not isinstance(status, dict) or status.get('identity_verified') is not True:
        raise ValueError('guide identity not verified')
    check()
    payload = client.public_channels()
    full = public_channels(payload, client.namespace, include_hidden=True, quarantine_conflicts=True)
    shown = public_channels(payload, client.namespace, quarantine_conflicts=True)
    if full.state not in _OK or shown.state not in _OK:
        raise ValueError('guide lineup incomplete')
    visible = {c.key for c in shown.items}
    scope = cache_scope(config, status, visible)
    if not visible and full.quarantined:
        return scope, None
    block = cache.next_block(scope, now, interval, preferred=preferred)
    if block is None:
        return scope, None

    lookup = GuideChannelLookup.from_channels(full.items, client.namespace, full.quarantined)
    delivery = {}

    def rows(start, duration, art):
        check()
        payload = client.guide_window(start, duration=duration)
        check()
        coverage = GuideWindowCoverage()
        normalized = lookup.display_window(payload, start, duration=duration, art=art, coverage=coverage)
        if normalized.state not in _OK:
            raise ValueError('guide range incomplete')
        delivery[start] = GuideDelivery.from_rows(start, duration, coverage, visible)
        return tuple(e for e in normalized.items if e.channel in visible)

    def compact(first, art):
        # Long programmes overlap neighboring slots. Charge only distinct
        # airings to the block budget, without accepting contradictory repeats.
        unique = {}

        def add(batch):
            for event in batch:
                key = event.channel, event.id, event.start
                old = unique.get(key)
                if old is not None:
                    if (old.end, old.title, old.description) != (event.end, event.title, event.description):
                        raise ValueError('conflicting guide row')
                    continue
                if len(unique) >= MAX_ROWS:
                    raise ValueError('guide block exceeded row budget')
                unique[key] = event

        if first is not None:
            add(first)
        for start in range(block + (SLOT if first is not None else 0), block+BLOCK, SLOT):
            add(rows(start, SLOT, art))
        return tuple(unique.values())

    first = None
    probe_art = ArtBuilder()
    dense = False
    if len(visible) >= _PROBE_LINEUP:
        first = rows(block, SLOT, probe_art)
        # Only charge known short airings to our density estimate: thousands
        # of multi-hour programmes can still fit as distinct rows in one block.
        ended = sum(event.end is not None and event.end <= block + SLOT for event in first)
        dense = ended * (BLOCK // SLOT) >= MAX_ROWS
    art = ArtBuilder()
    if dense:
        art = probe_art
        events = compact(first, art)
    else:
        try:
            events = rows(block, BLOCK, art)
        except MetadataError as exc:
            if exc.code != 'response_too_large':
                raise
            art = probe_art
            events = compact(first, art)
    check()
    if client.verify_status() != status:
        raise ValueError('guide identity changed')
    check()
    cache.publish_block(scope,block,events,now,check,art=art.freeze(),delivery=tuple(delivery.values()))
    return scope, block


class IdleGuideCache:
    """Optional foreground-only warmer. Kodi objects never cross to its thread."""
    def __init__(self, factory=None, *, guide_sync=None):
        self._factory = factory
        self._guide_sync = guide_sync
        self._thread = None
        self._stop = None
        self._next = 0.0
        self._binding = None
        self._size_failure = None
        self._storage_report = None
        self._fill_catalog = None
        self.fill_progress = None
        self._fill_owner = None
        self.status = 'off'

    @property
    def active(self):
        return self.busy and not self._stop.is_set()

    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def size_failure(self, config, preset):
        failure = self._size_failure
        if failure is not None and failure[:2] == (config, preset):
            return failure[2]

    def storage_report(self, config, profile, mode):
        report = self._storage_report
        if report is not None and report[:3] == (config, profile, mode):
            return report[3]

    def cancel(self):
        if self._stop is not None:
            self._stop.set()

    def tick(self, tick, config, profile, now, interval, days=14, *, guide_preset=DEFAULT_RESPONSE_PRESET,
             storage_mode='auto', fill_catalog=None):
        from threading import Event, Thread
        from uuid import uuid4
        from .guide_disk_cache import GuideDiskCache
        from .guide_slot_fill import fill_next
        binding = config, profile, days, guide_preset, storage_mode
        old_catalog = self._fill_catalog
        changed_catalog = (old_catalog is None or fill_catalog is None
                           or old_catalog[0] != fill_catalog[0] or old_catalog[1] is not fill_catalog[1])
        if binding != self._binding or changed_catalog and (old_catalog is not None or fill_catalog is not None):
            self.cancel()
            self._binding = binding
            self._size_failure = None
            self._storage_report = None
            self.fill_progress = None
            self._fill_catalog = fill_catalog
            self._next = 0.0
        if config is None:
            self.cancel()
            self.status = 'off'
            return
        if self.busy or tick < self._next:
            return
        if self._fill_owner is None and fill_catalog is not None:
            self._fill_owner = uuid4().hex
        owner = self._fill_owner
        stop = self._stop = Event()
        # At most one range in flight; failures don't hot-loop.
        self._next = tick+10

        def check():
            if stop.is_set():
                raise ValueError('cache refresh cancelled')

        def report_attempt(attempt, stage, *, retry=None):
            if self._guide_sync is not None and not stop.is_set():
                self._guide_sync.idle(attempt, stage, retry=retry)

        def work():
            cache = None
            pause = ''
            try:
                from .live_loader import _default_client
                if not profile:
                    raise ValueError('invalid profile')
                cache = GuideDiskCache(profile, days, storage_mode=storage_mode)
                client = (self._factory(config) if self._factory else
                          _default_client(config, guide_preset=guide_preset, check=check))
                progress = size = None
                if fill_catalog is None:
                    _, block = refresh_one(cache, config, client, now, interval=interval, check=check)
                else:
                    version, channels = fill_catalog
                    catalog = version, frozenset(c.key for c in channels)
                    block, progress, size = fill_next(cache, config, catalog, client, now,
                                                     interval, guide_preset, owner, check, report=report_attempt)
            except Exception as exc:
                pause = exc.reason if isinstance(exc, StoragePaused) else ''
                if not stop.is_set():
                    size = exc.guide_size if isinstance(exc, MetadataError) else None
                    self._size_failure = (config, guide_preset, size)
                    self.status = 'storage_paused' if pause else 'unavailable'
                    self._next = tick+300
            else:
                if not stop.is_set():
                    self._size_failure = (config, guide_preset, size) if size is not None else None
                    self.fill_progress = progress
                    self.status = 'warming' if block is not None else 'current'
                    if block is None and (progress is None or progress.pending == 0):
                        self._next = tick+300
            if cache is not None and not stop.is_set():
                try:
                    report = cache.storage_status(pause)
                except (OSError, ValueError):
                    return
                if not stop.is_set():
                    self._storage_report = (config, profile, storage_mode, report)

        self._thread = Thread(target=work,name='channels-guide-archive',daemon=True)
        self._thread.start()
