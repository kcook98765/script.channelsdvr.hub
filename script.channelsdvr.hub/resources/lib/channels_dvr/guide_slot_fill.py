"""One read-only, exact half-hour acquisition on an eligible Guide idle tick."""
from uuid import uuid4

from .artwork import ArtBuilder
from .guide_delivery import GuideDelivery
from .guide_disk_cache import MAX_ROWS, cache_scope
from .guide_fill_store import SlotFillStore
from .guide_limits import SLOT
from .metadata_http import MetadataError
from .metadata_models import GuideChannelLookup, GuideWindowCoverage, public_channels
from .normalization import DataState

_COMPLETE = (DataState.READY, DataState.EMPTY)
_BAD_REPRESENTATION = frozenset(('content_type', 'content_encoding', 'malformed_json'))


def fill_next(cache, config, catalog, client, now, interval, preset, owner, check):
    """Claim one due slot, revalidate the expected scope, and publish atomically."""
    version, keys = catalog
    scope = cache_scope(config, {'identity_verified': True, 'version': version}, keys)
    store = SlotFillStore(cache, scope, owner, preset)
    plan = store.claim(now, interval, uuid4().hex, check)
    if plan is None:
        return None, store.progress(now), None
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
    encoded = None
    try:
        payload = client.guide_window(plan.start, duration=SLOT)
    except MetadataError as exc:
        check()
        if exc.code == 'response_too_large':
            outcome, failure = 'oversized', exc.guide_size
        else:
            outcome = 'malformed' if exc.code in _BAD_REPRESENTATION else 'transport'
    else:
        check()
        result = lookup.display_window(payload, plan.start, duration=SLOT, art=art, coverage=coverage)
        if client.verify_status() != status:
            raise ValueError('Guide identity changed')
        check()
        window = GuideDelivery.from_rows(plan.start, SLOT, coverage, visible)
        events = tuple(e for e in result.items if e.channel in visible and
                       e.channel not in window.suppressed and e.end is not None)
        delivered = {(key.source_id, key.channel_id) for key in window.delivered - window.suppressed}
        counts = dict(result.counts)
        if result.state not in (*_COMPLETE, DataState.PARTIAL):
            outcome = 'malformed'
        elif counts['conflicts']:
            outcome = 'partial'
        elif len(events) > MAX_ROWS:
            outcome = 'oversized'
        elif (result.state is DataState.PARTIAL or window.suppressed or
              (payload and window.delivered != visible)):
            outcome = 'partial'
        elif events:
            outcome = 'listings'
        else:
            outcome = 'row_gap' if payload else 'known_empty'
        if ((events and not counts['conflicts'] and outcome in ('listings', 'partial'))
                or outcome in ('known_empty', 'row_gap')):
            encoded = cache.encode_rows(plan.start, plan.start+SLOT, events, now, check,
                                        art=art.freeze(), delivery=(window,))
        store.finish(plan, now, outcome, check, encoded=encoded, delivered=delivered)
        return plan.start, store.progress(now), failure
    store.finish(plan, now, outcome, check)
    return plan.start, store.progress(now), failure
