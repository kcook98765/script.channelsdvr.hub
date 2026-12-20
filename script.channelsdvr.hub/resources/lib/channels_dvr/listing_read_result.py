"""Redacted listing diagnostics and the bounded cold Guide display projection."""

from __future__ import annotations

from .guide_limits import COMPACT_SLOTS
from .metadata_http import ChannelsMetadataClient
from .metadata_repository import (DevelopmentSnapshot, MetadataClient, GUIDE_WINDOW_COUNTS,
                                  GUIDE_WINDOW_RESULTS, _SAFE_WARNINGS)
from .models import Event
from .normalization import DataState


def _read_details(snapshot: DevelopmentSnapshot | None, client: MetadataClient | None,
                  error: str | None) -> str:
    """Closed operation outcomes and allowlisted batch evidence for Connection status."""
    lines = []
    if snapshot is not None:
        for name, batch, keys in (
                ('channels', snapshot.channels, ('raw_rows', 'accepted', 'hidden', 'quarantined_channels')),
                ('events', snapshot.events, ('completed_windows', 'requested_windows', 'delivered_windows', 'rows',
                                             'quarantined_guide_rows', 'unjoined', 'invalid_rows',
                                             'invalid_airings', 'missing_program_id', 'unknown_duration',
                                             'station_missing_rows', 'station_unqualified_rows',
                                             'unqualified_airings', 'display_only_events', 'filtered',
                                             'visible_filtered')),
                ('recordings', snapshot.recordings, ('pages', 'complete')),
                ('jobs', snapshot.jobs, ())):
            counts = dict(batch.counts)
            detail = ', '.join([f'items={len(batch.items)}']
                               + [f'{key}={counts[key]}' for key in keys if type(counts.get(key)) is int])
            lines.append(f'{name}: {batch.state.value} ({detail})')
            if name == 'events' and 'visible_lineup_entries' in counts:
                for *fields, result in GUIDE_WINDOW_COUNTS:
                    code = counts.get(result)
                    if type(code) is int and 0 <= code < len(GUIDE_WINDOW_RESULTS):
                        detail = ', '.join(f'{key}={counts[key]}' for key in fields
                                           if type(counts.get(key)) is int)
                        lines.append(', '.join(filter(None, (f'{result}={GUIDE_WINDOW_RESULTS[code]}', detail))))
                lines.append(', '.join(f'{key}={counts[key]}' for key in (
                    'visible_lineup_entries', 'visible_with_rows', 'visible_without_rows',
                    'visible_with_accepted_airings', 'visible_with_suppressed_airings')
                    if type(counts.get(key)) is int))
            warnings = ', '.join(code for code in batch.warnings if code in _SAFE_WARNINGS
                and (batch.state not in (DataState.READY, DataState.EMPTY)
                     or code == 'guide_channels_quarantined'))
            if warnings:
                lines.append(warnings)
    if type(client) is ChannelsMetadataClient:
        for receipt in client.receipts:
            # The exact transport creates these scalars from fixed operation
            # names and codes. Omit routine successful resource requests.
            if receipt['operation'] != 'verify_status' and receipt['outcome'] == 'ok':
                continue
            status = receipt['status']
            suffix = f' (HTTP {status})' if type(status) is int and 100 <= status <= 599 else ''
            lines.append(f"{receipt['operation']}: {receipt['outcome']}{suffix}")
    if error == 'worker_error' or (not lines and error is not None):
        lines.append(error)
    return '\n'.join(dict.fromkeys(lines))


def _cold_preview_events(snapshot: DevelopmentSnapshot) -> tuple[Event, ...]:
    windows = snapshot.guide_delivery
    if (snapshot.channels.state is not DataState.READY or snapshot.events.state is not DataState.PARTIAL
            or len(windows) != COMPACT_SLOTS or len(snapshot.events.items) > 32_000):
        return ()
    # A rejected row/airing with a known identity and a conflicting repeat
    # both taint that channel for this preview. All other events already passed
    # the normalizer and the exact visible-key join.
    suppressed = set().union(*(window.suppressed for window in windows))
    return tuple(Event(event.id, event.channel, event.start, event.end, event.title,
                       event.description, action_qualified=False)
                 for event in snapshot.events.items
                 if event.end is not None and event.channel not in suppressed)


