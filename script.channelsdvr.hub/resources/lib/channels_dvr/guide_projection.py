"""One current immutable channel DTO projection, never a permissions cache.

Production inputs are tuples of frozen Channel/ChannelKey DTOs with tuple groups.
Mutable collections are compared via a fresh tuple on every read; they must not
take the identity shortcut. Replacing a frozen DTO is the supported edit contract.
No event admission, namespace fallback, I/O or SDK operations belong here.
"""

from collections import Counter

from .guide_gap import station_footer
from .source_labels import clean_source_name
from .ui_text import FALLBACK, text


class ChannelProjection:
    def __init__(self, strings=FALLBACK):
        self.strings = strings
        self.snapshot = None
        self.channels = ()
        self.by_key = {}
        self.sources = {}
        self.source_names = {}
        self._duplicate_names = set()
        self.footer = ""

    def update(self, channels):
        if isinstance(channels, tuple) and channels is self.snapshot:
            return self
        frozen = channels if isinstance(channels, tuple) else tuple(channels)
        if (not isinstance(channels, tuple) and frozen == self.channels
                and all(a.source_name == b.source_name for a, b in zip(frozen, self.channels))):
            return self
        self.snapshot = channels if isinstance(channels, tuple) else None
        self.channels = frozen
        self.by_key = {}
        for channel in frozen:
            self.by_key.setdefault(channel.key, channel)
        choices = {}
        for channel in frozen:
            source = (channel.key.namespace, channel.key.source_id)
            names = choices.setdefault(source, set())
            name = clean_source_name(channel.source_name, channel.key.source_id)
            if name and len(names) < 2:
                names.add(name)
        self.sources = {source: index + 1 for index, source in enumerate(choices)}
        self.source_names = {source: next(iter(names)) for source, names in choices.items()
                             if len(names) == 1}
        repeated = Counter(name.casefold() for name in self.source_names.values())
        self._duplicate_names = {name for name, count in repeated.items() if count > 1}
        self.footer = station_footer(frozen, self.strings)
        return self

    def source_label(self, key):
        return self.source_label_for((key.namespace, key.source_id))

    def source_label_for(self, source):
        ordinal = self.sources.get(source)
        if ordinal is None:
            return text(self.strings, 'source_unavailable')
        fallback = text(self.strings, 'source_ordinal', ordinal=ordinal)
        name = self.source_names.get(source)
        if not name:
            return fallback
        if name.casefold() in self._duplicate_names:
            return text(self.strings, 'source_duplicate_name', name=name, fallback=fallback)
        return name
