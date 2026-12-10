"""Bounded Kodi-profile channel preferences. No server I/O."""
from hashlib import sha256
import json
import re

SETTING = 'hub_channel_preferences'
FAVOURITE = 1
HIDDEN = 2
GROUP_FAVOURITES = 'Hub favourites'
GROUP_HIDDEN = 'Hub hidden'
MAX_ITEMS = 128
MAX_BYTES = 9000
_KEY = re.compile(r'[0-9a-f]{64}')


def key_for(config, key):
    if key.namespace != config.namespace:
        return None
    return sha256(json.dumps((config.origin, key.namespace, key.source_id, key.channel_id),
                             ensure_ascii=True, separators=(',', ':')).encode('ascii')).hexdigest()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate key')
    return result


def decode(raw):
    if raw == '':
        return {}
    if type(raw) is not str or len(raw) > MAX_BYTES or not raw.isascii():
        return None
    try:
        prefs = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    if (type(prefs) is not dict or len(prefs) > MAX_ITEMS
            or not all(_KEY.fullmatch(key) and type(value) is int and value in (1, 2, 3)
                       for key, value in prefs.items())):
        return None
    return prefs


def toggle(prefs, key, flag):
    if flag not in (FAVOURITE, HIDDEN) or key is None:
        return None
    new = dict(prefs)
    value = new.get(key, 0) ^ flag
    if value:
        new[key] = value
    else:
        new.pop(key, None)
    return json.dumps(new, sort_keys=True, separators=(',', ':')) if len(new) <= MAX_ITEMS else None


def project(config, channels, prefs):
    favourites, hidden = set(), set()
    if not prefs:
        return frozenset(), frozenset()
    for channel in channels:
        flags = prefs.get(key_for(config, channel.key), 0)
        if flags & FAVOURITE:
            favourites.add(channel.key)
        if flags & HIDDEN:
            hidden.add(channel.key)
    return frozenset(favourites), frozenset(hidden)
