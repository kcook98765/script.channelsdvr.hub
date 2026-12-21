"""One read-only, exact half-hour acquisition on an eligible Guide idle tick."""
from collections import OrderedDict
from dataclasses import dataclass
from itertools import islice
from operator import attrgetter
from time import monotonic
from typing import Optional
from uuid import uuid4

from .artwork import ArtBuilder
from .guide_delivery import GuideDelivery
from .guide_disk_cache import MAX_ROWS, MAX_SLOT_ROWS, cache_scope
from .guide_fill_store import LISTING_OUTCOMES, NATIVE_OMISSIONS, SPARSE_EXPANDED, SPARSE_LISTINGS, SlotFillStore
from .guide_limits import SLOT
from .guide_storage_budget import StoragePaused
from .guide_sync_report import GuideAttempt, IDLE_RESULTS, elapsed_ms
from .metadata_http import MetadataError
from .metadata_models import GuideChannelLookup, GuideWindowCoverage, public_channels
from .normalization import DataState

_COMPLETE = (DataState.READY, DataState.EMPTY)
_BAD_REPRESENTATION = frozenset(('content_type', 'content_encoding', 'malformed_json'))
_STORAGE_RECHECK = 300
_MAX_PAUSED_SCOPES = 8


def _has_programme_gap(events, visible, first, stop, check):
    """Use precise half-open timings for the part of the slot still ahead."""
    ends = {}
    for index, event in enumerate(sorted(events, key=attrgetter('start'))):
        if index % 128 == 0:
            check()
        if event.end <= first:
            continue
        end = ends.get(event.channel, first)
        if event.start > end:
            return True
        ends[event.channel] = max(end, event.end)
    return len(ends) != len(visible) or any(end < stop for end in ends.values())


class StorageRetryPending(StoragePaused):
    def __init__(self, reason, next_probe):
        super().__init__(reason)
        self.next_probe = next_probe


@dataclass
class _Pause:
    reason: str
    writable: int
    free: Optional[int]
    mode: str
    next_probe: float

    def improved(self, headroom):
        return headroom is not None and (
            headroom.writable > self.writable
            or (self.free is not None and headroom.free_above_reserve >= self.free))


class IdleStorageRetries:
    """Bounded worker-local evidence per profile and verified cache scope."""
    def __init__(self):
        self._paused = OrderedDict()

    def before_claim(self, store, now, tick, check):
        key = store.cache.path, store.scope
        pause = self._paused.get(key)
        if pause is None:
            return None
        mode = store.cache.storage_mode
        if pause.mode != mode or tick >= pause.next_probe:
            check()
            pause.mode, pause.next_probe = mode, tick + _STORAGE_RECHECK
            self._paused.move_to_end(key)
            try:
                headroom = store.cache.retry_headroom()
            except Exception as exc:
                if not store.cache.interrupted_write(exc):
                    raise
                # Let the existing guarded writer recover a hot journal. A
                # failed recovery never authorizes a Guide request.
                check()
                with store.cache._open(write=True):
                    check()
                headroom = store.cache.retry_headroom()
            if headroom is not None and not pause.improved(headroom) and store.reclaim_expired(now, check):
                headroom = store.cache.retry_headroom()
            check()
            if pause.improved(headroom):
                return headroom
        raise StorageRetryPending(pause.reason, pause.next_probe)

    def failed(self, key, mode, tick, failure, probe):
        headroom = failure.retry_headroom
        writable, free = headroom.writable, failure.retry_free
        if probe is not None:
            # A transient improvement followed by another FULL must not
            # rearm every tick at the same observed high-water mark.
            writable = max(writable, probe.writable)
            if free is not None:
                free = max(free, probe.free_above_reserve + 1)
        self._paused[key] = _Pause(failure.reason, writable, free, mode, tick + _STORAGE_RECHECK)
        self._paused.move_to_end(key)
        if len(self._paused) > _MAX_PAUSED_SCOPES:
            self._paused.popitem(last=False)

    def completed(self, key):
        self._paused.pop(key, None)


def fill_next(cache, config, catalog, client, now, interval, preset, owner, check, *,
              report=None, storage_retries=None, tick=0, scope_out=None, growth=None):
    """Claim one due slot, revalidate the expected scope, and publish atomically."""
    version, keys = catalog
    scope = cache_scope(config, {'identity_verified': True, 'version': version}, keys)
    if scope_out is not None:
        scope_out.append(scope)
    store = SlotFillStore(cache, scope, owner, preset)
    key = cache.path, scope
    probe = storage_retries.before_claim(store, now, tick, check) if storage_retries is not None else None
    started = monotonic()
    try:
        plan = store.claim(now, interval, uuid4().hex, check)
    except Exception:
        if report is not None:
            attempt = GuideAttempt()
            attempt.result = 'Slot could not be claimed'
            attempt.cache = 'claim_failed'
            attempt.cache_ms = elapsed_ms(started, monotonic())
            report(attempt, None)
        raise
    if plan is None:
        return None, store.progress(now, refresh_wait=True), None
    attempt = GuideAttempt()
    attempt.recheck = plan.refresh
    attempt.result = IDLE_RESULTS['preflight']
    try:
        failure = _fill_claimed(cache, config, client, now, check, version, keys, store, plan, attempt, report,
                                observe_capacity=storage_retries is not None, growth=growth)
    except Exception as exc:
        if storage_retries is not None and isinstance(exc, StoragePaused) and exc.retry_headroom is not None:
            check()
            storage_retries.failed(key, cache.storage_mode, tick, exc, probe)
        if report is not None:
            retry = 'Retry result could not be saved' if plan.stage and attempt.cache == 'write_failed' else None
            report(attempt, plan.stage, retry=retry)
        raise
    if storage_retries is not None:
        storage_retries.completed(key)
    return plan.start, store.progress(now), failure


def _fill_claimed(cache, config, client, now, check, version, keys, store, plan, attempt, report, *,
                  observe_capacity=False, growth=None):
    status = client.verify_status()
    if not isinstance(status, dict) or status.get('identity_verified') is not True or status.get('version') != version:
        raise ValueError('Guide identity changed')
    check()
    lineup = public_channels(client.public_channels(), config.namespace, include_hidden=True, quarantine_conflicts=True)
    check()
    visible = frozenset(c.key for c in lineup.items if 'Hidden' not in c.groups)
    if lineup.state not in _COMPLETE or not visible or visible != keys:
        raise ValueError('Guide catalog changed')
    lookup = GuideChannelLookup.from_channels(lineup.items, config.namespace, lineup.quarantined)
    art = ArtBuilder()
    coverage = GuideWindowCoverage()
    failure = None
    events = delivered = ()
    save_slot = False
    extra = art_refs = None
    try:
        payload = attempt.read(client, plan.start, SLOT)
    except MetadataError as exc:
        check()
        attempt.failed_read(exc)
        if exc.code == 'response_too_large':
            outcome, failure = 'oversized', exc.guide_size
        else:
            outcome = 'malformed' if exc.code in _BAD_REPRESENTATION else 'transport'
    else:
        check()
        result = attempt.normalize(lookup, payload, plan.start, SLOT, art, coverage, archive_revisions=True)
        has_rows = bool(payload)
        del payload
        if client.verify_status() != status:
            raise ValueError('Guide identity changed')
        check()
        window = GuideDelivery.from_rows(plan.start, SLOT, coverage, visible)
        events = []
        unknown_end_channels = set()
        attempt.visible_listings = 0
        for index, event in enumerate(result.items):
            if index % 128 == 0:
                check()
            if event.channel not in visible:
                continue
            attempt.visible_listings += 1
            if event.end is None:
                unknown_end_channels.add(event.channel)
            elif event.channel not in window.suppressed:
                events.append(event)
        if unknown_end_channels:
            # The live Guide can draw these observations. A saved exact slot
            # cannot establish their duration or certify a gap on that channel.
            window = GuideDelivery(window.start, window.end, window.delivered, window.suppressed | unknown_end_channels)
        delivered = {(key.source_id, key.channel_id) for key in window.delivered - window.suppressed}
        counts = dict(result.counts)
        clean = result.state in _COMPLETE and not coverage.suppressed and not unknown_end_channels
        omitted = window.delivered != visible
        native_omissions = (clean and omitted and bool(delivered) and not lineup.quarantined
                            and not counts.get('quarantined_guide_rows') and not counts['unknown_duration'])
        saveable_delivery = clean and (not omitted or native_omissions)
        if saveable_delivery:
            attempt.visible_delivery = len(delivered), len(visible)
        if len(events) > MAX_ROWS and saveable_delivery:
            events = tuple(e for e in events if e.end > now)
        if result.state not in (*_COMPLETE, DataState.PARTIAL):
            outcome = 'malformed'
            detail = 'data_rejected'
        elif counts['conflicts']:
            outcome = 'partial'
            detail = 'data_rejected'
        elif len(events) > MAX_SLOT_ROWS or (len(events) > MAX_ROWS and not saveable_delivery):
            outcome = 'oversized'
            detail = 'row_limit'
        elif not clean:
            outcome = 'partial'
            detail = 'data_rejected'
        elif native_omissions:
            outcome = detail = NATIVE_OMISSIONS
        elif has_rows and omitted:
            outcome = 'partial'
            detail = 'coverage_gap'
        elif events:
            detail = 'listings'
            expanded = len(events) > MAX_ROWS
            sparse = _has_programme_gap(events, visible, max(plan.start, now), plan.start+SLOT, check)
            if sparse:
                outcome = SPARSE_EXPANDED if expanded else SPARSE_LISTINGS
            else:
                outcome = 'expanded' if expanded else detail
        else:
            outcome = detail = 'row_gap' if has_rows else 'known_empty'
        attempt.result = IDLE_RESULTS[detail]
        save_slot = ((events and not counts['conflicts'] and outcome in LISTING_OUTCOMES | {'partial'})
                     or outcome in ('known_empty', 'row_gap', NATIVE_OMISSIONS))

    retry = None

    def observed_result(cache_result, incomplete):
        nonlocal retry
        attempt.cache = cache_result
        if incomplete:
            retry = 'Retry exhausted' if plan.stage == 2 else 'Pending retry'
        elif plan.stage:
            retry = 'Retry succeeded'

    started = monotonic()
    try:
        encoded = None
        if save_slot:
            rows = iter(events)
            art_refs = art.freeze()
            if len(events) > MAX_ROWS:
                extra = rows
            encoded = cache.encode_rows(plan.start, plan.start+SLOT, islice(rows, MAX_ROWS), now, check,
                                        art=art_refs, delivery=(window,), revisions=True)
        if not store.finish(plan, now, outcome, check, encoded=encoded, extra=extra, art=art_refs, delivered=delivered,
                            observed_result=observed_result, observe_capacity=observe_capacity, growth=growth):
            attempt.cache = 'superseded'
    except Exception:
        attempt.cache = 'write_failed'
        raise
    finally:
        attempt.cache_ms = elapsed_ms(started, monotonic())
    if report is not None:
        report(attempt, plan.stage, retry=retry)
    return failure
