"""Dock the existing Settings commands in a bounded, non-scrolling tile grid."""
from .guide_render import draw
from .ui_hits import Hit

COLUMNS = 4
ICONS = {
    'connection.configure': 'dvr', 'connection.connect': 'link', 'connection.refresh': 'refresh',
    'appearance.theme': 'palette', 'connection.status': 'status', 'connection.disconnect': 'unlink',
    'connection.settings': 'sliders', 'sources.inspect': 'sources', 'connection.storage': 'disk',
    'connection.diagnostics': 'diagnostics', 'kodi.favourites': 'star', 'connection.health': 'health',
    'pass.draft': 'pass',
}

TITLES = {
    'connection.configure': 'settings_tile_address',
    'connection.settings': 'settings_tile_addon',
    'connection.diagnostics': 'settings_tile_diagnostics',
    'kodi.favourites': 'settings_tile_kodi',
    'connection.health': 'settings_tile_health',
    'pass.draft': 'settings_tile_drafts',
}


def destination(index, count, direction, *, page=False):
    if not count:
        return 0
    if direction in (1, 2):
        side = -1 if direction == 1 else 1
        other = index + side
        return other if 0 <= other < count and other // COLUMNS == index // COLUMNS else index
    if page:
        return 0 if direction == 3 else count - 1
    if direction == 3:
        return max(0, index - COLUMNS) if index >= COLUMNS else index
    if direction == 4 and index // COLUMNS < (count - 1) // COLUMNS:
        return min(count - 1, index + COLUMNS)
    return index


def move(w, direction, page):
    rows = w._rows()
    index = w._selected_position(rows)
    target = destination(index, len(rows), direction, page=page)
    if target != index:
        w._select_list(rows, target)
        w.render()


def leave(w):
    if w.view != 'Settings' and getattr(w, '_settings_icons_visible', False):
        for icon in w._settings_icons:
            icon.setVisible(False)
        w._settings_icons_visible = False


def render(w, gui):
    rows = w._rows()
    focused = w._selected_position(rows)
    w._ensure_pool(len(rows))
    icons = getattr(w, '_settings_icons', None)
    if icons is None:
        icons = [
            gui.ControlImage(0, 0, 57, 57, w._texture_file(f'settings-{ICONS[row.id]}.png'))
            for row in rows
        ]
        w.addControls(icons)
        w._settings_icons = icons
    for i, row in enumerate(rows):
        x, y = 80 + (i % COLUMNS) * 445, 242 + (i // COLUMNS) * 145
        rect = (x, y, 425, 128)
        title = w.t(TITLES[row.id]) if row.id in TITLES else row.label
        draw(w, i, *rect, title, focused == i, caption_top=44)
        apply = w._render_memo.apply
        label = w.pool[i][1]
        apply(label, 'setPosition', x + 96, y + 44)
        apply(label, 'setWidth', 312)
        apply(icons[i], 'setPosition', x + 22, y + 34)
        apply(icons[i], 'setVisible', True)
        w._hit_plan.append(Hit(rect, ('row', row.id)))
    w._settings_icons_visible = bool(rows)
