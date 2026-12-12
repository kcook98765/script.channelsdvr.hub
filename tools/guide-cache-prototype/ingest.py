"""Private producer proving scoped collection with the add-on's existing DTOs.

No lifecycle hook, service registration, action tokens, or production caller.
"""
from channels_dvr.metadata_http import MetadataError
from channels_dvr.metadata_models import guide_window, public_channels
from channels_dvr.normalization import DataState

from guide_store import BLOCK, MAX_BLOCKS, publish, scope_key

ACCEPTED = (DataState.READY, DataState.EMPTY)
SMALL = 1800
MAX_SPLITS = 2


def fill(client, *, origin, path, aligned_start, observed_at, blocks=MAX_BLOCKS,
         cancelled=lambda: False, pace=lambda: None, prefer_fts=True):
    """A producer for one cancellable generation. Caller owns transport admission."""
    def checkpoint():
        if cancelled():
            raise ValueError('cache fill cancelled')
    checkpoint()
    status = client.verify_status()
    if status.get('identity_verified') is not True:
        raise ValueError('guide source not admitted')
    checkpoint()
    scope = scope_key(origin, client.namespace, status['version'])
    raw_catalog = client.public_channels()
    full = public_channels(raw_catalog, client.namespace, include_hidden=True)
    shown = public_channels(raw_catalog, client.namespace)
    if full.state not in ACCEPTED or shown.state not in ACCEPTED:
        raise ValueError('guide channel catalog unavailable')
    visible = frozenset(c.key for c in shown.items)
    splits = 0

    def read(start, duration):
        checkpoint()
        pace()
        checkpoint()
        raw = client.guide_window(start, duration)
        batch = guide_window(raw, full.items, client.namespace,
                             start, duration=duration, require_station=True)
        if batch.state not in ACCEPTED:
            raise ValueError('guide range is incomplete')
        return batch.items

    def as_rows(events):
        for e in events:
            if e.channel not in visible:
                continue
            # Unknown durations are only a provisional display extent.
            yield (e.channel.source_id, e.channel.channel_id, e.id, e.start,
                   e.end if e.end is not None else e.start + SMALL, e.title, e.description[:3000])

    def generation():
        nonlocal splits
        for i in range(blocks):
            start = aligned_start + i * BLOCK
            try:
                rows = as_rows(read(start, BLOCK))
            except MetadataError as exc:
                if exc.code != 'response_too_large' or splits >= MAX_SPLITS:
                    raise
                splits += 1
                # Keep peak worker memory to one server response. The staged
                # database deduplicates overlaps across requests.
                rows = (row for offset in range(0, BLOCK, SMALL)
                        for row in as_rows(read(start+offset, SMALL)))
            yield start, rows
        checkpoint()
        if client.verify_status() != status:
            raise ValueError('guide source changed during fill')
    publish(path, scope, aligned_start, observed_at, generation(), expected_blocks=blocks,
            cancelled=cancelled, enable_fts=prefer_fts)
    return scope
