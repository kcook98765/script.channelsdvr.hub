"""Pure immutable command tables. Labels never become internal state."""
from .ui_text import text
CONNECTION = (
    ('connection.configure', 'configure'), ('connection.connect', 'connect'),
    ('connection.refresh', 'refresh'), ('connection.status', 'connection_status'),
    ('connection.disconnect', 'disconnect'),
    ('connection.storage', 'storage_title'),
    ('connection.export_guide_sync', 'guide_sync_export'),
)
SETTINGS_GROUPS = {
    'settings.sources': ('settings_group_sources', (
        ('guide.source', 'guide_source'), ('guide.collection', 'collection'),
        ('guide.channel_preferences', 'hub_channel_prefs'), ('guide.origin_labels', 'guide_origin_labels'),
        ('sources.inspect', 'sources_channels'),
    )),
    'settings.appearance': ('settings_group_appearance', (
        ('appearance.theme', 'hub_theme'), ('appearance.startup', 'startup_view'),
        ('appearance.library', 'settings_layout_library'), ('appearance.scheduled', 'settings_layout_scheduled'),
        ('appearance.passes', 'settings_layout_passes'), ('kodi.favourites', 'favourite_menu'),
    )),
    'settings.connection': ('connection', (
        *CONNECTION[:2], CONNECTION[3], CONNECTION[6], CONNECTION[4],
    )),
    'settings.maintenance': ('settings_group_maintenance', (
        CONNECTION[2], ('dvr.status', 'dvr_series_status'), ('recording.status', 'recording_status'),
        ('connection.health', 'dvr_health'), ('connection.diagnostics', 'connection_diagnostics'),
        CONNECTION[5], ('pass.draft', 'pass_studio_trial'), ('developer.menu', 'developer'),
        ('playback.timeshift_setup', 'timeshift_setup'),
        ('playback.adaptive_setup', 'adaptive_setup'),
        ('cache.clear_guide', 'cache_clear_guide'), ('cache.clear_all', 'cache_clear_all'),
    )),
}
SETTINGS = {code: label for code, (label, _) in SETTINGS_GROUPS.items()}
SETTINGS_ROOT = (
    ('settings.sources', SETTINGS['settings.sources']),
    ('settings.appearance', SETTINGS['settings.appearance']),
    ('settings.preferences', 'settings_tile_addon'),
    ('settings.connection', SETTINGS['settings.connection']),
    ('settings.maintenance', SETTINGS['settings.maintenance']),
)
SETTINGS_TOOLS = {code: label for _, commands in SETTINGS_GROUPS.values() for code, label in commands}
PROGRAMME = (
    ('programme.preview', 'preview'), ('programme.saved', 'saved_series'),
    ('programme.prepare', 'prepare_pass'), ('programme.status', 'pass_status'),
    ('programme.history', 'operation_history'),
)
DEVELOPER = (
    ('demo.open', 'open_demo'), ('demo.close', 'close_demo'),
    ('demo.status', 'demo_status'), ('demo.stress', 'demo_stress'),
    ('demo.exercise', 'demo_exercise'), ('diagnostic.index', 'index_status'),
    ('diagnostic.timing', 'timing'), ('diagnostic.connection', 'connection_diagnostics'),
)
GROUP_KEYS = {'All': 'all_channels', 'Visible': 'visible_channels', 'Favorites': 'favourites',
              'Hub by source': 'guide_by_source',
              'Guide station unqualified': 'station_unavailable', 'Guide station missing': 'station_blank',
              'General': 'general', 'Empty': 'empty_collection',
              'Hub favourites': 'hub_channel_favourites', 'Hub hidden': 'hub_channel_hidden'}


def command(entries, answer):
    return entries[answer][0] if type(answer) is int and 0 <= answer < len(entries) else None


def select(dialog, strings, heading, entries):
    # Capture before opening the modal, which may reenter settings/window logic.
    captured = tuple(entries)
    return command(captured, dialog.select(text(strings, heading), [text(strings, key) for _, key in captured]))


def group_label(strings, group):
    key = GROUP_KEYS.get(group)
    return text(strings, key) if key else group
