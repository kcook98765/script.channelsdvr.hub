"""Owner-side startup and bookmark coordination; only the mailbox worker does I/O."""

from __future__ import annotations

from dataclasses import replace
from threading import Condition, Thread
from typing import Any
from time import monotonic

from .python_compat import dataclass
from .bookmark_storage import BookmarkReadState, BookmarkStore
from .browser import recording_key
from .guide import Selection
from .hub_header import paint_header
from .guide_now_follow import GuideNowFollow
from .hub_bookmarks import BookmarkScope, HubBookmarks, StartupAdmission, startup_destination
from .live_session import LiveDataSession
from .normalization import DataState
from .operation_storage import StorageError
from .ui_routes import Route, enter

_PRIMARY = ('Dashboard', 'Guide', 'Recordings', 'DVR')
_DVR_TABS = ('scheduled', 'passes')
_POSITIVE = (DataState.READY, DataState.EMPTY)


def preference(w, key: str) -> str:
    try:
        value = w.get_setting(key)
        return value if type(value) is str else ''
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return ''


@dataclass(eq=False, slots=True)
class _WriteFence:
    """One source incarnation's failure latch, accessed under the worker lock."""

    failed: bool = False


class BookmarkWorker:
    """One serial worker, one latest pending operation, no GUI or DVR access."""

    def __init__(self) -> None:
        self._condition = Condition()
        self._closed = False
        self._thread: Thread | None = None
        self._store: BookmarkStore | None = None
        self._fence: _WriteFence | None = None
        self._save_ready = False
        self._pending: tuple[BookmarkStore, _WriteFence, HubBookmarks | None] | None = None
        self._loaded: tuple[BookmarkStore, HubBookmarks | BookmarkReadState] | None = None

    def bind(self, store: BookmarkStore | None, fence: _WriteFence | None = None) -> bool:
        with self._condition:
            if self._closed:
                return False
            if store is self._store:
                return True
            self._store, self._loaded = store, None
            self._save_ready = False
            self._fence = (fence or _WriteFence()) if store is not None else None
            self._pending = (store, self._fence, None) if store is not None and self._fence is not None else None
            if store is not None and self._thread is None:
                self._thread = Thread(target=self._loop, name='hub-bookmarks', daemon=True)
                try:
                    self._thread.start()
                except RuntimeError:
                    self._thread = self._store = self._pending = self._fence = None
                    return False
            self._condition.notify_all()
            return True

    def submit(self, store: BookmarkStore, snapshot: HubBookmarks) -> bool:
        with self._condition:
            fence = self._fence
            if (self._closed or store is not self._store or not self._save_ready
                    or fence is None or fence.failed):
                return False
            self._pending = store, fence, snapshot
            self._condition.notify_all()
            return True

    def take(self) -> tuple[BookmarkStore, HubBookmarks | BookmarkReadState] | None:
        with self._condition:
            loaded, self._loaded = self._loaded, None
            return loaded

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._loaded = None
            if self._pending is not None and self._pending[2] is None:
                self._pending = None
            self._condition.notify_all()  # no join or filesystem I/O on the owner

    def _loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._pending is not None)
                pending, self._pending = self._pending, None
                if pending is None:
                    return
            store, fence, snapshot = pending  # taken before any later binding change
            if snapshot is not None:
                if not store.save(snapshot):
                    with self._condition:
                        fence.failed = True
                        if self._fence is fence:
                            self._save_ready = False
                        # A save offered during the failed I/O (including one
                        # retained for shutdown) may not drain after recovery.
                        queued = self._pending
                        if queued is not None and queued[1] is fence and queued[2] is not None:
                            self._pending = None
                        self._condition.notify_all()
                continue
            loaded = store.read()
            with self._condition:
                if not self._closed and store is self._store and fence is self._fence:
                    self._save_ready = not fence.failed and (
                        isinstance(loaded, HubBookmarks) or loaded is BookmarkReadState.MISSING)
                    self._loaded = store, loaded
                    self._condition.notify_all()


class HubSessionUI:
    def __init__(self, window, *, worker=None) -> None:
        self.w = window
        self._worker = BookmarkWorker() if worker is None else worker
        self._header_tick = 0.0
        self._guide_follow = GuideNowFollow()
        self._startup = None
        self._live_hint = None
        self._guide_entry = False
        self.startup_failed = False
        self._binding: tuple | None = None
        self._write_lease: tuple[tuple, _WriteFence] | None = None
        self._store: BookmarkStore | None = None
        self._model: HubBookmarks | None = None
        self._loaded = False
        self._writes_allowed = False  # Read-side hint; the worker owns final save admission.
        self._overlay: dict[str, Any] = {}
        self._unrestored: set[str] = set()
        self._touched: set[str] = set()
        self._touch_binding: tuple | None = None

    def open_guide_shell(self) -> None:
        # Choose the empty shell immediately, not the data. Guide readiness
        # and programme actions still require a verified, indexed snapshot.
        if (preference(self.w, 'hub_startup_view') == 'Guide'
                and self.w.get_setting('development_metadata_enabled') is True
                and self.w._saved_config() is not None):
            self.w._route = Route('Guide')
            self.w._chrome.reset_guide()

    def arm_startup(self, config) -> None:
        self._startup = config

    def cancel_startup(self) -> None:
        self._startup = None

    def source_changed(self) -> None:
        self.cancel_startup()
        self._live_hint = None
        self._guide_entry = False
        self.startup_failed = False
        self._forget_source()
        self._write_lease = None
        self._sync_touches(None)

    def _forget_source(self) -> None:
        if self._store is not None:
            self._worker.bind(None)
        self._binding = self._store = self._model = None
        self._loaded = False
        self._writes_allowed = False
        self._overlay.clear()
        self._unrestored.clear()

    def _sync_touches(self, binding: tuple | None) -> None:
        if binding != self._touch_binding:
            self._touch_binding = binding
            self._touched.clear()

    def keep_tab(self, view: str) -> None:
        """An accepted explicit tab choice wins even before its bookmark read."""
        binding, _ = self._source()
        self._sync_touches(binding)
        if binding is not None:
            self._touched.add(view)
            if binding == self._binding:
                self._unrestored.discard(view)

    def recent_search(self) -> tuple[tuple | None, tuple[str, ...]]:
        """Capture an admitted source receipt and only its loaded search history."""
        self.w._dispatcher.assert_owner()
        binding, admission = self._source()
        if (binding is None or binding != self._binding or self._model is None
                or admission is not StartupAdmission.ADMITTED):
            return None, ()
        return binding, self._model.recent_terms if self._loaded else ()

    def remember_search_term(self, receipt: tuple | None, term: str) -> None:
        """Record only an explicit, still-current Search input submission."""
        current, _ = self.recent_search()
        model = self._model
        if receipt is None or receipt != current or model is None or self.w.view != 'Search':
            return
        updated = replace(model, recent_terms=(term, *model.recent_terms))
        if updated.recent_terms == model.recent_terms:
            return
        self._model = updated
        if self._loaded:
            self._save()
        else:
            self._overlay['recent_terms'] = updated.recent_terms

    def close(self) -> None:
        # Retain the last already authorized save only if the source is still current.
        if self._binding is not None:
            binding, admission = self._source()
            if self._binding != binding or admission is not StartupAdmission.ADMITTED:
                self._forget_source()
        self._worker.close()

    def _source(self) -> tuple[tuple | None, StartupAdmission]:
        w = self.w
        runtime, session = w._guide_runtime, w._live_session
        if runtime._mode is not None:
            return None, StartupAdmission.PENDING
        if not isinstance(session, LiveDataSession):
            return None, StartupAdmission.UNAVAILABLE
        config = w._recording_ui._current_config()
        if config is None or w.transient_demo_mode:
            return None, StartupAdmission.UNAVAILABLE
        binding = config, session.incarnation
        if session.loading or runtime._request is not None or session._generation is None:
            return binding, StartupAdmission.PENDING
        if (session.last_error is not None or session.guide_origin is None
                or any(any(session.summary_health(resource)) for resource in ('channels', 'events'))):
            return binding, StartupAdmission.UNAVAILABLE
        return binding, StartupAdmission.ADMITTED

    def poll(self) -> bool:
        w = self.w
        tick = monotonic()
        if tick >= self._header_tick:
            self._header_tick = tick + 1
            paint_header(w)
            if self._guide_follow.poll(w, tick):
                w._paint_pending = True
        binding, admission = self._source()
        self._sync_touches(binding)
        if self._binding is not None and binding != self._binding:
            self._forget_source()
        if admission is StartupAdmission.PENDING:
            return False
        if self._startup is not None and (binding is None or self._startup != binding[0]
                                          or admission is not StartupAdmission.ADMITTED):
            self.startup_failed = binding is not None and self._startup == binding[0]
            self.cancel_startup()  # the window already starts on Dashboard
            return self.startup_failed
        if binding is None or admission is not StartupAdmission.ADMITTED:
            return False
        changed_hint, self.startup_failed = self.startup_failed, False
        if self._binding is None:
            scope = BookmarkScope.from_config(binding[0])
            hint = self._live_hint
            self._binding, self._model = binding, HubBookmarks(scope)
            if hint is not None and hint[0] is w._live_session:
                self._overlay['last_live_channel'] = hint[1]
            # Passive loss of admission can reopen the same slot, but cannot
            # clear a failed save for the same source incarnation.
            lease = self._write_lease
            if lease is None or lease[0] != binding:
                lease = self._write_lease = binding, _WriteFence()
            try:
                self._store = BookmarkStore(w._recording_ui._programme_profile(), scope)
            except (RuntimeError, AttributeError, TypeError, ValueError, StorageError):
                self._store = None
            if self._store is not None and not self._worker.bind(self._store, lease[1]):
                self._store = None
            self._loaded = self._store is None
        completed = self._worker.take() if not self._loaded else None
        if completed is not None and completed[0] is self._store:
            assert self._model is not None
            saved = completed[1]
            if isinstance(saved, HubBookmarks) and saved.source == self._model.source:
                base = saved
                self._writes_allowed = True
            else:
                base = HubBookmarks(self._model.source)
                self._writes_allowed = saved is BookmarkReadState.MISSING
            overlay = dict(self._overlay)
            if 'recent_terms' in overlay:
                overlay['recent_terms'] = (*overlay['recent_terms'], *base.recent_terms)
            self._model = replace(base, **overlay)
            self._loaded = True
            self._restore_pending()
            if self._overlay and self._model != base:
                self._save()
            self._overlay.clear()
        if not self._loaded or not w._owns_input() or not w._dispatcher.startup_idle():
            return changed_hint
        changed = self._restore() or changed_hint
        if self._startup is not None:
            if not w._guide_runtime.ready and not w._guide_runtime.error:
                return changed
            assert self._model is not None
            target = startup_destination(preference(w, 'hub_startup_view'), admission=admission,
                intent_current=True, source=self._model.source, bookmarks=self._model)
            if target and target != w.view:
                with w._dispatcher.startup_transition() as claimed:
                    if claimed:
                        self.cancel_startup()
                        enter(w, target, automatic=True)
                        return False  # enter already painted the route and initialized focus
                return changed
            self.cancel_startup()
        return changed

    def _restore_pending(self) -> None:
        self._unrestored = {'Guide', 'Recordings', 'DVR'} - self._touched

    def _restore(self) -> bool:
        w, model = self.w, self._model
        if (not self._unrestored and not self._guide_entry) or model is None or w._route.parent is not None:
            return False
        changed = False
        if 'Guide' in self._unrestored and w._guide_runtime.ready:
            guide = w.guide
            if model.guide_group is not None:
                group = model.guide_group if model.guide_group in guide.repository.groups else 'All'
                guide.set_group(group)
                if (guide.source_filter is None and not w._guide_runtime.source_filter_missing
                        and group != 'All' and not guide.channels):
                    guide.set_group('All')
            changed = self._focus_now() or changed
            self._unrestored.discard('Guide')
        elif self._guide_entry and w.view == 'Guide' and w._guide_runtime.ready:
            changed = self._focus_now() or changed
        if 'Recordings' in self._unrestored:
            data = w._live_session.recordings()
            if data.state in _POSITIVE and not data.stale:
                browser = w.library
                # The current route need not have visited the library yet.
                browser.update(data.items)
                browser.set_mode('Shows' if model.recordings_category == 'Search' else model.recordings_category)
                browser.set_provenance_filter(model.recordings_filter)
                if model.recordings_sort is not None:
                    browser.set_sort(model.recordings_sort)
                if model.recording_selection is not None:
                    browser.restore_recording_selection(model.recording_selection)
                self._unrestored.discard('Recordings')
                changed = True
        if 'DVR' in self._unrestored:
            tab = model.dvr_target(model.source, _DVR_TABS)
            if tab is not None:
                w._dvr.tab = 'dvr.' + tab
                w._dvr.refresh()
                changed = True
            self._unrestored.discard('DVR')
        return changed

    def remember_live(self, channel) -> None:
        w = self.w
        binding, admission = self._source()
        if binding is None or admission is StartupAdmission.UNAVAILABLE:
            return
        self._live_hint = (w._live_session, channel)
        if self._binding != binding or self._model is None:
            return
        model = replace(self._model, last_live_channel=channel)
        if model != self._model:
            self._model = model
            if self._loaded:
                self._save()
            else:
                self._overlay['last_live_channel'] = model.last_live_channel

    def enter_guide_now(self) -> None:
        self._guide_entry = True
        self._focus_now()

    def _focus_now(self) -> bool:
        w, guide = self.w, self.w.guide
        if not isinstance(w._live_session, LiveDataSession) or not w._guide_runtime.ready:
            return False
        now = w.utc_now()
        first, last = guide.repository.horizon
        if not first <= now < last:
            if w.view == 'Guide':
                w._request_live(now)
            return False
        key = self._model.last_live_channel if self._model is not None else None
        if self._live_hint is not None and self._live_hint[0] is w._live_session:
            key = self._live_hint[1]
        if key is None or guide.channel(key) is None:
            key = guide.channels[0].key if guide.channels else None
        old = guide.bookmark()
        guide.restore_bookmark((guide.group, Selection(key, None, now), 0, now - now % 1800))
        self._guide_entry = False
        return guide.bookmark() != old

    def input_state(self) -> tuple | None:
        w = self.w
        if self._binding is None or w._route.parent is not None:
            return None
        if w.view == 'Guide' and w._guide_runtime.ready:
            return w.view, w.guide.group, w.guide.selection
        if w.view == 'Recordings':
            browser = w.library
            return w.view, browser.navigation_scope, browser.selected.id if browser.selected else None
        if w.view == 'DVR':
            return w.view, w._dvr.tab
        return (w.view,)

    def note_input(self, before: tuple | None) -> None:
        after = self.input_state()
        model, w = self._model, self.w
        if before is None or after is None or before == after or model is None or w._closed:
            return
        binding, admission = self._source()
        if binding != self._binding:
            return
        view = after[0]
        if view == before[0] and view in ('Guide', 'Recordings', 'DVR'):
            self._touched.add(view)
            self._unrestored.discard(view)
            if view == 'Guide':
                self._guide_entry = False
        if admission is not StartupAdmission.ADMITTED:
            return
        fields: dict[str, Any] = {}
        if view != before[0] and view in _PRIMARY:
            fields = {'last_view': view}
        elif view == before[0] and view in ('Guide', 'Recordings', 'DVR'):
            if view == 'Guide' and len(before) == len(after) == 3:
                if (before[1], before[2].channel) != (after[1], after[2].channel):
                    fields = {'guide_group': after[1], 'guide_channel': after[2].channel}
            elif view == 'Recordings' and w.library.mode != 'Search':
                data = w._live_session.recordings()
                if data.state in _POSITIVE and not data.stale:
                    record = w.library.selected_recording()
                    fields = dict(recordings_category=w.library.mode, recordings_filter=w.library.provenance_filter,
                                  recordings_sort=w.library.sort_order,
                                  recording_selection=recording_key(record) if record is not None and record in data.items else None)
            elif view == 'DVR':
                tab = w._dvr.tab
                fields = {'dvr_tab': tab[len('dvr.'):] if tab.startswith('dvr.') else tab}
        if fields:
            self._model = replace(model, **fields)
            if not self._loaded:
                self._overlay.update(fields)
            elif self._model != model:
                self._save()

    def _save(self) -> None:
        if self._writes_allowed and self._store is not None and self._model is not None:
            if not self._worker.submit(self._store, self._model):
                self._writes_allowed = False
