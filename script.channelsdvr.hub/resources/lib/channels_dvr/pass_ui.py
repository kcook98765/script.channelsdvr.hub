"""Small owner-thread preview coordinator; transport and parsing stay on worker."""

import xbmcgui
import time
from types import SimpleNamespace

from .pass_browser import PreviewSnapshot, page_entries, utc
from .pass_preview import PassPreviewWorker, PreviewResult
from .saved_passes import SavedSnapshot, page_entries as saved_entries, snapshot_age, saved_list_heading
from .saved_passes_worker import SavedPassesWorker
from .programme_pass_ui import ProgrammePassUI, SourceScope
from .programme_pass_worker import ProgrammePassWorker
from .ui_menu import PROGRAMME, select
from .ui_text import FALLBACK, text
from .ui_operation_errors import error_message
from .ui_modal import dialog_for
from .ui_routes import presentation_scope
from .pass_write_permissions import CREATE, pass_allowed

_SAVED_SCOPE_WARNING = FALLBACK['saved_scope_warning']


def _programme_scope(addon_path, heading, text, strings=FALLBACK, *, modal_owner=None):
    # Import only on explicit controls scope opening, never in pure coordinators.
    from .programme_scope_ui import show_scope
    return show_scope(addon_path, heading, text, strings=strings, modal_owner=modal_owner)


class PassPreviewUI:
    def __init__(self, recording_ui) -> None:
        self.recording_ui = recording_ui
        self.window = recording_ui.window
        self.worker: PassPreviewWorker | SavedPassesWorker | None = None
        self.generation = 0
        self.browser: PreviewSnapshot | SavedSnapshot | None = None
        self._scope = None
        self.controls: ProgrammePassUI | None = None  # lazy explicit controls choice

    @property
    def strings(self):
        return getattr(self.window, 'strings', FALLBACK)

    def _stamp(self, value):
        formatter = getattr(self.window, 'time_display', None)
        return formatter.stamp(value) if formatter else utc(value)

    def t(self, key, **values):
        return text(self.strings, key, **values)

    def _dialog(self):
        return dialog_for(self.window, xbmcgui)

    def _show_scope(self, heading, text):
        return _programme_scope(self.window.path, heading, text, self.strings, modal_owner=self.window)

    def close(self) -> None:
        if self.controls is not None:
            self.controls.close()
            self.controls = None
        self._read_close()

    def _read_close(self) -> None:
        self.generation += 1
        self.browser = None
        self._scope = None
        if self.worker is not None:
            self.worker.close()
            self.worker = None

    def _selection(self):
        w = self.window
        event = w.selected_indexed_event() if w.view == "Guide" else None
        return event if event is not None and event.action_qualified else None

    def request(self) -> None:
        self.window._dispatcher.assert_owner()
        config = self.recording_ui._current_config()
        event = self._selection()
        if config is None or self.window._live_session is None:
            self._dialog().ok(self.t('preview_title'), self.t('connect_first'))
            return
        if self.worker is not None or self.browser is not None:
            pending = self.worker or SimpleNamespace(config=config, selected=event)
            generation = self.generation
            if not self._valid(pending, generation):
                self.close()
                return
            self._dialog().ok(self.t('preview_title'), self.t('preview_pending'))
            if not self._valid(pending, generation):
                self.close()
            return
        self._read_close()
        self._scope = self._data_scope()
        admission = SimpleNamespace(config=config, selected=event)
        generation = self.generation
        strings = getattr(self.window, 'strings', FALLBACK)
        time_display = getattr(self.window, 'time_display', None)
        time_opts = {'time_display': time_display} if time_display else {}
        owner_permit = getattr(self.window, 'dvr_write_allowed', None)
        entries = tuple(row for row in PROGRAMME
                        if (row[0] in ('programme.status', 'programme.history') or event is not None)
                        and (row[0] != 'programme.prepare' or pass_allowed(owner_permit, CREATE)))
        selected = select(self._dialog(), strings, 'programme_tools', entries)
        choice = {'programme.preview': 0, 'programme.saved': 1, 'programme.prepare': 2,
                  'programme.status': 3, 'programme.history': 4}.get(selected)
        if choice in (2, 3, 4):
            self.recording_ui.control_touched = True
            if (self.generation != generation or not self._same_scope()
                    or self.recording_ui._current_config() != config):
                self.close()
                return
            if choice == 2 and not self._valid(admission, generation):
                self.close()
                return
            if self.controls is None:
                worker_permit = getattr(getattr(self.window, '_dvr_write_policy', None), 'allows', None)
                self.controls = ProgrammePassUI(assert_owner=self.window._dispatcher.assert_owner,
                    dialog=self._dialog, profile=self.recording_ui._programme_profile,
                    config=self.recording_ui._current_config, context=self._control_context,
                    worker_factory=lambda config, profile: ProgrammePassWorker(
                        config, profile, strings=strings, write_allowed=worker_permit, **time_opts),
                    scope_display=self._show_scope, message_display=self._show_scope,
                    strings=strings, presentation_scope=lambda: presentation_scope(self.window), stamp=self._stamp,
                    write_allowed=owner_permit)
            self._read_close()
            if choice == 4:
                self.controls.request_history()
            else:
                self.controls.request(choice == 2)
            return
        if not self._valid(admission, generation) or choice not in (0, 1):
            self._read_close()
            return
        factory = PassPreviewWorker if choice == 0 else SavedPassesWorker
        self.worker = factory(config, event, generation, strings=strings, **time_opts)
        self.worker.start()

    def poll(self) -> None:
        self.window._dispatcher.assert_owner()
        if self.controls is not None:
            self.controls.poll()
        worker = self.worker
        if worker is None:
            return
        if (not self._same_scope()
                or self.recording_ui._current_config() != worker.config
                or self._selection() != worker.selected
                or not self.window._current_data().can_browse or self.window._live_session.loading):
            self._read_close()
            return
        result = worker.poll()
        if result is None:
            return
        if (result.generation != self.generation or result.event != self._selection()
                or not self._valid(worker, self.generation)):
            self._read_close()
            return
        self._present(worker, result)

    def _present(self, worker, result):
        # Retire transport before any modal; retain the admission scope until Back.
        worker.close()
        self.worker = None
        generation = self.generation
        if isinstance(worker, SavedPassesWorker):
            try:
                self._saved_result(worker, generation, result)
            finally:
                self._read_close()
            return
        if not isinstance(result, PreviewResult):
            self._read_close()
            return
        if result.error is not None:
            message = error_message(result.error, self.strings, 'read')
        elif result.snapshot is not None and result.count == len(result.snapshot.matches) and result.count:
            self.browser = result.snapshot
            try:
                self._browse(worker, generation)
            finally:
                self._read_close()
            return
        elif result.count == 0 and result.snapshot is not None and not result.snapshot.matches:
            message = self.t('preview_empty', count=result.count)
        else:
            message = error_message('schema_unqualified', self.strings, 'read')
        self._dialog().ok(self.t('preview_title'), message + '\n' + self.t('preview_notice'))
        # Revalidate after the modal too; no follow-up or re-request on dismissal.
        self._valid(worker, generation)
        self._read_close()

    def _data_scope(self):
        session = self.window._live_session
        repository = getattr(session, "repository", None)
        return ((session, session._generation, repository,
                 getattr(repository, "events", None), getattr(repository, "channels", None),
                 presentation_scope(self.window))
                if session is not None else None)

    def _control_context(self):
        session = self.window._live_session
        repository = getattr(session, "repository", None)
        # Retain references and compare identity, not DTO equality or recyclable IDs.
        scope = SourceScope(session, getattr(session, "_generation", None), repository,
                            getattr(repository, "events", None), getattr(repository, "channels", None),
                            getattr(session, "loading", None))
        event = self._selection()
        qualified = (event is not None and session is not None and not session.loading
                     and self.window._current_data().can_browse)
        return scope, event, qualified

    def _same_scope(self):
        current = self._data_scope()
        return (self._scope is not None and current is not None
                and self._scope[1] == current[1]
                and all(self._scope[i] is current[i] for i in (0, 2, 3, 4, 5)))

    def _valid(self, worker, generation) -> bool:
        return (self.generation == generation and self.generation == getattr(worker, "generation", generation)
                and self._same_scope()
                and self.recording_ui._current_config() == worker.config
                and worker.selected is not None
                and self._selection() == worker.selected
                and self.window._current_data().can_browse
                and self.window._live_session is not None and not self.window._live_session.loading)

    def _browse(self, worker, generation) -> None:
        snapshot = self.browser
        if not isinstance(snapshot, PreviewSnapshot):
            return
        page, bookmark = 0, 0
        bookmarks = {}
        while self._valid(worker, generation):
            labels, indices = page_entries(snapshot, page, self.strings)
            age = int(time.time()) - snapshot.observed_at
            age_label = self.t('age_seconds', count=age) if age >= 0 else self.t('age_unknown')
            heading = self.t('preview_heading', start=page * 50 + 1,
                stop=min((page + 1) * 50, len(snapshot.matches)), count=len(snapshot.matches),
                age=age_label, time=self._stamp(snapshot.observed_at))
            choice = self._dialog().select(heading, list(labels), preselect=bookmark)
            if not self._valid(worker, generation) or type(choice) is not int or not 0 <= choice < len(indices):
                return
            selected = indices[choice]
            if selected in ("next", "previous"):
                bookmarks[page] = bookmark
                page += 1 if selected == "next" else -1
                bookmark = bookmarks.get(page, 0)
                continue
            bookmark = choice
            if not self._valid(worker, generation):
                return
            self._dialog().textviewer(self.t('preview_details'), snapshot.details[selected])
            if not self._valid(worker, generation):
                return

    def _saved_result(self, worker, generation, result) -> None:
        if not self._valid(worker, generation):
            return
        snapshot = result.snapshot
        if result.error is not None or not isinstance(snapshot, SavedSnapshot):
            message = error_message(result.error or 'schema_unqualified', self.strings, 'read')
        elif not snapshot.rules:
            message = (self.t('saved_empty') + '\n' + self.t('saved_scope') + '\n'
                        + snapshot_age(snapshot, int(time.time()), self.strings))
        else:
            self.browser = snapshot
            if not self._valid(worker, generation):
                return
            self._dialog().ok(self.t('saved_scope_title'), self.t('saved_scope_warning'))
            if not self._valid(worker, generation):
                return
            self._browse_saved(worker, generation, snapshot)
            return
        if self._valid(worker, generation):
            if result.error is None and isinstance(snapshot, SavedSnapshot) and not snapshot.rules:
                self._dialog().textviewer(self.t('saved_title'), message)
            else:
                self._dialog().ok(self.t('saved_title'), message)
            self._valid(worker, generation)

    def _browse_saved(self, worker, generation, snapshot) -> None:
        page, bookmark = 0, 0
        bookmarks = {}
        while self._valid(worker, generation):
            labels, indices = saved_entries(snapshot, page, self.strings)
            heading = saved_list_heading(snapshot, page, int(time.time()), self.strings)
            if not self._valid(worker, generation):
                return
            choice = self._dialog().select(heading, list(labels), preselect=bookmark)
            if not self._valid(worker, generation) or type(choice) is not int or not 0 <= choice < len(indices):
                return
            selected = indices[choice]
            if selected in ("next", "previous"):
                bookmarks[page] = bookmark
                page += 1 if selected == "next" else -1
                bookmark = bookmarks.get(page, 0)
                continue
            bookmark = choice
            if not self._valid(worker, generation):
                return
            text = snapshot_age(snapshot, int(time.time()), self.strings) + "\n\n" + snapshot.details[selected]
            if not self._valid(worker, generation):
                return
            self._dialog().textviewer(self.t('saved_details_title'), text)
            if not self._valid(worker, generation):
                return
