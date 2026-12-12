"""Local Guide source preference keyed by DVR origin and namespace."""
from hashlib import sha256
import json
import re

SETTING = 'hub_guide_source'
MAX_SERVERS = 32
_TOKEN = re.compile(r'[0-9a-f]{64}')


def _digest(*parts):
    return sha256(json.dumps(parts, ensure_ascii=True).encode('ascii')).hexdigest()


def _server(config):
    return _digest(config.origin, config.namespace)


def _read(raw):
    if type(raw) is not str or not raw or len(raw) > MAX_SERVERS * 140:
        return {}
    try:
        entries = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    if (type(entries) is not dict or len(entries) > MAX_SERVERS
            or not all(_TOKEN.fullmatch(key) and type(value) is str and _TOKEN.fullmatch(value)
                       for key, value in entries.items())):
        return {}
    return entries


def match_saved(raw, config, source_ids):
    """Return the exact source key and whether a saved source is absent."""
    saved = _read(raw).get(_server(config))
    if saved is None:
        return None, False
    for source_id in source_ids:
        if _digest(source_id) == saved:
            return (config.namespace, source_id), False
    return None, True


def updated(raw, config, source):
    entries = _read(raw)
    entries.pop(_server(config), None)
    if source is not None:
        namespace, source_id = source
        if namespace != config.namespace:
            raise ValueError('Guide source belongs to another namespace')
        entries[_server(config)] = _digest(source_id)
        if len(entries) > MAX_SERVERS:
            del entries[next(iter(entries))]
    return json.dumps(entries, separators=(',', ':')) if entries else ''


def save(window, raw, config, source):
    try:
        return window.save_guide_source(updated(raw, config, source))
    except RuntimeError:
        return False
