"""The immersive Guide pane's read-only programme actions."""
from .event_details_ui import event_text, show_scope
from .guide_other_times import other_times
from .guide_archive_ui import archive_binding, show_saved_guide
from .guide_xmltv_ui import export_config, search_dvr_guide
from .normalization import DataState
from .pass_browser import display_text
from .ui_menu import command
from .ui_modal import dialog_for


def info_label(event):
    kind = event.facts.kind if event is not None else None
    return {'movie': 'guide_movie_info', 'series': 'guide_series_info'}.get(kind, 'guide_other_info')


def show_other_times(w, gui):
    event = w.selected_indexed_event()
    if event is None:
        return
    product = w.guide.current_product
    anchor = w._chrome.selection
    data = w._current_data()
    now = w.utc_now() if w._live_session is not None else w.repository.now
    matches = other_times(event, product.events, now=now)
    # The helper ranks matches near Now first when picking a bounded page.
    # Within that page, use a chronological list with deterministic tie breaks.
    rows = sorted(matches.events, key=lambda e: (
        e.start, e.channel.namespace, e.channel.source_id, e.channel.channel_id, e.id))
    start, end = product.source.horizon
    fmt = w.time_display.stamp
    begin, finish = fmt(start, seconds=bool(start % 60)), fmt(end, seconds=bool(end % 60))
    coverage = w.t('guide_other_times_range', start=begin, end=finish)
    partial = data.state not in (DataState.READY, DataState.EMPTY) or data.stale
    if partial:
        coverage += '\n' + w.t('guide_other_times_partial')
    if matches.truncated:
        coverage += '\n' + w.t('guide_other_times_limit', count=len(rows))
    dialog = dialog_for(w, gui)
    heading = w.t('guide_other_times')
    can_export = export_config(w) is not None
    can_cache = archive_binding(w) is not None
    if not rows and not can_export and not can_cache:
        dialog.ok(heading, coverage + '\n\n' + w.t('guide_other_times_none'))
        return

    projection = w.guide.projection.update(product.channels)
    entries = []
    for airing in rows:
        channel = projection.by_key.get(airing.channel)
        if channel is None:
            # The selected group or source may hide this channel.
            continue
        station = display_text(f'{channel.number} {channel.name}', 150, w.strings) or w.t('unknown')
        source = display_text(projection.source_label(airing.channel), 100, w.strings) or w.t('unknown')
        entries.append((airing, w.t('guide_other_times_row', start=fmt(airing.start), station=station, source=source)))
    coverage_key = 'guide_other_times_partial_range' if partial else 'guide_other_times_coverage'
    export, cache = object(), object()
    coverage_option = (None, w.t(coverage_key, start=begin, end=finish))
    saved = ((cache, w.t('guide_archive_other')), ) if can_cache else ()
    exported = ((export, w.t('guide_export_title')), ) if can_export else ()
    if can_cache:
        options = (*saved, coverage_option, *entries, *exported)
    else:
        options = (*exported, coverage_option) if not entries else (coverage_option, *entries, *exported)
    answer = dialog.select(heading, [label for _, label in options])
    if (not w._owns_input() or not w._chrome.selection_current(anchor)
            or w.guide.current_product is not product or w.selected_indexed_event() is not event):
        return
    if type(answer) is int and 0 <= answer < len(options) and options[answer][0] is None:
        extra = 'guide_other_times_read_only' if entries else 'guide_other_times_none'
        dialog.ok(heading, coverage + '\n\n' + w.t(extra))
        return
    selected = command(options, answer)
    if selected is cache:
        show_saved_guide(w,gui,event)
        return
    if selected is export:
        search_dvr_guide(w, gui, event)
        return
    if selected is None:
        return
    try:
        body = event_text(selected, projection.by_key.get(selected.channel),
                          projection.source_label(selected.channel), w.strings,
                          stamp=lambda value: fmt(value, seconds=True))
        if show_scope(w.path, w.t('event_details'), body, w.strings, modal_owner=w) is not True:
            dialog.textviewer(w.t('event_details'), body)
    except (ValueError, RuntimeError):
        dialog.ok(w.t('details_unavailable'), w.t('details_failure'))


def open_library(w, gui):
    """Open the single verified Kodi copy's native information; never autoplay."""
    event = w.selected_indexed_event()
    anchor, proof = w._chrome.selection, w._guide_input.copy_proof()
    if event is None or anchor is None or proof is None:
        return

    def current():
        return (w._owns_playback_foreground() and w._chrome.guide_region == 'pane'
                and w._chrome.selection_current(anchor) and w.selected_indexed_event() is event
                and w._guide_input.copy_proof() == proof)

    library = w._library_actions
    kind = {'local_match_movie':'movie','local_match_episode':'episode'}.get(proof[2])
    if kind is None:
        return
    copies = library.preview(w, event, verified_kind=kind)
    if not current():
        return
    if len(copies) == 1 and copies[0].ident == proof[3]:
        library.show_exact_info(w, gui, copies[0], current)
    else:
        dialog_for(w, gui).ok(w.t('guide_library_short'), w.t('library_copy_changed'))
