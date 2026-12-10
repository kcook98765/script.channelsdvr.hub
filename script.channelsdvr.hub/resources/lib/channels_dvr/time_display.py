"""Display-only wall clocks; original UTC epochs and request bounds stay unchanged."""
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from time import mktime, localtime

_SETTING_MODE = 'hub_time_format'
_SETTING_OFFSET = 'hub_time_offset'
_FALLBACK_TIME = '%H:%M'
_FALLBACK_DATE = '%a %d %b %Y'


def _read(getter, key, fallback=None):
    try:
        value = getter(key)
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return fallback
    return value if type(value) is str else fallback


def _pattern(value, allowed, required, fallback):
    if not value or len(value) > 64 or any(ord(c) < 32 or c in '[]' for c in value):
        return fallback
    directives = re.findall(r'%[-#]?([A-Za-z%])', value)
    remainder = re.sub(r'%[-#]?[A-Za-z%]', '', value)
    if '%' in remainder or set(directives) - set(allowed) or not set(required) & set(directives):
        return fallback
    return value


def _local(value, zone):
    utc = datetime.fromtimestamp(value, timezone.utc)
    try:
        return utc.astimezone(zone)
    except (OverflowError, OSError, ValueError):
        return utc


def _ambiguous(value, wall, zone):
    if zone is not None:
        return wall.replace(fold=0).utcoffset() != wall.replace(fold=1).utcoffset()
    # astimezone(None) drops the transition rules; validate both platform
    # DST interpretations by round-tripping the exact same civil time.
    try:
        civil = wall.timetuple()[:6]
        choices = [mktime((*civil, 0, 0, dst)) for dst in (0, 1)]
        return (value in choices and choices[0] != choices[1]
                and all(localtime(x)[:6] == civil for x in choices))
    except (OverflowError, OSError, ValueError):
        return False


@dataclass(frozen=True)
class TimeDisplay:
    mode: str = 'regional'
    offset: str = 'always'
    local_date: str = _FALLBACK_DATE
    local_clock: str = _FALLBACK_TIME
    meridiem: tuple[str, str] | None = None

    @classmethod
    def from_kodi(cls, sdk, addon=None):
        mode = _read(getattr(addon, 'getSettingString', None), _SETTING_MODE)
        offset = _read(getattr(addon, 'getSettingString', None), _SETTING_OFFSET)
        region = getattr(sdk, 'getRegion', None)
        # Kodi may supply %H%H / %I%I and %S; compact UI uses minutes.
        clock = _read(region, 'time', '')
        clock = re.sub(r'(%[-#]?[HIMS])\1', r'\1', clock)
        clock = re.sub(r'([:\-./ ]+)%[-#]?S', '', clock).strip()
        clock = _pattern(clock, 'HIMp%', 'HI', _FALLBACK_TIME)
        if '%M' not in clock and '%-M' not in clock and '%#M' not in clock:
            clock = _FALLBACK_TIME
        date = _pattern(_read(region, 'dateshort'), 'aAbBdejmYy%', 'Yy', _FALLBACK_DATE)
        tokens = (_read(region, 'meridiem', '') or '').split('/')
        meridiem = tuple(tokens) if len(tokens) == 2 and all(
            0 < len(x) <= 12 and all(ord(c) >= 32 and c not in '[]%' for c in x) for x in tokens
        ) else None
        return cls(mode if mode in ('regional', '12h', '24h') else 'regional',
                   offset if offset in ('always', 'when-needed') else 'always', date, clock, meridiem)

    def date(self, value, zone=None):
        return _local(value, zone).strftime(self.local_date)

    def clock(self, value, zone=None):
        wall = _local(value, zone)
        if self.mode == '12h':
            rendered = f'{wall.hour % 12 or 12}:{wall.minute:02d} {("AM", "PM")[wall.hour >= 12]}'
        elif self.mode == '24h':
            rendered = wall.strftime(_FALLBACK_TIME)
        else:
            # Python's locale need not match Kodi's selected AM/PM labels.
            clock = self.local_clock
            if self.meridiem and '%p' in clock:
                rendered = wall.strftime(clock.replace('%p', self.meridiem[wall.hour >= 12]))
            else:
                rendered = wall.strftime(clock)
            if ('%I' in clock or '%-I' in clock or '%#I' in clock) and '%p' not in clock:
                rendered += f' {("AM", "PM")[wall.hour >= 12]}'
        if self.offset == 'always' or _ambiguous(value, wall, zone):
            rendered += wall.strftime(' %z')
        return rendered

    def stamp(self, value, zone=None):
        return f'{self.date(value, zone)} {self.clock(value, zone)}'

    def range(self, start, end, zone=None):
        return f'{self.stamp(start, zone)} — {self.stamp(end, zone)}'


DEFAULT = TimeDisplay()
