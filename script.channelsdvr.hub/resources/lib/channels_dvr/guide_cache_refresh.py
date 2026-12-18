"""Advance one bounded six-hour block on an admitted read-only client."""
from .artwork import ArtBuilder
from .guide_disk_cache import BLOCK, MAX_ROWS, cache_scope
from .guide_limits import DAY_SECONDS, SLOT
from .metadata_http import MetadataError
from .metadata_models import guide_window, public_channels
from .normalization import DataState

_OK = (DataState.READY, DataState.EMPTY)


def refresh_one(cache, config, client, now, *, interval=DAY_SECONDS, check=lambda: None, preferred=None):
    """One cancellable unit, at most 16 reads; no timer or UI ownership."""
    check()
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

    art = ArtBuilder()

    def rows(start, duration):
        check()
        payload = client.guide_window(start, duration=duration)
        check()
        normalized = guide_window(payload, full.items, client.namespace, start,
                                  duration=duration, art=art, require_station=True,
                                  quarantined=full.quarantined)
        if normalized.state not in _OK:
            raise ValueError('guide range incomplete')
        return tuple(e for e in normalized.items if e.channel in visible)

    try:
        events = rows(block, BLOCK)
    except MetadataError as exc:
        if exc.code != 'response_too_large':
            raise
        events = []
        for start in range(block, block+BLOCK, SLOT):
            batch = rows(start, SLOT)
            if len(events)+len(batch) > MAX_ROWS:
                raise ValueError('guide block exceeded row budget')
            events.extend(batch)
    check()
    if client.verify_status() != status:
        raise ValueError('guide identity changed')
    check()
    cache.publish_block(scope,block,events,now,check,art=art.freeze())
    return scope, block


class IdleGuideCache:
    """Optional foreground-only warmer. Kodi objects never cross to its thread."""
    def __init__(self, factory=None):
        self._factory = factory
        self._thread = None
        self._stop = None
        self._next = 0.0
        self._config = None
        self._days = None
        self.status = 'off'

    @property
    def active(self):
        return (self._thread is not None and self._thread.is_alive()
                and self._stop is not None and not self._stop.is_set())

    def cancel(self):
        if self._stop is not None:
            self._stop.set()

    def tick(self, tick, config, profile, now, interval, days=14):
        from threading import Event, Thread
        from .guide_disk_cache import GuideDiskCache
        if config != self._config or days != self._days:
            self.cancel()
            self._config, self._days = config, days
            self._next = 0.0
        if config is None:
            self.cancel()
            self.status = 'off'
            return
        if self._thread is not None and self._thread.is_alive() or tick < self._next:
            return
        stop = self._stop = Event()
        # At most one range in flight; failures don't hot-loop.
        self._next = tick+10

        def check():
            if stop.is_set():
                raise ValueError('cache refresh cancelled')

        def work():
            try:
                from .live_loader import _default_client
                if not profile:
                    raise ValueError('invalid profile')
                scope, block = refresh_one(GuideDiskCache(profile,days),config,
                    (self._factory or _default_client)(config),now,interval=interval,check=check)
            except Exception:
                if not stop.is_set():
                    self.status = 'unavailable'
                    self._next = tick+300
            else:
                if not stop.is_set():
                    self.status = 'warming' if block is not None else 'current'
                    if block is None:
                        self._next = tick+300

        self._thread = Thread(target=work,name='channels-guide-archive',daemon=True)
        self._thread.start()
