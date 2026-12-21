"""Dock the existing Settings commands in a bounded, non-scrolling tile grid."""
from .guide_render import draw
from .live_session import LiveDataSession
from .ui_hits import Hit
from .ui_menu import SETTINGS, SETTINGS_GROUPS, SETTINGS_ROOT

COLUMNS = 4
ICONS = {
    'settings.sources': 'sources', 'settings.appearance': 'palette',
    'settings.connection': 'link', 'settings.maintenance': 'diagnostics',
    'settings.preferences': 'sliders',
    'guide.source': 'sources', 'guide.collection': 'sliders',
    'guide.channel_preferences': 'star', 'guide.origin_labels': 'sliders',
    'appearance.startup': 'status', 'appearance.library': 'sliders',
    'appearance.scheduled': 'sliders', 'appearance.passes': 'sliders',
    'connection.configure': 'dvr', 'connection.connect': 'link', 'connection.refresh': 'refresh',
    'appearance.theme': 'palette', 'connection.status': 'status', 'connection.disconnect': 'unlink',
    'sources.inspect': 'sources', 'connection.storage': 'disk',
    'connection.diagnostics': 'diagnostics', 'kodi.favourites': 'star', 'connection.health': 'health',
    'connection.export_guide_sync': 'disk',
    'pass.draft': 'pass', 'dvr.status': 'pass', 'recording.status': 'status', 'developer.menu': 'diagnostics',
    'playback.timeshift_setup': 'sliders',
    'playback.adaptive_setup': 'sliders',
    'cache.clear_guide': 'refresh', 'cache.clear_all': 'disk',
}

TITLES = {
    'connection.configure': 'settings_tile_address',
    'connection.diagnostics': 'settings_tile_diagnostics',
    'kodi.favourites': 'settings_tile_kodi',
    'connection.health': 'settings_tile_health',
    'guide.channel_preferences': 'settings_channel_preferences',
    'guide.origin_labels': 'settings_source_labels',
    'sources.inspect': 'settings_source_details',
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


def entries(w):
    from .ui_navigation import command_label
    group = w._route.settings_group
    commands = SETTINGS_ROOT if group is None else SETTINGS_GROUPS[group][1]
    return tuple((code, TITLES.get(code, label)) for code, label in commands
                 if command_label(w, code) is not None)


def leave(w):
    if w.view != 'Settings' and getattr(w, '_settings_icons_visible', False):
        for icon in w._settings_icons.values():
            w._render_memo.apply(icon, 'setVisible', False)
        w._settings_icons_visible = False


def render(w, gui):
    group = w._route.settings_group
    if group is not None:
        w._label(112, w.t(SETTINGS[group]))
    if group == 'settings.connection':
        session = w._live_session
        if isinstance(session, LiveDataSession) and w._development_blocked is None:
            connection = session.guide()
            w._label(114, connection.banner)
            w._label(113, connection.message)
        else:
            w._label(114, w.t('not_connected'))
            w._label(113, w.t('connection_prompt'))
    w._label(115, '')
    rows = w._rows()
    focused = w._selected_position(rows)
    w._ensure_pool(len(rows))
    icons = getattr(w, '_settings_icons', None)
    if icons is None:
        icons = {}
        w._settings_icons = icons
    shown = {row.id for row in rows}
    for code, icon in icons.items():
        if code not in shown:
            w._render_memo.apply(icon, 'setVisible', False)
    new_icons = {code: gui.ControlImage(0, 0, 57, 57, w._texture_file(f'settings-{ICONS[code]}.png'))
                 for code in (row.id for row in rows) if code not in icons}
    if new_icons:
        w.addControls(list(new_icons.values()))
        icons.update(new_icons)
    for i, row in enumerate(rows):
        x, y = 80 + (i % COLUMNS) * 445, 242 + (i // COLUMNS) * 145
        rect = (x, y, 425, 128)
        draw(w, i, *rect, row.label, focused == i, caption_top=44)
        apply = w._render_memo.apply
        label = w.pool[i][1]
        apply(label, 'setPosition', x + 84, y + 44)
        apply(label, 'setWidth', 332)
        apply(icons[row.id], 'setPosition', x + 22, y + 34)
        apply(icons[row.id], 'setVisible', True)
        w._hit_plan.append(Hit(rect, ('row', row.id)))
    w._settings_icons_visible = bool(rows)
