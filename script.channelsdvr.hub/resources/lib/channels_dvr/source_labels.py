"""Untrusted, optional source text is for local rendering only."""

from ipaddress import ip_address
import unicodedata

from .pass_browser import display_text

MAX_SOURCE_NAME = 60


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
        return display_text(label, MAX_SOURCE_NAME) or ''
    return ''
