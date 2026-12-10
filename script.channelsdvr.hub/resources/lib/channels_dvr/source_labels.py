"""Untrusted, optional source text is for local rendering only."""

from ipaddress import ip_address
import unicodedata

MAX_SOURCE_NAME = 60
_BRACKETS = str.maketrans("[]", "()")


def clean_source_name(value, source_id):
    if (type(value) is not str or len(value) > MAX_SOURCE_NAME
            or any(unicodedata.category(c).startswith('C') for c in value)):
        return ''
    label = ' '.join(value.split())
    if (not label or label.casefold() == source_id.casefold()
            or '://' in label or label.startswith(('/', '\\'))
            or label.casefold().endswith(('.local', '.home.arpa'))):
        return ''
    try:
        ip_address(label)
    except ValueError:
        # Use glyphs Kodi ships in its default fonts, with no markup tokens.
        return label.translate(_BRACKETS)
    return ''
