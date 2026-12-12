"""Display-only evidence from an admitted Channels public jobs snapshot.

Never a recording action, an ownership proof, or a per-airing provider request.
"""

from types import MappingProxyType
from typing import Mapping, TypeAlias

from .models import ChannelKey
from .normalization import DataState

AiringKey: TypeAlias = tuple[ChannelKey, str, int]
Flags: TypeAlias = Mapping[AiringKey, str]
NO_FLAGS: Flags = MappingProxyType({})
_CAP = 4096


def _status(row, item, numbers):
    if (len(numbers) != 1 or row.get('failed') is not False
            or item.get('cancelled') is not False or item.get('completed') is not False
            or type(row.get('skipped')) is not bool):
        return None
    return 'guide_flag_skip' if row['skipped'] else 'guide_flag_record'


def observations(payload, catalog, jobs) -> Flags:
    """Join an exact programme ID, start second and unique full channel key.

    An unresolved multi-channel candidate is never a positive. Its named
    candidates veto a conflicting one-channel assertion for the same airing.
    Hidden channels remain in the uniqueness check. Titles are never inspected.
    """
    if (catalog.state != DataState.READY or jobs.state != DataState.READY
            or type(payload) is not list or len(payload) > _CAP):
        return NO_FLAGS
    channels: dict[str, ChannelKey | None] = {}
    for channel in catalog.items:
        channels[channel.number] = None if channel.number in channels else channel.key
    admitted: dict[AiringKey, str | None] = {}
    unscoped: set[tuple[str, int]] = set()
    for row in payload:
        item = row.get('item') if type(row) is dict else None
        if type(item) is not dict:
            continue
        programme, start = item.get('program_id'), row.get('start_time')
        if type(programme) is not str or not programme.strip() or type(start) is not int:
            continue
        numbers = row.get('channels')
        if (type(numbers) is not list or not 1 <= len(numbers) <= 32
                or any(type(number) is not str or not number for number in numbers)):
            unscoped.add((programme, start))
            continue
        status = _status(row, item, numbers)
        for number in dict.fromkeys(numbers):
            key = channels.get(number)
            if key is not None:
                airing = (key, programme, start)
                admitted[airing] = None if airing in admitted else status
    return MappingProxyType({airing: status for airing, status in admitted.items()
                             if status is not None and airing[1:] not in unscoped})
