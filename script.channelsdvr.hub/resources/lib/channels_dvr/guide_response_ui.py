"""Localized Guide size notices from preset keys and numeric transport evidence."""
from dataclasses import replace

from .guide_disk_cache import guide_days
from .guide_limits import MIB, RESPONSE_LIMITS, response_preset
from .guide_storage_budget import SETTING as STORAGE_SETTING, storage_mode
from .ui_text import text

SETTING = 'guide_response_limit'


def current_preset(w):
    return response_preset(w.get_setting(SETTING))


def presentation(runtime, base):
    w = runtime.window
    if runtime.guide_size is not None and not base.loading:
        base = replace(base, message=failure_text(w, runtime.guide_size))
    if runtime.cached_display and runtime.ready:
        return replace(base, items=runtime.display.index_product.events, loading=False,
                       stale=True, can_browse=True)
    if runtime.preview_display and runtime.ready:
        label = w.t('guide_cold_preview')
        return replace(base, items=runtime.display.index_product.events, can_browse=True,
                       banner=label, message=label)
    if runtime.ready:
        return replace(base, can_browse=False) if base.loading else base
    strings = w.strings
    status = text(strings, 'guide_unavailable' if runtime.error else 'preparing_guide')
    if w.guide.current_product is not None:
        status = text(strings, 'guide_retained_status', status=status)
    return replace(base, can_browse=False,
        banner=text(strings, 'status_with_warning', status=base.banner, warning=status),
        message=text(strings, 'index_notice', message=base.message, status=status))


def can_scroll_retained(w, base):
    """Allow movement within the verified display after an oversized refresh."""
    runtime = w._guide_runtime
    product = w.guide.current_product
    session = w._live_session
    return (runtime.guide_size is not None and runtime._request is None and runtime._mode is None
            and session is not None and w._development_blocked is None and not base.loading
            and product is not None and bool(product.events)
            and product.events is base.items and product.source.fetched_at == base.updated_at
            and product.source.version == session.actual_version)


def short_notice(w, failure):
    preset = next(key for key, limit in RESPONSE_LIMITS.items() if limit == failure.limit)
    if preset == 'large':
        return w.t('guide_size_max_short')
    next_preset = w.t('guide_limit_' + ('standard' if preset == 'low' else 'large'))
    return w.t('guide_size_short', preset=next_preset)


def failure_text(w, failure, *, current=None):
    preset = next(key for key, limit in RESPONSE_LIMITS.items() if limit == failure.limit)
    size = (w.t('guide_size_advertised', count=f'{failure.advertised_bytes:,}')
            if failure.advertised_bytes is not None
            else w.t('guide_size_over_limit', limit=failure.limit // MIB))
    help_key = ('guide_size_' + preset + '_help' if current is None or current == preset or preset == 'large'
                else 'guide_size_retry_current')
    return w.t('guide_size_failure', size=size, preset=w.t('guide_limit_' + preset),
               help=w.t(help_key))


def diagnostic(w):
    preset = current_preset(w)
    body = w.t('guide_limit_effective', preset=w.t('guide_limit_' + preset))
    runtime = w._guide_runtime
    if (w._live_session is not None and runtime._mode is None
            and w._development_blocked is None and w._saved_config() == w._development_config):
        if runtime.guide_size is not None:
            body += '\n' + w.t('guide_size_last', error=failure_text(w, runtime.guide_size, current=preset))
        failure = runtime._disk_cache.size_failure(w._development_config, preset)
        if failure is not None:
            body += '\n' + w.t('guide_size_cache', error=failure_text(w, failure))
        from .sync_status import coverage_details, saved_coverage
        saved, pause = saved_coverage(w)
        body += '\n\n' + coverage_details(w, guide_days(w.get_setting('guide_cache_days')), saved, pause)
        mode = storage_mode(w.get_setting(STORAGE_SETTING))
        report = runtime._disk_cache.storage_report(w._development_config, runtime._disk_profile,
                                                    mode)
        if report is not None:
            body += '\n' + w.t('guide_storage_mode', mode=w.t('guide_storage_mode_' + mode))
            body += '\n' + w.t('guide_storage_usage', used=f'{report.used / MIB:,.2f}',
                               target=f'{report.target / MIB:,.2f}')
            if report.reason:
                body += '\n' + w.t('guide_storage_' + report.reason)
        elif pause:
            body += '\n' + w.t('guide_storage_' + pause)
    return body
