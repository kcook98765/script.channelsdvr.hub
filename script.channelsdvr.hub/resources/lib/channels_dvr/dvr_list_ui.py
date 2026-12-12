"""Owner-only native list widgets for read-only DVR observations."""
from .library import PAGE_ROWS
from .ui_hits import Hit

LIST, TITLE, PREVIEW, PANEL, COMPACT = 340, 341, 342, 343, 344
_CONTROLS = (LIST, TITLE, PREVIEW, PANEL, COMPACT)
_LEFT, _TOP, _WIDTH, _PITCH = 80, 311, 1760, 82


def leave(w):
    if getattr(w, '_dvr_list_key', None) is None:
        return
    for ident in _CONTROLS:
        w.getControl(ident).setVisible(False)
    for ident in (LIST, COMPACT):
        w.getControl(ident).reset()
    w.getControl(TITLE).setLabel('')
    w.getControl(PREVIEW).setText('')
    w._dvr_list_key = None


def item(gui, row, selected):
    native = gui.ListItem(label=row.headline or row.label, label2=row.caption or '', offscreen=True)
    native.setProperty('IsPlayable', 'false')
    native.setProperty('HubSelected', '1' if selected else '0')
    return native


def render(w, gui, rows):
    selected = w._selected_position(rows)
    w._ensure_pool(0)
    if not rows:
        leave(w)
        return selected
    lane = 'passes' if w._dvr.passes else 'scheduled'
    compact = getattr(w, '_layout_choices', {}).get(lane) == 'compact'
    size, pitch, active = (9, 54, COMPACT) if compact else (PAGE_ROWS, _PITCH, LIST)
    first = selected // size * size
    page = rows[first:first + size]
    index = selected - first
    key = (w._dvr.tab, w._route.parent, page, index, active)
    if key != getattr(w, '_dvr_list_key', None):
        hidden = w.getControl(LIST if compact else COMPACT)
        hidden.setVisible(False)
        hidden.reset()
        control = w.getControl(active)
        control.reset()
        control.addItems([item(gui, row, i == index) for i, row in enumerate(page)])
        control.selectItem(index)
        row = page[index]
        w.getControl(TITLE).setLabel(row.headline or row.label)
        # Compact preview; OK / Details still opens the complete read-only text.
        preview = row.detail.splitlines()
        w.getControl(PREVIEW).setText(' · '.join(preview[1:3] if w._dvr.passes else preview[:1]))
        for ident in (active, TITLE, PREVIEW, PANEL):
            w.getControl(ident).setVisible(True)
        w._dvr_list_key = key
    for i, row in enumerate(page):
        rect = (_LEFT, _TOP + i * pitch, _WIDTH, pitch)
        w._hit_plan.append(Hit(rect, ('row', row.id)))
    return selected
