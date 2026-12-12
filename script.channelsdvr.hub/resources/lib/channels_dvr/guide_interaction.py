"""Owner-side pacing for the Guide grid and the passive programme preview."""

from time import monotonic

from .guide_library_match import GUIDE_QUIET_SECONDS
from .guide_screen import LOCAL_MATCH, clear_preview, paint_preview
from .ui_chrome import CONTENT


class GuideInteraction:
    def __init__(self, window, gui, library_match, *, clock=monotonic):
        self.w = window
        self.gui = gui
        self.match = library_match
        self.clock = clock
        self.grid_dirty = False
        self.selection = None
        self.preview_at = None
        self.match_text = None
        self.match_enabled = None
        self.copy_proposed = None

    def publish_grid(self):
        w = self.w
        scope = None
        if (w.view == 'Guide' and w._chrome.guide_region == 'grid'
                and w._large_exercise is None and w._development_blocked is None and w._guide_runtime.ready
                and CONTENT in w._chrome.presented and w._chrome.focus() == CONTENT):
            # A scroll inside one product stays in the same grid visit.
            scope = (w._chrome.layout, id(w.guide), w._guide_runtime.revision, w.guide.group,
                     w.guide.source_filter, id(w.guide.current_product))
        w._dispatcher.set_guide_grid(scope)

    def flush_grid(self):
        if self.grid_dirty:
            self.w.render()

    def direction(self, action):
        w = self.w
        if not w._owns_playback_foreground() or w._chrome.focus() != CONTENT:
            w._dispatcher.set_guide_grid(None)
        else:
            w._navigate(action, defer_guide=True)

    def _set_match(self, label):
        if self.match_text != label:
            self.match_text = label
            self.w._label(LOCAL_MATCH, label)

    def reset_match(self, *, forget=False):
        self.match.invalidate(forget=forget)
        if self.w.initialized and self.match_text:
            self._set_match('')

    def _clear_preview(self):
        clear_preview(self.w)
        self.w._artwork_ui.clear_preview()
        self.reset_match()

    def hold_preview(self):
        if self.preview_at is None:
            self._clear_preview()
        self.preview_at = self.clock() + GUIDE_QUIET_SECONDS

    def _selection_identity(self):
        w = self.w
        return (w._chrome.layout, id(w.guide), w.guide.selection, id(w.guide.selected_event()))

    def before_render(self):
        w = self.w
        current = None
        if w.view == 'Guide' and w._guide_runtime.ready and w._development_blocked is None:
            current = self._selection_identity()
        if self.selection is not None and current != self.selection:
            if current is None:
                self._clear_preview()
                self.preview_at = None
            else:
                self.hold_preview()
        self.selection = current

    def after_render(self, retained):
        w = self.w
        if w.view == 'Guide' and retained is not None:
            if self.preview_at is None:
                paint_preview(w, retained)
            else:
                clear_preview(w)
        w._artwork_ui.update(guide_preview=self.preview_at is None)
        w._artwork_ui.draw(self.gui)
        self.copy_proposed = self.copy_proof() if w.view == 'Guide' else None
        self.grid_dirty = False
        self.publish_grid()

    def _settle_preview(self):
        w = self.w
        if (self.preview_at is None or self.clock() < self.preview_at
                or w.view != 'Guide' or not w._owns_playback_foreground() or not w._guide_runtime.ready
                or self.selection != self._selection_identity()):
            return False
        self.preview_at = None
        paint_preview(w)
        w._artwork_ui.update()
        w._artwork_ui.draw(self.gui)
        return True

    def copy_proof(self):
        w = self.w
        if (w._chrome.guide_region != 'pane' or not self.match_enabled or self.preview_at is not None
                or self.selection is None or self.selection != self._selection_identity()
                or not w._guide_runtime.ready or w._development_blocked is not None):
            return None
        event = w.guide.selected_event()
        proof = self.match.copy_proof(event) if event is not None else None
        if proof is not None:
            data = w._current_data()
            if data.can_browse and not (data.loading or data.stale):
                return proof
        return None

    def open_copy(self, gui):
        w = self.w
        event = w.selected_indexed_event()
        proof = self.copy_proof()
        if event is None or proof is None:
            return
        intent = w._chrome.command_activation('guide.kodi_copy', 'guide_kodi_copy')

        def current():
            try:
                return (w._owns_input() and w.get_setting('guide_local_library_match') is True
                        and w.selected_indexed_event() is event and w._chrome.command_current(intent))
            except (AttributeError, RuntimeError, TypeError, ValueError):
                return False

        if not current():
            return
        kind = 'episode' if proof[2] == 'local_match_episode' else 'movie'
        copies = w._library_actions.preview(w, event, verified_kind=kind)
        # Details can still offer the explicit multi-copy chooser if the
        # library changed since this single match was observed.
        if current() and len(copies) == 1:
            w._library_actions.show(w, gui, copies, current)
        elif current():
            self.reset_match(forget=True)
            w.render()

    def poll(self):
        w = self.w
        quiet_elapsed = self._settle_preview()
        if not w.initialized or self.preview_at is not None:
            return
        region = w._chrome.guide_region
        if (w.view != 'Guide' or not w._guide_runtime.ready or not w._owns_playback_foreground()
                or region == 'tabs' or (region == 'grid' and w._chrome.focus() != CONTENT)):
            self.reset_match()
            self.match_enabled = None
            return
        if self.match_enabled is None:
            try:
                self.match_enabled = w.get_setting('guide_local_library_match') is True
            except (AttributeError, RuntimeError, ValueError, TypeError):
                self.match_enabled = False
        if self.match_enabled:
            # The grid needs an exact published cell. The open pane can cover
            # its selected airing, so it uses the accepted selection instead.
            event = w.guide.selected_event()
            if event is None or (region == 'grid' and not w._chrome.guide_airing_visible(event)):
                self.reset_match()
            else:
                key = self.match.poll(event, quiet_elapsed=quiet_elapsed)
                self._set_match(w.t(key) if key else '')
        if region == 'pane' and self.copy_proof() != self.copy_proposed:
            w.render()
