"""Closed, per-surface choices for the native Hub browser layouts."""
from .ui_modal import modal_input
from .ui_routes import route_fence

LANES = ('library', 'scheduled', 'passes')
ALTERNATES = ('posters', 'compact', 'compact')
PREFERENCE = 'hub_list_layouts'


def decode(value):
    bits = value.split('|') if type(value) is str and len(value) <= 24 else ()
    return {key: bits[i] if len(bits) == 3 and bits[i] == alternate else 'details'
            for i, (key, alternate) in enumerate(zip(LANES, ALTERNATES))}


def current(w):
    if w.view == 'Recordings':
        return 'library'
    if w.view == 'DVR' and not w._dvr.child:
        return 'passes' if w._dvr.passes else 'scheduled'
    return None


def load(w):
    if w.view in ('DVR', 'Recordings') and not hasattr(w, '_layout_choices'):
        try:
            value = w._addon.getSettingString(PREFERENCE) if w._addon is not None else ''
        except (RuntimeError, AttributeError, TypeError, ValueError):
            value = ''
        w._layout_choices = decode(value)


def show(w, gui, origin):
    w._dispatcher.assert_owner()
    addon = w._addon
    lane = current(w)
    if addon is None or lane is None or not w._owns_input():
        return
    route, frame = w._route, w._chrome.layout
    alternate = ALTERNATES[LANES.index(lane)]
    try:
        before = addon.getSettingString(PREFERENCE)
        values = decode(before)
        saved = values[lane]
        from .list_layout_picker import choose
        selected = choose(w, saved, alternate)
        if (selected not in ('details', alternate) or selected == saved
                or w._route is not route or w._chrome.layout is not frame
                or current(w) != lane or w._addon is not addon or not w._owns_input()
                or addon.getSettingString(PREFERENCE) != before):
            return
        values[lane] = selected
        value = '|'.join(values[key] for key in LANES)
        if addon.setSettingString('hub_list_layouts', value) is True:
            with modal_input(w):
                w._layout_choices = values
                route_fence(w, guide=False)
                w.render()
                w._chrome.initialize_focus(origin)
            return
    except (RuntimeError, AttributeError, TypeError, ValueError):
        pass
    if w._route is route and w._owns_input():
        from .ui_modal import dialog_for
        dialog_for(w, gui).ok(w.t('list_layout'), w.t('list_layout_failed'))
