"""Bounded Guide acquisition policy; one window never represents all server data."""

SLOT = 1800
COMPACT_SLOTS = 4
DAY_SLOTS = 48
DAY_BATCH = 21600
DAY_EVENT_LIMIT = 24000
DAY_SECONDS = SLOT * DAY_SLOTS
MIB = 1024 * 1024
RESPONSE_LIMITS = {'low': 4 * MIB, 'standard': 12 * MIB, 'large': 16 * MIB}
DEFAULT_RESPONSE_PRESET = 'standard'


def response_preset(value):
    return value if type(value) is str and value in RESPONSE_LIMITS else DEFAULT_RESPONSE_PRESET


def valid_slots(slots):
    return type(slots) is int and (1 <= slots <= COMPACT_SLOTS or slots == DAY_SLOTS)


def valid_duration(duration):
    return type(duration) is int and duration in (SLOT, DAY_BATCH)


def guide_batches(start, slots):
    if not valid_slots(slots):
        raise ValueError('invalid guide window')
    duration = DAY_BATCH if slots == DAY_SLOTS else SLOT
    return range(start, start + slots * SLOT, duration), duration


def refresh_interval(value):
    return {'0': 0, '6': 6*3600, '12': 12*3600, '24': DAY_SECONDS}.get(
        value if type(value) is str else '', DAY_SECONDS)
