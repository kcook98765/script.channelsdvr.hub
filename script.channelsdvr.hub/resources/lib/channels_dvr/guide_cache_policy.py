"""Owner-side policy for the standard cache. Neither SDK file I/O nor HTTP here."""
from time import monotonic

from .guide_archive_page import ArchiveSource, COMPACT_ARCHIVE_MIN_CHANNELS
from .guide_disk_cache import MAX_VIEWPORT_KEYS, browse_until, guide_days
from .guide_limits import COMPACT_SLOTS, DAY_BATCH, DAY_SECONDS, SLOT, refresh_interval, response_preset
from .guide_storage_budget import SETTING, storage_mode

RIGHT_OVERLAP = DAY_BATCH + 7200


def same_view(runtime, context, allow_preview_route):
    w = runtime.window
    if context.view == w.view and context.revision == runtime.revision:
        return True
    # The cold read covers the same catalog when Settings returns directly to Guide.
    return (allow_preview_route and context.preview_requested
            and context.view == 'Settings' and w.view == 'Guide' and w._route.parent is None
            and context.revision + 1 == runtime.revision)


def preview_options(runtime, session, slots):
    if (slots != COMPACT_SLOTS or session.actual_version is not None
            or runtime.display is not None and not runtime.preview_display):
        return {}
    options = {'allow_cold_preview': True}
    if runtime.standard_cache:
        try:
            options['preview_profile'] = runtime.window._recording_ui._programme_profile()
        except (AttributeError, RuntimeError, ValueError):
            pass
    return options


def _current_preview(runtime, source):
    w = runtime.window
    session = w._live_session
    return (session is not None and not session.loading and session.actual_version is None
            and session.incarnation is source.owner and session._generation == source.metadata_generation
            and w._recording_ui._current_config() == w._development_config)


def preview_ready(runtime, product):
    w = runtime.window
    return (not w._closed and runtime._mode is None and runtime.error is None
            and runtime.result is None and w.view == 'Guide' and w._development_blocked is None
            and product is runtime.display.index_product and _current_preview(runtime, product.source))


def accepts_preview(runtime, context, source):
    return (context.preview_accepted and _current_preview(runtime, source)
            and (runtime.preview_display or
                 (runtime.window.guide.current_product is None and runtime.display is None)))


def archive_source(runtime, config, *, cold=False):
    w=runtime.window
    session=getattr(w,'_live_session',None)
    if (not runtime.standard_cache or config is None or session is None
            or runtime.cache_resetting or runtime._cache_invalid):
        return None
    version = getattr(session, 'actual_version', None)
    channels = w.repository.channels if version is not None else ()
    if version is None and cold and runtime.preview_display and runtime.ready:
        preview = runtime.display.index_product.source
        version, channels = preview.version, preview.channels
    if version is None:
        return None
    if runtime._disk_profile is None:
        try:
            runtime._disk_profile=w._recording_ui._programme_profile()
        except (AttributeError,RuntimeError,ValueError):
            return None
    return ArchiveSource(runtime._disk_profile,version,channels,
                         w.utc_now(),guide_days(w.get_setting('guide_cache_days')),True,
                         storage_mode(w.get_setting(SETTING)), native_roster=True)


def warm(runtime, tick):
    w=runtime.window
    if not runtime.standard_cache or tick<runtime._next_disk_check:
        return
    runtime._next_disk_check=tick+1
    config=w._recording_ui._current_config() if not w._closed and w._live_session is not None else None
    source=archive_source(runtime,config,cold=True)
    if source is None or not source.channels:
        runtime._disk_cache.tick(tick,None,None,0,0)
        return
    if (not runtime.ready or runtime.context is not None or not w._metadata_loader.work_quiet
            or runtime._request is not None
            or w._playback_ui.live_pending
            or w.view not in ('Guide','Dashboard') or not w._owns_playback_foreground()
            or w._route.parent is not None or tick-runtime._last_input<3
            or (w.view=='Guide' and w._chrome.guide_region!='grid')):
        runtime._disk_cache.cancel()
        return
    runtime._disk_cache.tick(tick,config,source.profile,source.now,
                            refresh_interval(w.get_setting('guide_refresh_hours')),source.days,
                            guide_preset=response_preset(w.get_setting('guide_response_limit')),
                            storage_mode=source.storage_mode, fill_catalog=(source.version, source.channels))


def refresh_now_gap(runtime, tick):
    """Recheck an empty saved slot at Now without dismissing the saved page."""
    w = runtime.window
    if (not refresh_interval(w.get_setting('guide_refresh_hours'))
            or tick - runtime._last_input < 3
            or runtime._request is not None or runtime.result is not None):
        return
    guide = w.guide
    now = w.utc_now()
    slot = now - now % SLOT
    anchor = guide.selection.anchor
    if not slot <= anchor < slot + SLOT or guide.selected_event() is not None:
        return
    if getattr(guide, 'native', None) is not None:
        return  # The ordinary exact-slot worker rechecks native empty or sparse delivery.
    runtime._next_auto_attempt = tick + 900
    runtime.request(guide.viewport, focus=anchor, background=True)


def time_range(runtime):
    source=archive_source(runtime,getattr(runtime.window,'_development_config',None))
    if source is None:
        return None
    return source.now-source.now%SLOT,browse_until(source.now,source.days)


def request_page(runtime, start, focus, *, scroll=False):
    bounds=time_range(runtime)
    if bounds is None or not bounds[0]<=focus<bounds[1]:
        return False
    options = {"scroll": True} if scroll else {}
    runtime.request(max(bounds[0],start),focus=focus,background=True,prefer_cache=True,**options)
    return True


def viewport_keys(guide):
    if len(guide.repository.channels) < COMPACT_ARCHIVE_MIN_CHANNELS:
        return None
    if guide.by_number and guide.channel_preferences is not None and guide.channel_preferences[1]:
        # The existing filtered duplicate-number fallback has a page-wide
        # observation budget. Preserve its row mapping with a full page.
        return None
    keys = guide.viewport_keys(guide.rows)
    if len(keys) > MAX_VIEWPORT_KEYS:
        keys = guide.viewport_keys()
    return keys if len(keys) <= MAX_VIEWPORT_KEYS else None


def cover_rows(runtime):
    w = runtime.window
    if (not runtime.cached_display or not runtime.ready or runtime.context is not None
            or runtime._request is not None or runtime.result is not None
            or not w._metadata_loader.work_quiet or not w._owns_input() or w._playback_ui.live_pending
            or w._route.parent is not None or w._chrome.guide_region != 'grid'):
        return
    guide = w.guide
    src = guide.current_product.source
    if src.viewport_keys is None:
        return
    keys = viewport_keys(guide)
    if keys is not None and src.viewport_keys.issuperset(guide.viewport_keys()):
        return
    tick = monotonic()
    attempt = (src.ticket, guide.group, guide.source_filter, keys)
    if runtime._rows_attempt is not None and runtime._rows_attempt[0] == attempt and tick < runtime._rows_attempt[1]:
        return
    runtime._rows_attempt = (attempt, tick + .25)
    runtime.request(src.horizon[0], focus=guide.selection.anchor, background=True,
                    prefer_cache=True, rows_refresh=True)


def extend_right(runtime) -> None:
    """Stage the next window ahead of an actual Right move, with overlap."""
    w = runtime.window
    if (not runtime._prefer_day or runtime.context is not None
            or not runtime.ready or not w._metadata_loader.work_quiet):
        return
    start, end = w.guide.repository.horizon
    current = w.guide.selection.anchor
    archive = runtime._archive_source(getattr(w, '_development_config', None))
    if archive is None:
        if runtime.standard_cache or end-start != DAY_SECONDS or not end-DAY_BATCH <= current < end:
            return
    elif not end-3600 <= current < end:
        return
    tick = monotonic()
    if tick < runtime._next_edge_attempt:
        return
    runtime._next_edge_attempt = tick + 15
    if runtime.standard_cache:
        bounds = time_range(runtime)
        if bounds is not None and end<bounds[1]:
            # Stay inside the displayed page and leave room for the next time slot.
            request_page(runtime, max(start, end-2*3600), current)
    else:
        runtime.request(end - RIGHT_OVERLAP, focus=current, background=True)


def cover_scroll(runtime) -> None:
    w = runtime.window
    if (not runtime._scroll_direction or w.view != 'Guide' or runtime.context is not None
            or runtime._request is not None or runtime.result is not None or not runtime.ready
            or not w._metadata_loader.work_quiet or not w._owns_input() or w._playback_ui.live_pending
            or w._chrome.guide_region != 'grid'):
        return
    bounds = time_range(runtime)
    if bounds is None:
        return
    first, limit = bounds
    guide = w.guide
    left, right = guide.repository.horizon
    viewport = guide.viewport
    visible_end = min(limit, viewport + guide.span)
    # A dense miss returns a page only as wide as the viewport. Prefetching
    # the same start when fully covered cannot extend the display or warm
    # beyond it; after the throttle it otherwise repeats indefinitely.
    dense = len(w.repository.channels) >= COMPACT_ARCHIVE_MIN_CHANNELS
    missing = viewport < left or visible_end > right
    if dense and not missing:
        return
    # Ordinary six-hour pages can cover the next step without moving focus.
    ahead = runtime._scroll_direction > 0 and right < limit and visible_end + 2*SLOT >= right
    behind = runtime._scroll_direction < 0 and left > first and viewport - 2*SLOT <= left
    if not (missing or ahead or behind):
        return
    # Dense disk misses can return only four compact slots. Anchor at the
    # visible viewport so those validated slots cover the screen, not overlap
    # behind it as the ordinary six-hour disk preview does.
    product = getattr(guide, 'current_product', None)
    overlap = (0 if dense or product is not None and getattr(product.source, 'native_roster', False) else
               (6*SLOT if runtime._scroll_direction < 0 else 2*SLOT))
    start = max(first, viewport - overlap)
    # One worker and one latest viewport. Do not queue or replay keypresses.
    tick = monotonic()
    if runtime._scroll_attempt is not None and runtime._scroll_attempt[0] == start and tick < runtime._scroll_attempt[1]:
        return
    runtime._scroll_attempt = (start, tick + 2)
    request_page(runtime, start, guide.selection.anchor, scroll=True)


def scroll_relevant(guide, horizon, *, dense):
    """Do not replace a current viewport with less useful staged coverage."""
    begin, end = horizon
    viewport = guide.viewport
    if not begin <= viewport < end:
        return False
    visible_end = viewport + guide.span
    if guide.timeline_limit is not None:
        visible_end = min(visible_end, guide.timeline_limit)
    before_start, before_end = guide.repository.horizon
    before = max(0, min(before_end, visible_end) - max(before_start, viewport))
    after = max(0, min(end, visible_end) - viewport)
    # Sparse equal-coverage prefetch can enlarge coverage in the intended
    # direction. A full-width dense result cannot win by reloading the same range.
    return after > before if dense else after >= before


def scroll_listings_pending(window) -> bool:
    g = window.guide
    end = getattr(g, 'timeline_limit', None)
    if end is None:
        return False
    left, right = g.repository.horizon
    return g.viewport < left or min(end, g.viewport+g.span) > right


def staged_anchor(runtime, context, horizon):
    """A speculative window must not yank a viewer back toward its request."""
    guide = runtime.window.guide
    begin, end = horizon
    current = guide.selection.anchor
    bookmark = guide.bookmark()
    if (context.queued_right_from == bookmark and context.right_boundary is not None
            and begin <= context.right_boundary < end):
        return context.right_boundary
    if begin <= guide.viewport and begin <= current < end:
        return current
    focus = context.staged_focus
    if (context.right_boundary is None and context.staged_bookmark == bookmark
            and focus is not None and begin <= focus < end):
        # Explicit edge/Now movement or a due refresh; use the planned
        # focus only when the user has not moved since the request.
        return focus
    return None
