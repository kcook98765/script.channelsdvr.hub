"""Owner-only explicit Guide preference action; never a DVR write."""
from . import channel_preferences as prefs
from .pass_browser import display_text
from .ui_menu import command
from .ui_modal import dialog_for
from .ui_routes import route_fence


def read(w, config, channels):
    if config is None or w.transient_demo_mode:
        return None
    try:
        flags = prefs.decode(w.get_setting(prefs.SETTING))
    except (ValueError, RuntimeError, AttributeError):
        return None
    return prefs.project(config, channels, flags) if flags is not None else None


def available(w):
    return (w.view == 'Guide' and w._live_session is not None
            and w._development_blocked is None and not w.transient_demo_mode
            and w._guide_runtime.ready)


def _scope(w):
    config = w._development_config
    if (not available(w) or config is None or w._saved_config() != config
            or w.get_setting('development_metadata_enabled') is not True):
        return None
    return config, w._live_session, w.guide, w._chrome.command_activation('selection.anchor', '')


def show(w, gui):
    w._dispatcher.assert_owner()
    scope = _scope(w)
    if scope is None:
        return
    config, session, guide, anchor = scope
    dialog = dialog_for(w, gui)
    title = w.t('hub_channel_prefs')
    raw = w.get_setting(prefs.SETTING)
    flags = prefs.decode(raw)
    if flags is None or guide.channel_preferences is None:
        dialog.ok(title, w.t('hub_channel_prefs_failed'))
        return
    channel = guide.channel(guide.selection.channel)
    key = prefs.key_for(config, channel.key) if channel else None
    entries = []
    if key is not None:
        state = flags.get(key, 0)
        entries.extend((
            ('favourite', 'hub_channel_unfavourite' if state & prefs.FAVOURITE else 'hub_channel_favourite'),
            ('hide', 'hub_channel_unhide' if state & prefs.HIDDEN else 'hub_channel_hide'),
        ))
    if guide.group != prefs.GROUP_HIDDEN:
        entries.append(('show_hidden', 'hub_channel_show_hidden'))
    if guide.group != prefs.GROUP_FAVOURITES:
        entries.append(('show_favourites', 'hub_channel_show_favourites'))
    if guide.group != 'All':
        entries.append(('show_all', 'hub_channel_show_all'))
    if channel:
        label = display_text(channel.number + ' ' + channel.name, 70, w.strings) or title
        heading = w.t('hub_channel_prefs_for', channel=label)
    else:
        heading = title
    choice = command(entries, dialog.select(heading, [w.t(label) for _, label in entries]))
    if choice is None:
        return
    new_scope = _scope(w)
    if (new_scope is None or new_scope[0] != config or new_scope[1] is not session
            or new_scope[2] is not guide or not anchor.matches(new_scope[3])
            or w.get_setting(prefs.SETTING) != raw):
        return
    if choice in ('favourite', 'hide'):
        value = prefs.toggle(flags, key, prefs.FAVOURITE if choice == 'favourite' else prefs.HIDDEN)
        if value is None or not w.save_channel_preferences(value):
            dialog.ok(title, w.t('hub_channel_prefs_failed'))
            return
        guide.apply_channel_preferences(prefs.project(config, guide.repository.channels, prefs.decode(value)))
    else:
        guide.set_group({'show_hidden': prefs.GROUP_HIDDEN,
                         'show_favourites': prefs.GROUP_FAVOURITES, 'show_all': 'All'}[choice])
    route_fence(w, guide=False)
