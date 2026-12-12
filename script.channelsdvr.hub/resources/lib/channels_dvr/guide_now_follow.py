"""Follow wall time on the live Guide grid without moving an ahead-of-Now browse."""
from dataclasses import replace

from .guide_limits import SLOT


def advance(guide, now):
    """Move the timeline to the current slot; keep any still-visible selection."""
    first, last = guide.repository.horizon
    slot = now - now % SLOT
    if not first <= now < last or slot <= guide.viewport:
        return False
    viewport = min(slot, max(first, last - guide.span))
    if viewport <= guide.viewport:
        return False
    selection = guide.selection
    guide.viewport = viewport
    if selection.channel is not None:
        event = guide.selected_event()
        if event is not None and event.start < viewport + guide.span and guide.extent(event) > viewport:
            if not viewport <= selection.anchor < viewport + guide.span:
                guide.selection = replace(selection, anchor=max(viewport, event.start))
        elif event is not None or not viewport <= selection.anchor < viewport + guide.span:
            guide._at(selection.channel, min(now, viewport + guide.span - 1))
    return True


class GuideNowFollow:
    def __init__(self):
        self._attempt_at = 0.0
        self._source = None

    def poll(self, w, tick):
        live = w._live_session
        if w.view != 'Guide' or live is None or w._route.parent is not None:
            return False
        runtime, guide = w._guide_runtime, w.guide
        if (w._chrome.guide_region != 'grid' or w._development_blocked is not None
                or not runtime.ready or not w._owns_playback_foreground()
                or tick - runtime._last_input < 2):
            return False
        if self._source is not live.incarnation:
            self._source, self._attempt_at = live.incarnation, 0.0
        now = w.utc_now()
        slot = now - now % SLOT
        changed = advance(guide, now)
        # Only fetch once the clock actually needs an uncached slot. Keep the
        # previous grid visible, and let the existing worker coalesce work.
        _, end = guide.repository.horizon
        if (slot > guide.viewport and slot + guide.span > end and tick >= self._attempt_at
                and runtime.context is None and runtime._request is None and w._metadata_loader.work_quiet):
            self._attempt_at = tick + 60
            runtime.request(slot, focus=now, background=True)
        return changed
