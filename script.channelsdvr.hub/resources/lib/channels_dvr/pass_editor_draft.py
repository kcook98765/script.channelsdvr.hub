"""Pure draft for known Channels web Pass controls. Never sends or grants authority."""
from dataclasses import dataclass, field
import json

from .series_models import FULL_FIELDS, MAX_JSON_BYTES, canonical

OPS = ('EQ', 'NE', 'IN', 'NI', 'LT', 'GT')
TEXT_OPS = ('EQ', 'NE', 'IN', 'NI')
FIELDS = {
    **dict.fromkeys(('SeriesID', 'TeamIDs', 'Title', 'EpisodeTitle', 'EventTitle',
                    'Tags', 'Categories', 'Genres', 'Directors', 'Summary', 'Cast'), TEXT_OPS),
    'Time': ('IN', 'NI'),
    **dict.fromkeys(('Duration', 'OriginalDate', 'EpisodeNumber'), ('EQ', 'NE', 'LT', 'GT')),
    **dict.fromkeys(('Channel', 'SeasonNumber'), OPS),
}
PADDING = (0, 10, 30, 60, 120, 180, 300, 900, 1800, 3600, 5400, 7200, 10800, 14400, 18000)
KEEP_COUNTS = (1, 3, 5, 10, 20, 30, 50, 75, 100)
LIMITS = (0, 3, 5, 10, 20, 50, 100)

_LIST_FIELDS = frozenset(('Tags', 'Categories', 'Genres', 'Cast', 'Directors'))
_OP_LABELS = {'EQ': 'is', 'NE': 'is_not', 'IN': 'contains', 'NI': 'excludes',
              'LT': 'under', 'GT': 'over'}


def operator_label_key(field, op):
    if op not in FIELDS.get(field, ()):
        raise ValueError('unsupported condition')
    if field in _LIST_FIELDS and op in ('IN', 'NI'):
        suffix = 'any_of' if op == 'IN' else 'none_of'
    elif field == 'OriginalDate' and op in ('GT', 'LT'):
        suffix = 'after' if op == 'GT' else 'before'
    else:
        suffix = _OP_LABELS[op]
    return 'pass_rule_' + suffix


def _known(value, allowed):
    return type(value) is int and value in allowed


def _condition_text(value):
    return type(value) is str and 0 < len(value) <= 512 and bool(value.strip()) and value.isprintable()


def _native_value(op, key, value):
    if op in ('IN', 'NI') and type(value) is list:
        return 1 <= len(value) <= 16 and all(_condition_text(item) for item in value)
    if op not in ('IN', 'NI') and key in ('SeasonNumber', 'EpisodeNumber'):
        return type(value) is int and 0 <= value <= 9999
    return _condition_text(value)


def _condition(op, key, value):
    if op not in FIELDS.get(key, ()):
        raise ValueError('unsupported condition')
    if value is None:
        return None
    if not _native_value(op, key, value):
        raise ValueError('invalid condition')
    if type(value) is list:
        return [v.strip() for v in value] if len(value) > 1 else value[0].strip()
    return value.strip() if type(value) is str else value


@dataclass(frozen=True)
class PassDraft:
    _json: str = field(repr=False)

    @classmethod
    def read(cls, rule):
        if type(rule) is not dict:
            raise ValueError('expected rule')
        return cls(canonical(rule))

    def payload(self):
        return json.loads(self._json)

    def preview_conditions(self):
        """Project the entire native condition set, keeping its exact JSON shapes."""
        if type(self._json) is not str or len(self._json) > MAX_JSON_BYTES:
            raise ValueError('unsupported rule')
        raw = self.payload()
        if type(raw) is not dict or raw.keys() - FULL_FIELDS or canonical(raw) != self._json:
            raise ValueError('unsupported rule fields')
        maps = {op: raw[op] for op in OPS if op in raw}
        for op, cells in maps.items():
            if cells is None:
                continue
            if type(cells) is not dict or len(cells) > len(FIELDS) or any(
                    op not in FIELDS.get(key, ()) or not _native_value(op, key, value)
                    for key, value in cells.items()):
                raise ValueError('unsupported rule conditions')
        if not any(maps.values()):
            raise ValueError('empty rule')
        return maps

    def condition(self, op, name, value):
        checked = _condition(op, name, value)
        raw = self.payload()
        initial = raw.get(op)
        if initial is not None and type(initial) is not dict:
            raise ValueError('unsupported condition map')
        values = initial if initial is not None else {}
        if checked is None:
            # Keep missing/null/empty representation if nothing was removed.
            if name not in values:
                return self
            del values[name]
        else:
            values[name] = checked
        raw[op] = values
        return self.read(raw)

    def options(self, **changes):
        raw = self.payload()
        if set(changes) - {'Name', 'PaddingStart', 'PaddingEnd', 'KeepOnly', 'KeepNum', 'Limit', 'Rerecord'}:
            raise ValueError('unsupported pass option')
        if ('KeepOnly' in changes) != ('KeepNum' in changes):
            raise ValueError('select retention mode and count together')
        if 'KeepOnly' in changes:
            mode, count = changes['KeepOnly'], changes['KeepNum']
            if not (_known(count, (0,)) and mode in ('', 'unwatched')
                    or _known(count, KEEP_COUNTS) and mode in ('unwatched', 'last')):
                raise ValueError('unsupported retention choice')
        for key in ('PaddingStart', 'PaddingEnd'):
            if key in changes and (type(changes[key]) is not int or abs(changes[key]) > PADDING[-1]):
                raise ValueError('unsupported padding')
        if 'Limit' in changes and not _known(changes['Limit'], LIMITS):
            raise ValueError('unsupported limit')
        if 'Rerecord' in changes and type(changes['Rerecord']) is not bool:
            raise ValueError('expected re-record choice')
        if 'Name' in changes and (type(changes['Name']) is not str or not changes['Name'].isprintable()
                                  or not 0 < len(changes['Name'].strip()) <= 128):
            raise ValueError('expected pass name')
        raw.update(changes)
        return self.read(raw)

    def has_positive_condition(self):
        """The web editor requires at least one known Is or Contains rule."""
        return self._has_condition(('EQ', 'IN'))

    def has_condition(self):
        return self._has_condition(OPS)

    def _has_condition(self, operators):
        raw = self.payload()
        for op in operators:
            cells = raw.get(op)
            if type(cells) is dict and any(op in FIELDS.get(key, ()) and _native_value(op, key, value)
                                           for key, value in cells.items()):
                return True
        return False
