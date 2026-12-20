"""Review and confirm a timed recording against an exact selected channel."""
from datetime import datetime, timezone

from .dvr_write_controls import MANUAL_RECORD_CREATE
from .manual_timer import ManualTimer
from .pass_browser import display_text
from .recording_commands import RecordingError
from .ui_modal import dialog_for, guarded_confirmation


def show(w, gui):
    w._dispatcher.assert_owner()
    if getattr(w._guide_runtime, 'preview_display', False):
        return
    cfg = w._recording_ui._current_config()
    guide, session = w.guide, w._live_session
    channel = guide.timer_channel()
    if (cfg is None or channel is None or channel.key.namespace != cfg.namespace
            or session is None or not w._owns_playback_foreground()):
        return
    dialog = dialog_for(w, gui)
    layout, route = w._chrome.layout, w._route
    repository, epoch = guide.repository, session._catalog_epoch

    def current():
        try:
            return (w._owns_playback_foreground() and w._route is route and w._chrome.layout is layout
                    and w.guide is guide and guide.repository is repository
                    and w._live_session is session and session._catalog_epoch == epoch
                    and w._recording_ui._current_config() == cfg
                    and guide.timer_channel() is channel)
        except Exception:
            return False

    def integer(key, default, low, high, presets):
        labels = [w.t('manual_timer_minutes', minutes=value) for value in presets] + [w.t('manual_timer_custom')]
        choice = dialog.select(w.t(key), labels, preselect=presets.index(default))
        if not current() or type(choice) is not int or not 0 <= choice <= len(presets):
            return None
        if choice < len(presets):
            return presets[choice]
        value = dialog.input(w.t(key))
        if not value or not current():
            return None
        if type(value) is not str or not value.isascii() or not value.isdecimal() or len(value) > 4:
            raise ValueError
        result = int(value)
        if not low <= result <= high:
            raise ValueError
        return result

    try:
        minutes = integer('manual_timer_start', 60, 31, 2880, (31, 60, 90, 120, 240))
        if minutes is None:
            return
        length = integer('manual_timer_length', 30, 1, 240, (3, 5, 15, 30, 60, 90, 120, 240))
        if length is None:
            return
        now = w.utc_now()
        # Round up to the next whole minute, keeping the explicit delay.
        start = min((now + 59) // 60 * 60 + minutes * 60, (now + 2880 * 60) // 60 * 60)
        utc = datetime.fromtimestamp(start, timezone.utc)
        wall = datetime(utc.year, utc.month, utc.day, utc.hour, utc.minute)
        catalogue = [{'id': c.key.channel_id, 'number': c.number} for c in guide.repository.channels
                     if c.key.namespace == cfg.namespace]
        plan = ManualTimer.build(channel.number, w.t('manual_timer_default'), wall, timezone.utc, length,
                                 public_channels=catalogue, now=now)
        name = display_text(channel.name, 72, w.strings) or ''
        if not current():
            return
        summary = w.t('manual_timer_review', channel=f'{plan.channel} {name}'.strip(),
                      start=w.time_display.stamp(plan.start), end=w.time_display.stamp(plan.end), minutes=length)
        confirm = guarded_confirmation(gui, dialog)
        if confirm is None or not w.dvr_write_allowed(MANUAL_RECORD_CREATE):
            dialog.textviewer(w.t('manual_timer_heading'), summary + '\n\n' + w.t('dvr_operation_disabled'))
        elif current():
            try:
                accepted = confirm(w.t('manual_timer_heading'), summary + '\n\n' + w.t('manual_timer_confirm')) is True
            except Exception:
                return  # Unable to complete this review. Never dispatch a timer.
            if accepted and current():
                w._recording_ui.request_manual(plan, channel.key, current=current)
    except (ValueError, TypeError, OverflowError, OSError, RecordingError):
        if current():
            dialog.ok(w.t('manual_timer_heading'), w.t('manual_timer_bad'))
