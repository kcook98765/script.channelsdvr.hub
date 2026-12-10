"""Explicit shortcuts through Kodi's in-process, profile-local Favourites API."""
import json
from types import MappingProxyType

TARGETS = MappingProxyType({'Guide': 'favourite_guide.py', 'Recordings': 'favourite_recordings.py'})
ROOT = 'special://home/addons/script.channelsdvr.hub/'


def add_shortcut(execute, view, title):
    """Add a fixed Hub shortcut only if it isn't already present."""
    filename = TARGETS.get(view)
    if filename is None:
        return 'favourite_unavailable'
    path = ROOT + filename

    def rpc(method, params):
        request = dict(jsonrpc='2.0', id=1, method=method, params=params)
        reply = json.loads(execute(json.dumps(request)))
        return reply.get('result') if isinstance(reply, dict) and 'error' not in reply else None

    def contains():
        result = rpc('Favourites.GetFavourites', {'type': 'script', 'properties': ['path']})
        if not isinstance(result, dict):
            return None
        limits = result.get('limits')
        entries = result.get('favourites', [])
        if entries is None and isinstance(limits, dict) and limits.get('total') == 0:
            entries = []
        if not isinstance(limits, dict) or not isinstance(entries, list) or limits.get('total') != len(entries):
            return None
        if not all(isinstance(row, dict) and isinstance(row.get('path'), str) for row in entries):
            return None
        return any(row['path'] in (path, 'script://' + path) for row in entries)

    try:
        existing = contains()
        if existing is True:
            return 'favourite_exists'
        # With an existing destination Kodi Omega's AddFavourite removes it.
        if existing is not False:
            return 'favourite_unavailable'
        if rpc('Favourites.AddFavourite', dict(type='script', title=title, path=path,
                                                thumbnail=ROOT + 'resources/icon.png')) != 'OK':
            return 'favourite_unavailable'
        return 'favourite_added' if contains() is True else 'favourite_unavailable'
    except (ValueError, TypeError, RuntimeError):
        return 'favourite_unavailable'
