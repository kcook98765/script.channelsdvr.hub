"""Explicit bounded DVR-guide export search. Export rows are display only."""
from threading import Event as Done, Thread
from time import monotonic

from .guide_other_times_xmltv import parse_other_times_xmltv
from .metadata_http import ChannelsMetadataClient, MetadataError
from .live_loader import DevelopmentConfig
from .pass_browser import display_text
from .ui_modal import dialog_for, modal_input

FULL_SECONDS = 14 * 86400
EXPORT_WINDOWS = (FULL_SECONDS, 86400, 6 * 3600, 3600)
MAX_BYTES = 8 * 1024 * 1024


def export_config(w):
    try:
        if w.view == 'Guide' and w._guide_runtime.ready and w._guide_runtime._mode is None:
            config = w._recording_ui._current_config()
            return config if type(config) is DevelopmentConfig else None
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return None
    return None


def _receive(config, selected, now, stop):
    client = ChannelsMetadataClient(
        config.origin, namespace=config.namespace, expected_version=config.expected_version,
        timeout=6, max_bytes=MAX_BYTES, request_budget=1 + len(EXPORT_WINDOWS))
    client.verify_status()
    if stop.is_set():
        return None
    for index, duration in enumerate(EXPORT_WINDOWS):
        if stop.is_set():
            return None
        try:
            body = client.guide_xmltv(duration)
        except MetadataError as exc:
            if exc.code != 'response_too_large' or index + 1 == len(EXPORT_WINDOWS):
                raise
            continue
        if stop.is_set():
            return None
        parsed = parse_other_times_xmltv(body, selected, now=now,
                                        requested_range=(now, now + duration))
        return parsed, duration


def search_dvr_guide(w, gui, selected):
    config = export_config(w)
    anchor = w._chrome.selection
    if config is None or anchor is None or w.selected_indexed_event() is not selected:
        return
    stop, done = Done(), Done()
    if getattr(w, '_guide_xmltv_request', None) is not None and not w._guide_xmltv_request.is_set():
        dialog_for(w, gui).ok(w.t('guide_export_title'), w.t('guide_export_busy'))
        return
    w._guide_xmltv_request = done
    now, outcome = w.utc_now(), []

    def read():
        try:
            result = _receive(config, selected, now, stop)
            if result is not None and not stop.is_set():
                outcome.append(result)
        except Exception:
            pass  # Do not expose private server, feed contents, or URLs in error text.
        finally:
            done.set()

    with modal_input(w):
        progress = None
        try:
            Thread(target=read, name='channels-guide-export-read', daemon=True).start()
            if not done.wait(0.2):
                progress = gui.DialogProgress()
                progress.create(w.t('guide_export_title'), w.t('guide_export_wait'))
                until = monotonic() + 14
                while not done.wait(0.1):
                    if progress.iscanceled():
                        stop.set()
                        return
                    if monotonic() >= until:
                        stop.set()
                        break
        except (RuntimeError, AttributeError):
            stop.set()
        finally:
            if progress is not None:
                progress.close()
    if (not w._owns_input() or export_config(w) != config
            or not w._chrome.selection_current(anchor) or w.selected_indexed_event() is not selected):
        return
    dialog = dialog_for(w, gui)
    heading = w.t('guide_export_title')
    if not outcome or stop.is_set():
        dialog.ok(heading, w.t('guide_export_unavailable'))
        return
    page, duration = outcome[0]
    fmt = w.time_display.stamp
    lines = []
    if page.observed_range:
        lines.append(w.t('guide_export_range', start=fmt(page.observed_range[0]), end=fmt(page.observed_range[1])))
    lines.append(w.t('guide_export_partial'))
    if duration < FULL_SECONDS:
        lines.append(w.t('guide_export_shorter', hours=duration // 3600))
    if page.programme_cap_reached or page.results_truncated:
        lines.append(w.t('guide_export_limited'))
    lines.append('')
    for row in page.airings:
        station = display_text(row.channel_label, 150, w.strings) or w.t('unknown')
        lines.append(w.t('guide_export_airing', start=fmt(row.start), station=station))
    if not page.airings:
        lines.append(w.t('guide_export_none'))
    dialog.textviewer(heading, '\n'.join(lines))
