"""Standard-library compatibility for the Python interpreter supplied by Kodi."""

from dataclasses import dataclass as _dataclass, field as _field, fields
from functools import wraps
import sys

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python 3.8 has no stdlib IANA time-zone implementation.
    ZoneInfo = None

_KEYWORD_ONLY = 'channels_dvr.keyword_only'

if sys.version_info >= (3, 10):
    dataclass, field = _dataclass, _field
else:
    def field(*, kw_only=False, **options):
        if kw_only:
            options['metadata'] = {**(options.get('metadata') or {}), _KEYWORD_ONLY: True}
        return _field(**options)

    def dataclass(cls=None, *, slots=False, **options):
        """Preserve DTO construction on old Python, where slots are unavailable."""
        def decorate(cls):
            result = _dataclass(cls, **options)
            if not options.get('init', True):
                return result
            init_fields = tuple(f for f in fields(result) if f.init)
            if not any(f.metadata.get(_KEYWORD_ONLY) for f in init_fields):
                return result
            positional = tuple(f.name for f in init_fields if not f.metadata.get(_KEYWORD_ONLY))
            init = result.__init__

            @wraps(init)
            def bind(self, *args, **kwargs):
                if len(args) > len(positional):
                    raise TypeError('too many positional arguments')
                for name, value in zip(positional, args):
                    if name in kwargs:
                        raise TypeError('multiple values for ' + name)
                    kwargs[name] = value
                init(self, **kwargs)

            result.__init__ = bind
            return result

        return decorate if cls is None else decorate(cls)
