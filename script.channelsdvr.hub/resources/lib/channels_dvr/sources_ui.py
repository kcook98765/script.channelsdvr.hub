"""Read-only Sources & channels dialog over the current scoped catalog."""
from .pass_browser import display_text
from .ui_menu import command
from .ui_modal import dialog_for

MAX_SOURCES = 128
CHANNELS_PER_PAGE = 50


def _current(w):
    session = w._live_session
    if (w._closed or session is None or w.transient_demo_mode
            or w._development_blocked is not None
            or w._development_config is None or w._saved_config() != w._development_config
            or w.get_setting('development_metadata_enabled') is not True):
        return None
    inventory = session.channel_inventory()
    return (session, inventory) if inventory is not None else None


def _unchanged(w, session, inventory):
    current = _current(w)
    return (current is not None and current[0] is session
            and current[1][0] is inventory[0] and current[1][1:] == inventory[1:])


def show(w, gui):
    """No worker, tuning, reconfiguration or state writes on any path."""
    w._dispatcher.assert_owner()
    dialog = dialog_for(w, gui)
    heading = w.t('sources_channels')
    current = _current(w)
    if current is None:
        dialog.ok(heading, '\n'.join((w.t('sources_unavailable'), w.t('sources_manage_hint'))))
        return
    session, inventory = current
    channels, hidden, retained = inventory
    groups = {}
    for channel in channels:
        groups.setdefault(channel.key.source_id, []).append(channel)
    counts = w.t('sources_counts', sources=len(groups), channels=len(channels),
                 hidden=hidden if hidden is not None else w.t('unknown'))
    status = w.t('sources_retained' if retained else 'sources_loaded')
    summary = '\n'.join((status, counts, w.t('sources_scope'), w.t('sources_manage_hint')))
    if not groups:
        dialog.ok(heading, summary + '\n' + w.t('sources_empty'))
        return

    entries = tuple(groups.items())[:MAX_SOURCES]
    choices = tuple((i, w.t('sources_row', source=w.t('source_ordinal', ordinal=i+1), count=len(rows)))
                    for i, (_, rows) in enumerate(entries))
    if len(groups) > len(entries):
        summary += '\n' + w.t('sources_limit', count=len(entries))
    labels = [w.t('sources_overview'), *(label for _, label in choices)]
    picked = command((('overview', 'sources_overview'), *choices), dialog.select(heading, labels))
    if picked is None:
        return
    if not _unchanged(w, session, inventory):
        dialog.ok(heading, w.t('sources_changed'))
        return
    if picked == 'overview':
        dialog.textviewer(heading, summary)
        return
    _, rows = entries[picked]
    source_heading = choices[picked][1]
    if len(rows) > CHANNELS_PER_PAGE:
        ranges = tuple((start, w.t('sources_channel_range', first=start + 1,
                                   last=min(start + CHANNELS_PER_PAGE, len(rows)), total=len(rows)))
                       for start in range(0, len(rows), CHANNELS_PER_PAGE))
        start = command(ranges, dialog.select(source_heading, [label for _, label in ranges]))
        if start is None:
            return
        if not _unchanged(w, session, inventory):
            dialog.ok(heading, w.t('sources_changed'))
            return
        summary += '\n' + ranges[start // CHANNELS_PER_PAGE][1]
    else:
        start = 0
    lines = []
    for row in rows[start:start + CHANNELS_PER_PAGE]:
        mapping = ('sources_guide_mapped' if 'Guide station present' in row.groups else
                   'sources_guide_missing' if 'Guide station missing' in row.groups else 'sources_guide_unknown')
        number = display_text(row.number, 24, w.strings) or w.t('unknown')
        name = display_text(row.name, 100, w.strings) or number
        lines.append(w.t('sources_channel_row', number=number, name=name, mapping=w.t(mapping)))
    dialog.textviewer(source_heading, summary + '\n\n' + '\n'.join(lines))
