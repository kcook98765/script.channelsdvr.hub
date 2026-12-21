"""Read progress from admitted workers; update text only, never request work."""
from time import monotonic


def enabled(w):
    try:
        return w.get_setting('show_sync_progress') is not False
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return True


def _label(w, progress):
    if progress is None:
        return ''
    key, count, total = progress
    return w.t(key, count=count, total=total)


def listing_line(w):
    return _label(w, getattr(getattr(w, '_metadata_loader', None), 'listing_progress', None))


def saved_coverage(w):
    from .guide_cache_policy import archive_source
    from .guide_response_ui import current_preset
    runtime = w._guide_runtime
    warmer = getattr(runtime, '_disk_cache', None)
    if (not hasattr(warmer, 'coverage_status') or not getattr(runtime, 'standard_cache', False)
            or runtime._disk_profile is None):
        return None, ''
    config = w._development_config
    source = archive_source(runtime, config, cold=True)
    if source is None or not source.channels:
        return None, ''
    return warmer.coverage_status(config, source.profile, source.days, current_preset(w), source.storage_mode,
                                  (source.version, source.channels), source.now)


def coverage_details(w, days, coverage, pause):
    lines = [w.t('guide_fill_requested', days=days)]
    if coverage is None:
        lines.append(w.t('guide_saved_unchecked'))
    else:
        lines.append(w.t('guide_saved_nearby', count=coverage.contiguous))
        lines.append(w.t('guide_saved_breakdown', saved=coverage.saved, empty=coverage.empty,
                         missing=coverage.total-coverage.saved))
        if coverage.native:
            lines.append(w.t('guide_saved_native_omissions', count=coverage.native))
        if coverage.unproven:
            lines.append(w.t('guide_saved_unproven', count=coverage.unproven))
        if coverage.retry and not pause:
            lines.append(w.t('guide_retry_pending', count=coverage.retry))
        if coverage.reopen:
            lines.append(w.t('guide_retry_reopen', count=coverage.reopen))
        if coverage.exhausted:
            lines.append(w.t('guide_retry_exhausted', count=coverage.exhausted))
    if pause:
        lines.append(w.t('guide_estimate_paused'))
    elif coverage is not None and coverage.estimate is not None:
        lines.append(w.t('guide_estimate_ready', count=coverage.estimate, total=coverage.total))
    elif coverage is not None:
        lines.append(w.t('guide_estimate_sampling'))
    return '\n'.join(lines)


def guide_line(w):
    if w._development_blocked is not None:
        return ''
    label = listing_line(w)
    if label:
        return label
    warmer = getattr(w._guide_runtime, '_disk_cache', None)
    if hasattr(warmer, 'coverage_status'):
        saved, pause = saved_coverage(w)
        if saved is not None and saved.saved < saved.total:
            key = 'guide_saved_progress_retry' if saved.retry and not pause else 'guide_saved_progress'
            return w.t(key, saved=saved.saved, total=saved.total, pending=saved.retry)
    else:
        progress = getattr(warmer, 'fill_progress', None)
        if progress is not None and (progress.checked < progress.total or progress.pending):
            return w.t('guide_fill_progress', checked=progress.checked, total=progress.total, pending=progress.pending)
    return w.t('sync_guide_cache') if getattr(warmer, 'active', False) else ''


def guide_fill_warning(w):
    if w._development_blocked is not None:
        return ''
    warmer = getattr(w._guide_runtime, '_disk_cache', None)
    status = getattr(warmer, 'status', None)
    if hasattr(warmer, 'coverage_status'):
        saved, pause = saved_coverage(w)
        if pause:
            return w.t('guide_fill_storage_paused')
        if saved is not None and status == 'unavailable':
            return w.t('guide_fill_unavailable')
        return (w.t('guide_fill_gaps') if saved is not None
                and (saved.retry or saved.reopen or saved.exhausted) else '')
    if status in ('unavailable', 'storage_paused'):
        return w.t('guide_fill_' + status)
    progress = getattr(warmer, 'fill_progress', None)
    if progress is not None and (progress.failed or progress.pending):
        return w.t('guide_fill_gaps')
    return ''


def recordings_line(w, data):
    if w._live_session is None or not enabled(w) or w._development_blocked is not None:
        return ''
    controller = getattr(w._recording_ui, 'older', None)
    progress = getattr(controller, 'listing_progress', None)
    if progress is not None:
        return _label(w, progress)
    progress = getattr(getattr(w, '_metadata_loader', None), 'listing_progress', None)
    if data.loading or progress is not None and progress[0] in ('sync_recordings', 'sync_recordings_count'):
        return _label(w, progress) or w.t('live_loading')
    return ''


def status_tick(w):
    if (w._closed or not w.initialized or w._live_session is None
            or w.view not in ('Guide', 'DVR', 'Search', 'Recordings')):
        return
    now = monotonic()
    if w._status_tick is not None and now - w._status_tick < 1:
        return
    if w.view == 'Search':
        search = w._search_ui
        publication = search.publication
        search.tick()
        if publication is not search.publication:
            w.render()
    elif w.view == 'Guide':
        from .guide_screen import guide_markers_due, paint_clock, paint_guide_notice
        paint_guide_notice(w, w._current_data())
        paint_clock(w)
        if w._chrome.guide_record_changed() or w._chrome.guide_watch_changed() or guide_markers_due(w):
            w.render()
    elif w.view == 'DVR':
        w._label(114, w._current_data().banner)
    else:
        from .ui_recordings import progress_notice
        data = w._current_data()
        w._label(116, recordings_line(w, data))
        if w.library.mode == 'Continue' and progress_notice(w, data) != w._continue_notice:
            w.render()
    w._status_tick = now
