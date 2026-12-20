"""One read-only, exact half-hour acquisition on an eligible Guide idle tick."""
from time import monotonic
from uuid import uuid4

from .artwork import ArtBuilder
from .guide_delivery import GuideDelivery
from .guide_disk_cache import MAX_ROWS, cache_scope
from .guide_fill_store import SlotFillStore
from .guide_limits import SLOT
from .guide_sync_report import GuideAttempt, IDLE_RESULTS, elapsed_ms
from .metadata_http import MetadataError
from .metadata_models import GuideChannelLookup, GuideWindowCoverage, public_channels
from .normalization import DataState

_COMPLETE = (DataState.READY, DataState.EMPTY)
_BAD_REPRESENTATION = frozenset(('content_type', 'content_encoding', 'malformed_json'))


def fill_next(cache, config, catalog, client, now, interval, preset, owner, check, *, report=None):
    """Claim one due slot, revalidate the expected scope, and publish atomically."""
    version, keys = catalog
    scope = cache_scope(config, {'identity_verified': True, 'version': version}, keys)
    store = SlotFillStore(cache, scope, owner, preset)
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
        return None, store.progress(now), None
    attempt = GuideAttempt()
    attempt.result = IDLE_RESULTS['preflight']
    try:
        failure = _fill_claimed(cache, config, client, now, check, version, keys, store, plan, attempt, report)
    except Exception:
        if report is not None:
            retry = 'Retry result could not be saved' if plan.stage and attempt.cache == 'write_failed' else None
            report(attempt, plan.stage, retry=retry)
        raise
    return plan.start, store.progress(now), failure


def _fill_claimed(cache, config, client, now, check, version, keys, store, plan, attempt, report):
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
        result = attempt.normalize(lookup, payload, plan.start, SLOT, art, coverage)
        if client.verify_status() != status:
            raise ValueError('Guide identity changed')
        check()
        window = GuideDelivery.from_rows(plan.start, SLOT, coverage, visible)
        events = tuple(e for e in result.items if e.channel in visible and
                       e.channel not in window.suppressed and e.end is not None)
        attempt.visible_listings = sum(e.channel in visible for e in result.items)
        delivered = {(key.source_id, key.channel_id) for key in window.delivered - window.suppressed}
        counts = dict(result.counts)
        if result.state not in (*_COMPLETE, DataState.PARTIAL):
            outcome = 'malformed'
            detail = 'data_rejected'
        elif counts['conflicts']:
            outcome = 'partial'
            detail = 'data_rejected'
        elif len(events) > MAX_ROWS:
            outcome = 'oversized'
            detail = 'row_limit'
        elif result.state is DataState.PARTIAL or window.suppressed:
            outcome = 'partial'
            detail = 'data_rejected'
        elif payload and window.delivered != visible:
            outcome = 'partial'
            detail = 'coverage_gap'
        elif events:
            outcome = detail = 'listings'
        else:
            outcome = detail = 'row_gap' if payload else 'known_empty'
        attempt.result = IDLE_RESULTS[detail]
        save_slot = ((events and not counts['conflicts'] and outcome in ('listings', 'partial'))
                     or outcome in ('known_empty', 'row_gap'))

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
            encoded = cache.encode_rows(plan.start, plan.start+SLOT, events, now, check,
                                        art=art.freeze(), delivery=(window,))
        if not store.finish(plan, now, outcome, check, encoded=encoded, delivered=delivered,
                            observed_result=observed_result):
            attempt.cache = 'superseded'
    except Exception:
        attempt.cache = 'write_failed'
        raise
    finally:
        attempt.cache_ms = elapsed_ms(started, monotonic())
    if report is not None:
        report(attempt, plan.stage, retry=retry)
    return failure
