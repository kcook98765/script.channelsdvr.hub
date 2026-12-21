"""Owner-thread confirmation and cancellable worker handoff for cache maintenance."""
from threading import Thread
from time import sleep

from .cache_lifecycle import CacheBlocked, RESET_ALL, RESET_GUIDE, finish_reset, mark_reset
from .ui_modal import dialog_for, guarded_confirmation

ACTIONS = {
    'cache.clear_guide': (RESET_GUIDE, 'cache_clear_guide', 'cache_clear_guide_help'),
    'cache.clear_all': (RESET_ALL, 'cache_clear_all', 'cache_clear_all_help'),
}


class CacheMaintenance:
    def __init__(self, window, gui):
        self.w, self.gui = window, gui
        self._task = None
        self._thread = None
        self._finished = None
        self._cleared_memory = False

    @property
    def clearing_recordings(self):
        return self._task is not None and self._task[0] == RESET_ALL

    @property
    def working(self):
        return self._thread is not None and self._thread.is_alive()

    def drain_on_exit(self):
        """Hold the Kodi entry lease until all cancelled cache producers return."""
        w = self.w
        lookup = getattr(w, '_guide_archive_lookup', None)
        while (w._metadata_loader.busy or w._guide_runtime._disk_cache.busy
               or w._search_ui.record_index.draining or self.working
               or lookup is not None and not lookup.is_set()):
            sleep(.05)

    def confirm(self, code):
        if self._task is not None:
            return
        w = self.w
        runtime = w._guide_runtime
        if runtime.cache_resetting:
            return
        marker, label, help_text = ACTIONS[code]
        route, layout = w._route, w._chrome.layout
        title, message = w.t(label), w.t(help_text)
        dialog = dialog_for(w, self.gui)
        yesno = guarded_confirmation(self.gui, dialog)
        if yesno is not None:
            answer = yesno(title, message) is True
        else:
            answer = dialog.select(message, [w.t('pass_studio_cancel'), title], preselect=0) == 1
        if (not answer or w._closed or route is not w._route or layout is not w._chrome.layout
                or not w._owns_input()):
            return
        try:
            profile = w._recording_ui._programme_profile()
        except (AttributeError, RuntimeError, ValueError):
            dialog.ok(title, w.t('cache_reset_failed'))
            return
        runtime.cancel_cache_work()
        self._task = marker, title, profile
        if self.clearing_recordings:
            w._search_ui.record_index.close()
        try:
            # Persist intent before waiting for an active HTTP response.
            mark_reset(profile, marker)
        except CacheBlocked:
            self._finished = False
        else:
            dialog.notification(title, w.t('cache_reset_working'))

    def poll(self):
        if self._task is None:
            return
        w = self.w
        runtime = w._guide_runtime
        marker, title, profile = self._task
        if self.clearing_recordings and w._search_ui.record_index.draining:
            return
        lookup = getattr(w, '_guide_archive_lookup', None)
        if lookup is not None and not lookup.is_set():
            return
        if not self._cleared_memory:
            self._cleared_memory = runtime.clear_cache_memory()
            if not self._cleared_memory:
                return
        if self._thread is None and self._finished is None:
            def clear():
                try:
                    finish_reset(profile, marker)
                except CacheBlocked:
                    self._finished = False
                else:
                    self._finished = True
            self._thread = Thread(target=clear, name='channels-cache-reset', daemon=True)
            self._thread.start()
            return
        if self.working:
            return
        runtime.cache_resetting = False
        runtime.error = None if self._finished else 'cache_validation_failed'
        self._task = self._thread = None
        finished, self._finished = self._finished, None
        self._cleared_memory = False
        w._paint_pending = True
        if w.view == 'Guide' and w._live_session is not None and finished:
            runtime.request(w.utc_now())
        dialog_for(w, self.gui).notification(title, w.t('cache_reset_complete' if finished else 'cache_reset_failed'))
