"""Original Hub Guide presentation and bounded, read-only date/group choosers."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import replace
from datetime import date, tzinfo
from itertools import chain

from . import guide_source_filter
from .event_details_ui import MAX_EVENT_TIME
from .guide import Cell, local_stamp
from .guide_gap import selected_delivery_gap, slot_scope, station_label
from .guide_cache_policy import scroll_listings_pending
from .guide_render import (AXIS_INSET, AXIS_TOP, JOB_ICON_SIZE, GRID_LEFT, GRID_WIDTH, GUIDE_PANEL_BOTTOM, GUIDE_ROWS,
                           GUIDE_STATUS_WIDTH, ROW_CAPTION_TOP, ROW_LANE_PITCH, ROW_PITCH, ROW_STATION_HEIGHT, ROW_TOP, draw, guide_inset, guide_panel_top, guide_poster)
from .pass_browser import display_text
from .ui_hits import Hit
from .ui_menu import command, group_label
from .ui_modal import dialog_for
from .ui_routes import route_fence
from .airing_facts import subtitle_line
from .time_display import DEFAULT as DEFAULT_TIME
from .ui_status import STATUS_KEYS
from .guide_local_facts import LocalFacts
from .hub_header import paint_header

TITLE, METADATA, DESCRIPTION, RANGE, NOW = range(150, 155)
RATINGS, LOCAL_MATCH, DAY, STATION = range(157, 161)
EPISODE, CLOCK, HEADING = range(162, 165)
GUIDE_SURFACE = 450
GUIDE_HEADER, GUIDE_ACTIVE_TAB, GUIDE_TIMELINE, GUIDE_PANEL_EDGE, GUIDE_PANEL_DIVIDER = range(451, 456)
GUIDE_PANEL = 155
TICK_SECONDS = 1800


def timeline_x(instant: int, left: int, span: int) -> int:
    """Quantize shared UTC edges, not independent widths, in skin coordinates."""
    return GRID_LEFT + (instant - left) * GRID_WIDTH // span


def now_position(now: int, left: int, span: int) -> int | None:
    return timeline_x(now, left, span) if left <= now < left + span else None


def time_axis(left: int, span: int, zone: tzinfo | None = None, *,
              horizon_end: int | None = None, time_display=None) -> tuple[tuple[int, str], ...]:
    # Use the same viewport as the cells even when the left edge is not a
    # round half-hour. Local conversion is per instant, including DST folds.
    end = left + span if horizon_end is None else min(left + span, horizon_end)
    clock = (time_display or DEFAULT_TIME).clock
    return tuple((timeline_x(tick, left, span), clock(tick, zone))
                 for tick in range(left, end, TICK_SECONDS))


def cell_rect(cell: Cell, left: int, span: int, split: bool, *,
              horizon_end: int | None = None, horizon_start: int | None = None) -> tuple[int, int, int, int]:
    right = left + span if horizon_end is None else min(left + span, horizon_end)
    known_left = left if horizon_start is None else max(left, horizon_start)
    x = timeline_x(max(known_left, cell.start), left, span)
    end = timeline_x(min(right, cell.end), left, span)
    width = max(0, end - x)
    y = ROW_TOP + cell.row * ROW_PITCH + cell.lane * ROW_LANE_PITCH
    return x, y, width - min(2, width // 8), (ROW_PITCH // 2 - 7 if split else ROW_PITCH - 7)


def _set(w, ident, method, *args):
    control = w._chrome.control(ident)
    return control is not None and w._render_memo.best_effort(control, method, *args)


def hide_guide(w):
    _layout_guide(w, False)
    _hide_listings(w)
    paint_header(w)


def prepare_guide(w):
    _layout_guide(w, True)
    w._label(HEADING, w.t('demo_guide' if w.demo_allowed() else 'guide_listings'))


def paint_empty_guide(w):
    _hide_listings(w)
    paint_clock(w, visible=False)


def _hide_listings(w):
    w._guide_marker_deadline = None
    for ident in (TITLE, METADATA, DESCRIPTION, RANGE, NOW, RATINGS, LOCAL_MATCH,
                  DAY, STATION, EPISODE, *range(120, 132), *range(140, 144)):
        _set(w, ident, 'setVisible', False)
    for tick in (*w._guide_ticks, *getattr(w, '_guide_job_icons', ())):
        w._render_memo.best_effort(tick, 'setVisible', False)


def _layout_guide(w, active):
    _set(w, GUIDE_SURFACE, 'setVisible', active)
    for ident in (109, 110, 118):
        _set(w, ident, 'setVisible', not active)
    if active:
        region = w._chrome.guide_region
        inset = guide_inset(region)
        pane = guide_panel_top(region)
        for ident in (GUIDE_HEADER, GUIDE_ACTIVE_TAB):
            _set(w, ident, 'setVisible', region == 'tabs')
        _set(w, HEADING, 'setPosition', 64, 32 if inset else 0)
        _set(w, CLOCK, 'setPosition', 1396, 32 if inset else 0)
        for ident in (HEADING, CLOCK):
            _set(w, ident, 'setHeight', 56 if inset else 34)
        _set(w, GUIDE_TIMELINE, 'setPosition', 64, AXIS_TOP - 3 + inset)
        _set(w, DAY, 'setPosition', 76, AXIS_TOP + inset)
        for row in range(GUIDE_ROWS):
            y = ROW_TOP + row * ROW_PITCH + inset
            _set(w, 460 + 2 * row, 'setPosition', 64, y)
            _set(w, 461 + 2 * row, 'setPosition', 64, y + ROW_STATION_HEIGHT)
        # XML surfaces sit behind pooled programme controls. The covered
        # slot's foreground controls are withdrawn wherever they are painted.
        _set(w, GUIDE_PANEL, 'setPosition', 64, pane)
        _set(w, GUIDE_PANEL, 'setHeight', GUIDE_PANEL_BOTTOM - pane)
        _set(w, GUIDE_PANEL_EDGE, 'setPosition', 64, pane)
        poster_x, poster_y, poster_width, poster_height = guide_poster(region)
        _set(w, 156, 'setPosition', poster_x, poster_y)
        _set(w, 156, 'setWidth', poster_width)
        _set(w, 156, 'setHeight', poster_height)
        for ident, x, dy in ((TITLE, 380, 16), (LOCAL_MATCH, 336, 22), (EPISODE, 336, 71), (DESCRIPTION, 336, 112),
                             (GUIDE_PANEL_DIVIDER, 1314, 25), (STATION, 1334, 25),
                             (METADATA, 1334, 66), (RATINGS, 1334, 105)):
            _set(w, ident, 'setPosition', x, pane + dy)
        context_bottom = 952 if region == 'pane' else 1016
        _set(w, DESCRIPTION, 'setHeight', context_bottom - pane - 121)
        _set(w, TITLE, 'setWidth', 888)
    # Shared notices and the footer move with the Guide and return to their
    # original XML positions on every other Hub route.
    rects = ((112, 64, ROW_TOP + inset + 12, 1792, 40), (114, 76, 1045, 880, 28),
             (113, 1334, min(pane + 306, GUIDE_PANEL_BOTTOM - 92), GUIDE_STATUS_WIDTH, 76), (115, 960, 1045, 884, 28)) if active else (
             (112, 80, 175, 1760, 40), (114, 80, 825, 1760, 40),
             (113, 80, 870, 1760, 80), (115, 80, 960, 1760, 36))
    for ident, left, top, width, height in rects:
        _set(w, ident, 'setPosition', left, top)
        # Artwork owns status width on the Hub's other routes.
        if active or ident != 113:
            _set(w, ident, 'setWidth', width)
        _set(w, ident, 'setHeight', height)


def paint_guide_notice(w, data):
    from .guide_response_ui import short_notice
    from .sync_status import enabled, guide_fill_warning, guide_line
    failure = getattr(w._guide_runtime, 'guide_size', None)
    if failure is not None and not data.loading and w._development_blocked is None:
        w._label(114, short_notice(w, failure))
        return
    key = ''
    show = enabled(w)
    if w._development_blocked is None:
        if getattr(w._guide_runtime, 'preview_display', False) and w._guide_runtime.ready:
            key = 'guide_cold_preview'
        elif data.state is not None and data.state.value not in ('ready', 'empty'):
            key = STATUS_KEYS[data.state.value]
        elif data.stale:
            key = 'guide_saved_listings'
        elif show:
            if scroll_listings_pending(w):
                key = 'preparing_guide'
            elif data.loading:
                key = 'live_loading'
    progress = guide_line(w) if show else ''
    status = w.t(key) if key and (not progress or key not in ('live_loading', 'preparing_guide')) else ''
    w._label(114, ' | '.join(filter(None, (status, guide_fill_warning(w), progress))))


def paint_clock(w, *, visible=None):
    """Refresh the header clock and live marker on the owner status tick."""
    guide = w.guide
    now = w.utc_now() if w._live_session is not None else guide.repository.now
    paint_header(w)
    if visible is None:
        visible = w._render_memo.values.get((w._chrome.control(DAY), 'setVisible')) == (True,)
    x, width = None, 0
    if visible:
        start, end = guide.repository.horizon
        x = now_position(now, guide.viewport, guide.span) if start <= now < end else None
        if x is not None:
            right = timeline_x(min(guide.viewport + guide.span, end), guide.viewport, guide.span)
            if right > GRID_LEFT:
                # The final live instant can quantize to the clipped edge.
                x = min(x, right - 1)
                width = min(4, right - x)
    if x is not None and width > 0:
        region = w._chrome.guide_region
        row_top = ROW_TOP + guide_inset(region)
        _set(w, NOW, 'setPosition', x, row_top - 6)
        _set(w, NOW, 'setWidth', width)
        # Draw dashes in the bottom gutter of each row instead of painting
        # a foreground line through programme letters. Never change the cells.
        apply = w._render_memo.best_effort
        count = min(guide.rows, len(guide.channels) - guide.top, GUIDE_ROWS - (region == 'pane'))
        for row, tick in enumerate(w._ensure_guide_ticks(count)):
            if row >= count:
                apply(tick, 'setVisible', False)
                continue
            placed = all((apply(tick, 'setPosition', x, row_top + (row + 1) * ROW_PITCH - 5),
                          apply(tick, 'setWidth', width), apply(tick, 'setHeight', 4)))
            apply(tick, 'setVisible', placed)
    else:
        for tick in w._guide_ticks:
            w._render_memo.best_effort(tick, 'setVisible', False)
    _set(w, NOW, 'setVisible', width > 0)


def station_rows(w, data):
    return (w._live_session is not None and w.guide.prepared_ready and w._guide_runtime.ready
            and (bool(w.guide.channels) or w.guide.source_filter is not None)
            and data.updated_at is not None)


def paint_source_notice(w):
    if w._guide_runtime.source_filter_missing and w._development_blocked is None:
        w._label(113, w.t('guide_source_missing'))


_JOB_ICONS = {
    'guide_flag_record': 'guide-record-dot.png',
    'guide_flag_skip': 'guide-skip-circle.png',
}


def _job_icon_texture(marker, width):
    return _JOB_ICONS.get(marker) if width >= JOB_ICON_SIZE + 12 else None


def guide_markers_due(w):
    """Withdraw an expired visible icon without polling the server or idle repainting."""
    deadline = getattr(w, '_guide_marker_deadline', None)
    return (deadline is not None and (
        w.utc_now() >= deadline
        or not w._live_session.guide_job_flags(w.guide.current_product)))


def raise_selected_cell(painted):
    for index, (cell, (x, y, width, height)) in enumerate(painted):
        if cell.selected:
            for _, (nx, ny, nw, nh) in painted[index + 1:]:
                if x < nx + nw and nx < x + width and y < ny + nh and ny < y + height:
                    painted.append(painted.pop(index))
                    break
            return


def paint_guide(w, retained, data):
    guide = w.guide
    region = w._chrome.guide_region
    inset = guide_inset(region)
    live = w._live_session is not None
    hittable = region != 'tabs' and not retained and w._guide_runtime.ready
    group = display_text(group_label(w.strings, guide.group), 100, w.strings) or w.t('unknown')
    if guide.source_filter is not None:
        group = w.t('guide_source_group', group=group, source=_source_label(w, guide.source_filter))
    horizon_end = guide.repository.horizon[1]
    limit = getattr(guide, 'timeline_limit', None)
    end = min(guide.viewport + guide.span, limit if limit is not None else horizon_end)
    if getattr(w._guide_runtime, 'cached_display', False):
        group = w.t('guide_cached_browse_label', group=group)
    w._label(RANGE, group)
    w._label(DAY, getattr(w, 'time_display', DEFAULT_TIME).date(guide.viewport, None))
    _set(w, RANGE, 'setVisible', region != 'tabs')
    for ident in (TITLE, METADATA, RATINGS, DAY, STATION, EPISODE,
                  *range(140, 144)):
        _set(w, ident, 'setVisible', True)
    axis_right = timeline_x(end, guide.viewport, guide.span)
    ticks = time_axis(guide.viewport, guide.span, horizon_end=end,
                      time_display=getattr(w, 'time_display', None))
    for index in range(4):
        ident = 140 + index
        if index < len(ticks):
            x, caption = ticks[index]
            _set(w, ident, 'setPosition', x + AXIS_INSET, AXIS_TOP + inset)
            _set(w, ident, 'setWidth', max(0, min(GRID_WIDTH // 4, axis_right - x) - AXIS_INSET))
            w._label(ident, caption)
        else:
            w._label(ident, '')

    cells = guide.cells(overscan=0)
    split_rows = {cell.row for cell in cells if cell.lane == 1}
    limited = guide.truncated
    cursor_row = None
    painted = []
    for cell in cells:
        if region == 'pane' and cell.row == GUIDE_ROWS - 1:
            continue
        x, y, width, height = cell_rect(cell, guide.viewport, guide.span, cell.row in split_rows,
                                        horizon_end=horizon_end, horizon_start=guide.repository.horizon[0])
        y += inset
        if width:
            painted.append((cell, (x, y, width, height)))
            if hittable and not cell.overflow:
                target = ('cell', cell.channel, cell.event_id, cell.start)
                if cell.event_start is not None:
                    target += (cell.event_start,)
                w._hit_plan.append(Hit((x, y, width, height), target))
        else:
            limited = True
            # Never borrow a live hit's pixel for a different airing's cursor.
            if cell.selected:
                cursor_row = cell.row
    from .guide_origin_labels import SETTING, label_for, labels_for
    from .guide_catalog_sources import SETTING as MATCH_SOURCES, display_name
    origins = labels_for(w.get_setting(SETTING), w._development_config) if live else {}
    auto_source = live and w.get_setting(MATCH_SOURCES) is True
    channels = guide.channels[guide.top:guide.top + guide.rows]
    for index in range(guide.rows):
        shown = index < len(channels) and not (region == 'pane' and index == GUIDE_ROWS - 1)
        _set(w, 120 + index, 'setVisible', shown)
        _set(w, 126 + index, 'setVisible', shown)
        if shown:
            channel = channels[index]
            original = label_for(origins, channel) or display_name(channel, guide, auto_source)
            if len(guide.members(channel.key)) > 1:
                original = w.t('guide_multiple_sources')
            name, source = _station(w, channel, original)
            w._label(120 + index, '› ' + name if index == cursor_row else name)
            w._label(126 + index, source)
    # Keep ordinary cells in stable pool slots when only focus changes.
    # Only raise the selected cell if a later rectangle actually covers it.
    raise_selected_cell(painted)
    w._ensure_pool(len(painted))
    flags_for = getattr(w._live_session, 'guide_job_flags', None)
    flags = flags_for(guide.current_product) if hittable and flags_for is not None else {}
    now = w.utc_now() if flags else None
    deadline = None
    gap_scope = slot_scope(w, data) if live and guide.group_numbers else None
    for index, (cell, (x, y, width, height)) in enumerate(painted):
        title = display_text(cell.title, 160, w.strings) or w.t('untitled')
        if gap_scope is not None and cell.event_id is None and not cell.overflow:
            title = w.t(gap_scope[0]) if cell.selected else ''
        if live and not guide.group_numbers and cell.event_id is None and not cell.overflow:
            title = station_label(guide.channel(cell.channel), title, w.strings)
        exact_start = cell.start if cell.event_start is None else cell.event_start
        marker = flags.get((cell.channel, cell.event_id, exact_start)) if now is not None and exact_start > now else None
        icon = _job_icon_texture(marker, width)
        if icon is not None:
            deadline = exact_start if deadline is None else min(deadline, exact_start)
        caption_top = 3 if cell.row in split_rows else ROW_CAPTION_TOP
        caption = ('› ' if cell.selected else '') + ('‹ ' if cell.continues_left else '') + title
        if cell.continues_right:
            caption += ' ›'
        draw(w, index, x, y, width, height + 3, caption, cell.selected,
             cell.event_id is None, gutter=0, caption_top=caption_top,
             job_icon=icon)
    w._guide_marker_deadline = deadline
    paint_clock(w, visible=True)
    _context(w, retained, gap_scope)
    status = getattr(getattr(w, '_guide_input', None), 'match_text', '')
    paint_match_badge(w, '' if retained else status)
    from .guide_response_ui import can_scroll_retained
    if region == 'grid' and (not channels or retained and not can_scroll_retained(w, data)):
        w._label(115, w.t('guide_empty_keys'))
    if guide.number_limit:
        w._label(113, w.t('guide_number_limit'))
    elif limited:
        w._label(113, w.t('guide_dense_notice'))


def _station(w, channel, original=None):
    number = display_text(channel.number, 32, w.strings) or ''
    name = display_text(channel.name, 100, w.strings) or w.t('unknown')
    source = display_text(original or w._source_label(channel.key), 80, w.strings) or ''
    return f'{number} {name}'.strip(), source


def _listing_time(w, seconds, *, compact=False):
    if 0 <= seconds <= MAX_EVENT_TIME:
        try:
            fmt = getattr(w, 'time_display', DEFAULT_TIME)
            return fmt.clock(seconds, None) if compact else fmt.stamp(seconds)
        except (OverflowError, OSError, ValueError):
            pass  # Even a valid UTC end may overflow in the local time zone.
    return w.t('time_unavailable')


def _local_facts(w, event):
    match = getattr(getattr(w, '_guide_input', None), 'match', None)
    getter = getattr(match, 'facts_for', None)
    result = getter(event) if getter is not None else None
    return result if type(result) is LocalFacts else None


def _context(w, retained, gap_scope):
    guide = w.guide
    channel = guide.channel(guide.selection.channel)
    title = station = metadata = episode = ''
    if retained:
        title = w.t('guide_retained_status', status=w.t('guide_unavailable' if w._guide_runtime.error else 'preparing_guide'))
    elif channel is None:
        title = w.t('guide_no_channels')
    else:
        event = guide.selected_event()
        multiple = event is None and len(guide.members(channel.key)) > 1
        station = ' · '.join(filter(None, _station(w, channel, w.t('guide_multiple_sources') if multiple else None)))
        if event is None:
            gap = (w.t((gap_scope or selected_delivery_gap(guide))[0]) if guide.group_numbers
                   else station_label(channel, strings=w.strings))
            title = gap or w.t('no_listing_selected')
            metadata = _listing_time(w, guide.selection.anchor, compact=True)
        else:
            title = display_text(event.title, 180, w.strings) or w.t('untitled')
            start = _listing_time(w, event.start, compact=True)
            stop = (_listing_time(w, event.end, compact=True)
                    if event.end is not None else w.t('unknown_end'))
            metadata = f'{start} – {stop}'
            episode = display_text(event.episode_title, 80, w.strings)
            facts = _local_facts(w, event)
            genres = getattr(facts, 'genres', ())
            displayed = replace(event.facts, genres=genres) if type(genres) is tuple and genres else event.facts
            cue = subtitle_line(displayed, w.strings)
            episode = ' · '.join(filter(None, (cue, episode if episode != title else '')))
    w._label(TITLE, title)
    w._label(METADATA, metadata)
    w._label(STATION, station)
    w._label(EPISODE, episode)


def paint_match_badge(w, status):
    artwork = {
        'local_match_movie': 'library-match.png',
        'local_match_episode': 'library-match.png',
        'local_match_show': 'library-possible.png',
        'local_match_possible_show': 'library-possible.png',
        'local_match_none': 'library-miss.png',
    }.get(status)
    shown = bool(artwork and _set(w, LOCAL_MATCH, 'setImage', w._texture_file(artwork)))
    _set(w, LOCAL_MATCH, 'setVisible', shown)


def clear_preview(w):
    # Withdraw old text before the next airing's title can be published.
    _set(w, DESCRIPTION, 'setVisible', False)
    _set(w, DESCRIPTION, 'setText', '')
    w._label(RATINGS, '')


def _preview_ratings(w, event, facts):
    certification = display_text(getattr(facts, 'mpaa', None) or event.content_rating, 24, w.strings)
    tomatometer = getattr(facts, 'tomatometer', None)
    value = getattr(facts, 'rating', None)
    quality = event.quality_rating
    if type(tomatometer) is int and 0 <= tomatometer <= 100:
        score = w.t('guide_tomatometer', rating=tomatometer)
    elif type(value) in (int, float) and 0 <= value <= 10:
        score = w.t('guide_kodi_rating', rating=f'{value:.1f}')
    else:
        score = (w.t('guide_quality_rating', rating=f'{quality:g}')
                 if type(quality) in (int, float) and 0 < quality <= 100 else '')
    return '  ·  '.join(filter(None, (certification, score)))


def paint_preview(w, retained=False):
    guide = w.guide
    body = ratings = ''
    channel = guide.channel(guide.selection.channel) if not retained else None
    if channel is not None:
        event = guide.selected_event()
        data = w._current_data() if guide.group_numbers and w._live_session is not None else None
        scope = slot_scope(w, data) if data is not None else None
        if event is None:
            if data is not None:
                body = w.t((scope or selected_delivery_gap(guide))[1])
            elif w._guide_runtime.cached_display:
                body = w.t('guide_cached_gap_detail')
            else:
                gap = station_label(channel, strings=w.strings)
                body = w.t('guide_station_detail' if gap else 'temporal_gap')
                if w._live_session is not None:
                    body += '\n' + w.t('guide_coverage_hint')
            if scope is None and guide.group_numbers and len(guide.members(channel.key)) > 1:
                hint = w.t('guide_choose_exact_source')
                body = body + '\n' + hint if data is not None else hint
        else:
            facts = _local_facts(w, event)
            ratings = _preview_ratings(w, event, facts)
            body = display_text(event.description, 820, w.strings) or w.t('no_description')
            if data is not None and scope is None and guide.selected_listing_conflict(event):
                body = w.t('guide_slot_conflict') + '\n\n' + body
            if guide.by_number and event.action_qualified and not guide.event_action_allowed(event):
                body += '\n\n' + w.t('guide_choose_exact_source')
    _set(w, DESCRIPTION, 'setVisible', _set(w, DESCRIPTION, 'setText', body))
    w._label(RATINGS, ratings)


def day_choices(start: int, end: int, zone: tzinfo | None = None, *,
                time_display=None, max_days=3) -> tuple[tuple[date, str, tuple[int, ...]], ...]:
    """Group bounded UTC slots by local date without inventing civil times.

    Current Hub products cover at most 72 hours. The cap also bounds this
    owner-side modal if handed a larger horizon. Include a clipped first slot.
    """
    if end <= start:
        return ()
    grouped: dict[date, tuple[str, list[int]]] = {}
    for slot in chain((start,), range(start - start % TICK_SECONDS + TICK_SECONDS,
                                      min(end, start + max_days * 86400), TICK_SECONDS)):
        stamp = local_stamp(slot, zone)
        day = stamp.date()
        if day not in grouped:
            label = time_display.date(slot, zone) if time_display is not None else stamp.strftime('%a %d %b %y')
            grouped[day] = (label, [])
        grouped[day][1].append(slot)
    return tuple((day, label, tuple(slots)) for day, (label, slots) in grouped.items())


def _scope(w):
    return w._chrome.command_activation('selection.anchor', '')


def choose_group(w, gui):
    route = w._route
    proof = _scope(w)
    groups = w.guide.groups
    if not groups:
        return
    current = groups.index(w.guide.group) if w.guide.group in groups else 0
    labels = [display_text(group_label(w.strings, key), 100, w.strings) or w.t('unknown') for key in groups]
    answer = dialog_for(w, gui).select(w.t('collection'), labels, preselect=current)
    chosen = command(tuple((group, '') for group in groups), answer)
    if (chosen is not None and not w._closed and w._route is route and w._guide_runtime.ready
            and proof.matches(_scope(w)) and chosen != w.guide.group
            and chosen in w.guide.groups):
        w.guide.set_group(chosen)
        route_fence(w)


def _source_label(w, source):
    projection = w.guide.projection.update(w.guide.repository.channels)
    if source not in projection.sources:
        return w.t('guide_source_no_listed_channels')
    label = display_text(projection.source_label_for(source), 100, w.strings) or w.t('unknown')
    if label.casefold() == w.t('all_sources').casefold():
        return w.t('source_duplicate_name', name=label,
                   fallback=w.t('source_ordinal', ordinal=projection.sources[source]))
    return label


def choose_source(w, gui):
    runtime, guide = w._guide_runtime, w.guide
    config = w._development_config
    route = w._route

    def current():
        return (not w._closed and w._route is route and runtime.ready and w.guide is guide
                and w._owns_input() and w._development_blocked is None
                and w.get_setting('development_metadata_enabled') is True and w._saved_config() == config)

    if config is None or not current():
        return
    proof = _scope(w)
    raw = w.get_setting(guide_source_filter.SETTING)
    projection = guide.projection.update(guide.repository.channels)
    sources = [None, *(source for source in projection.sources if source[0] == config.namespace)]
    if guide.source_filter not in sources:
        sources.append(guide.source_filter)
    labels = [w.t('all_sources'), *(_source_label(w, source) for source in sources[1:])]
    dialog = dialog_for(w, gui)
    title = w.t('guide_source')
    answer = dialog.select(title, labels, preselect=sources.index(guide.source_filter))
    if (type(answer) is not int or not 0 <= answer < len(sources) or not current()
            or not proof.matches(_scope(w)) or w.get_setting(guide_source_filter.SETTING) != raw):
        return
    chosen = sources[answer]
    if chosen == guide.source_filter and not runtime.source_filter_missing:
        return
    if not guide_source_filter.save(w, raw, config, chosen):
        dialog.ok(title, w.t('guide_source_save_failed'))
        return
    runtime.source_filter = chosen
    runtime.source_filter_missing = False
    guide.set_source_filter(chosen)
    route_fence(w)


def choose_time(w, gui):
    proof = _scope(w)
    horizon = w.guide.repository.horizon
    from .guide_cache_policy import request_page, time_range
    runtime = w._guide_runtime
    bounds = time_range(runtime) if getattr(runtime,'standard_cache',False) else None
    days = day_choices(*(bounds or horizon), time_display=getattr(w, 'time_display', None),
                       max_days=14 if bounds is not None else 3)
    def jump(when):
        if horizon[0] <= when < horizon[1]:
            w.guide.jump(when)
        elif bounds is not None:
            request_page(runtime,when,when)

    if not days:
        return

    def current():
        return (not w._closed and w.view == 'Guide' and w._guide_runtime.ready
                and w.guide.repository.horizon == horizon and proof.matches(_scope(w)))

    anchor = w.guide.selection.anchor
    day = local_stamp(anchor).date()
    index = next((i for i, entry in enumerate(days) if entry[0] == day), 0)
    entries = tuple((('day', n), caption) for n, (_, caption, _) in enumerate(days)) + (
        (('jump', (bounds or horizon)[0]), w.t('earliest')), (('jump', (bounds or horizon)[1] - 1), w.t('latest')))
    chosen = command(entries, dialog_for(w, gui).select(
        w.t('guide_day'), [caption for _, caption in entries], preselect=index))
    if chosen is None or not current():
        return
    kind, i = chosen
    if kind == 'jump':
        jump(i)
        return
    slots = days[i][2]
    selected = command(tuple((slot, '') for slot in slots), dialog_for(w, gui).select(
        w.t('date_offset'), [_listing_time(w, slot) for slot in slots],
        preselect=max(0, bisect_right(slots, anchor) - 1) if i == index else 0))
    if selected is not None and current():
        jump(selected)
