"""Local timer draft based on an exact selected channel. No DVR mutation."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .manual_timer import ManualTimer
from .pass_browser import display_text
from .recording_commands import RecordingError
from .ui_modal import dialog_for


def show(w, gui):
    w._dispatcher.assert_owner()
    cfg = w._recording_ui._current_config()
    guide = w.guide
    channel = guide.channel(guide.selection.channel)
    if cfg is None or channel is None:
        return
    dialog = dialog_for(w, gui)
    layout, route = w._chrome.layout, w._route

    def current():
        return (w._owns_input() and w._route is route and w._chrome.layout is layout
                and w.guide is guide and w._recording_ui._current_config() == cfg
                and guide.selection.channel == channel.key)

    def integer(key, default, low, high):
        value = dialog.input(w.t(key), defaultt=str(default))
        if not value or not current():
            return None
        if type(value) is not str or not value.isascii() or not value.isdecimal() or len(value) > 4:
            raise ValueError
        result = int(value)
        if not low <= result <= high:
            raise ValueError
        return result

    try:
        minutes = integer('manual_timer_start', 60, 30, 2880)
        if minutes is None:
            return
        length = integer('manual_timer_length', 30, 1, 240)
        if length is None:
            return
        now = w.utc_now()
        # Round up to the next whole minute, keeping the explicit delay.
        start = min((now + 59) // 60 * 60 + minutes * 60, (now + 2880 * 60) // 60 * 60)
        utc = datetime.fromtimestamp(start, timezone.utc)
        wall = datetime(utc.year, utc.month, utc.day, utc.hour, utc.minute)
        catalogue = [{'id': c.key.channel_id, 'number': c.number} for c in guide.repository.channels
                     if c.key.namespace == cfg.namespace]
        plan = ManualTimer.build(channel.number, w.t('manual_timer_default'), wall, ZoneInfo('UTC'), length,
                                 public_channels=catalogue, now=now)
        name = display_text(channel.name, 72, w.strings) or ''
        if current():
            dialog.textviewer(w.t('manual_timer_heading'), w.t('manual_timer_review',
                channel=f'{plan.channel} {name}'.strip(), start=w.time_display.stamp(plan.start),
                end=w.time_display.stamp(plan.end), minutes=length))
    except (ValueError, TypeError, OverflowError, OSError, RecordingError, ZoneInfoNotFoundError):
        if current():
            dialog.ok(w.t('manual_timer_heading'), w.t('manual_timer_bad'))
