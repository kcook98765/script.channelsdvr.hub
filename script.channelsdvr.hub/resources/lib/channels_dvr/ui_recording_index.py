"""Owner-thread bridge for opt-in, read-only whole-recordings search."""
from .models import Recording
from .sync_status import enabled
from .search import normalize_query
from .search_projection import SearchCategory


class RecordingIndexUI:
    def __init__(self, window, *, factory=None):
        self.w = window
        self.factory = factory
        self.worker = self.binding = self.query = self.result = None
        self.failed = False
        self._retired = []

    @property
    def draining(self):
        self._retired[:] = [worker for worker in self._retired if getattr(worker, 'running', False)]
        return bool(self._retired)

    def current(self):
        w = self.w
        live = w._live_session
        if live is None or getattr(live, '_version_blocked', False):
            return None
        config = w._recording_ui._current_config()
        version = getattr(live, 'actual_version', None)
        if config is None or type(version) is not str or not version:
            return None
        return live.incarnation, config, version

    def applies(self):
        w = self.w
        return (not getattr(getattr(w, '_cache_maintenance', None), 'clearing_recordings', False)
                and w.view == 'Search' and w._search_ui.category is SearchCategory.RECORDINGS
                and w._guide_runtime._mode is None and self.current() is not None)

    def requested(self):
        return (self.applies() and self.binding is not None and self.binding == self.current()
                and self.query == normalize_query(self.w.search_query))

    def request(self, *, refresh=False):
        if not self.applies():
            return False
        raw = self.w.search_query
        query = normalize_query(raw)
        binding = self.current()
        if not query or binding is None:
            return False
        if binding != self.binding:
            self.close()
        if not refresh and query == self.query and self.worker is not None:
            return False
        self.binding, self.query, self.result, self.failed = binding, query, None, False
        try:
            if self.worker is None:
                factory = self.factory
                if factory is None:
                    from .recording_search_index import RecordingSearchIndex
                    factory = RecordingSearchIndex
                self.worker = factory(self.w._recording_ui._programme_profile())
            self.failed = self.worker.request(binding[1], binding[2], raw, refresh=refresh) is not True
        except (ImportError, OSError, RuntimeError, TypeError, ValueError, AttributeError):
            self.failed = True
        return True

    def poll(self):
        if self.binding is not None and self.binding != self.current():
            self.close()
            return self.w.view == 'Search'
        if self.worker is None or self.failed:
            return False
        result = self.worker.poll()
        if result is None:
            return False
        # Worker serials discard superseded publications; bind receipt to the
        # requested literal query and exact DVR independently on this thread.
        if getattr(result, 'query', None) != self.query or self.binding is None:
            return False
        config = self.binding[1]
        if (type(result.items) is not tuple or len(result.items) > 100
                or any(type(row) is not Recording or row.namespace != config.namespace for row in result.items)):
            return False
        self.result = result
        return self.requested()

    def active(self):
        return self.result if self.requested() else None

    def status(self):
        if not self.requested():
            return ''
        w, result = self.w, self.result
        if result is None:
            return (w.t('record_index_unavailable') if self.failed else
                    w.t('record_index_building') if enabled(w) else '')
        if result.building and not enabled(w):
            notices = [w.t('record_index_partial')] if not result.complete and result.indexed else []
            if result.stale:
                notices.append(w.t('record_index_stale'))
            return ' | '.join(notices)
        count = (w.t('record_index_count', count=result.indexed, total=result.total)
                 if result.total is not None else w.t('record_index_count_unknown', count=result.indexed))
        state = ('record_index_building' if result.building else
                 {'ready': '', 'limit': 'record_index_limit', 'changed': 'record_index_changed',
                  'unavailable': 'record_index_unavailable'}.get(result.status, 'record_index_partial'))
        badges = [w.t(key) for key in (state, 'record_index_stale' if result.stale else '',
                   'record_index_matches_limit' if result.truncated else '') if key]
        return ' | '.join((count, *badges))

    def close(self):
        if self.worker is not None:
            self.worker.close()
            if getattr(self.worker, 'running', False):
                self._retired.append(self.worker)
        _ = self.draining
        self.worker = self.binding = self.query = self.result = None
        self.failed = False
