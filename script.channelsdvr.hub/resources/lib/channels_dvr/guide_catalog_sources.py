"""Display-only hints from metadata already admitted for this DVR catalogue."""
from collections import defaultdict

SETTING = 'guide_match_sources'


def _name(channel):
    name = channel.name
    if type(name) is not str or not 0 < len(name) <= 128:
        return ''
    name = ' '.join(name.split()).casefold()
    return name if any(c.isalpha() for c in name) else ''


def logo_hint(value):
    # Exact comparison only. Do not follow, decode, save or display this URL.
    return value if (type(value) is str and 0 < len(value) <= 2048
                     and value.startswith(('http://', 'https://', '/'))) else ''


def _other(sources, own):
    # Each indexed group includes the row itself. Ambiguity never wins.
    if len(sources) == 2 and own in sources:
        return next(source for source in sources if source != own)
    return ''


def infer(channels, logos):
    names, pairs = defaultdict(set), defaultdict(set)
    for c in channels:
        name = _name(c)
        if not name:
            continue
        source = c.key.namespace, c.key.source_id
        names[(source[0], name)].add(source[1])
        if logo := logos.get(c.key):
            pairs[(source[0], name, logo)].add(source[1])
    result = {}
    for c in channels:
        name = _name(c)
        own = c.key.source_id
        if not name or not own.startswith('M3U-'):
            continue
        namespace = c.key.namespace
        match = _other(names.get((namespace, name), ()), own)
        if not match and (logo := logos.get(c.key)):
            match = _other(pairs.get((namespace, name, logo), ()), own)
        if match:
            result[c.key] = match
    return result


def display_name(channel, guide, enabled):
    key = channel.key
    if (enabled is not True or not channel.inferred_source_id
            or guide.source_filter != (key.namespace, key.source_id)):
        return None
    projection = guide.projection.update(guide.repository.channels)
    source = key.namespace, channel.inferred_source_id
    return projection.source_names.get(source)
