"""Common Hub header, using only Kodi's existing weather provider and units."""
import re

from .time_display import DEFAULT

HUB_HEADER, GUIDE_HEADER = 118, 163
_TEMP = re.compile(r'[+-]?[0-9]{1,3}(?:[.,][0-9]{1,2})?\s*(?:°\s*)?(?:[CFKNRDT]|R[aeéø])', re.I)


def weather_label(gui):
    try:
        if gui.getCondVisibility('Weather.IsFetched') is not True:
            return ''
        for key in ('Weather.Data(Current.Temperature)', 'Weather.Temperature'):
            value = gui.getInfoLabel(key)
            if type(value) is str:
                value = ' '.join(value.translate({8722: 45}).split())
                if len(value) <= 20 and _TEMP.fullmatch(value):
                    return value
    except Exception:
        pass  # Missing/weather unavailable isn't a status warning.
    return ''


def _setting(w, key, default):
    try:
        v = w.get_setting(key)
        return v if type(v) is bool else default
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return default


def paint_header(w, gui=None):
    values = []
    if _setting(w, 'hub_header_clock', True):
        epoch = (w.guide.repository.now if w.view == 'Guide' and w._live_session is None
                 or not hasattr(w, 'utc_now') else w.utc_now())
        values.append(getattr(w, 'time_display', DEFAULT).clock(epoch))
    if _setting(w, 'hub_header_temperature', False):
        temp = weather_label(gui if gui is not None else getattr(w, '_weather', None))
        if temp:
            values.append(temp)
    if w.view == 'Guide':
        values.reverse()  # Keep the clock in the rightmost slot.
    ident = GUIDE_HEADER if w.view == 'Guide' else HUB_HEADER
    if w._chrome.control(ident) is not None:
        w._label(ident, '  ·  '.join(values))
