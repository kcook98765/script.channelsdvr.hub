"""Owner-side pacing for the Guide grid and the passive programme preview."""

from time import monotonic

from .guide_channel_picker import ChannelPickerFlow
from .guide_library_match import GUIDE_QUIET_SECONDS
from .guide_local_facts import LocalFacts
from .guide_screen import clear_preview, paint_match_badge, paint_preview
from .ui_chrome import CONTENT, GUIDE_EPISODES, GUIDE_LIBRARY, LEFT, RIGHT, UP


class GuideInteraction:
    def __init__(self, window, gui, library_match, *, clock=monotonic):
        self.w = window
        self.gui = gui
        self.match = library_match
        self.clock = clock
        self.picker = ChannelPickerFlow(window, gui)
        self.grid_dirty = False
        self.selection = None
        self.preview_at = None
        self.match_text = None
        self.match_enabled = None
        self._painted_facts = None

    def publish_grid(self):
        w = self.w
        scope = None
        if (w.view == 'Guide' and w._chrome.guide_region == 'grid'
                and w._large_exercise is None and w._development_blocked is None and w._guide_runtime.ready
                and CONTENT in w._chrome.presented and w._chrome.focus() == CONTENT):
            product = w.guide.current_product
            binding = (id(w.guide), id(product))
            if product is not None and product.source.viewport_keys is not None:
                # Changing the loaded rows within a saved time page keeps
                # queued directions on the same grid. Clicks keep their
                # separate exact snapshot and airing checks.
                binding = (product.source.owner, id(product.channels), product.source.horizon)
            scope = (w._chrome.layout, w._guide_runtime.revision, w.guide.group,
                     w.guide.source_filter, binding)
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

    def navigate(self, action, page, defer, live):
        w = self.w
        guide, runtime = w.guide, w._guide_runtime
        before = guide.bookmark()
        slotted = False
        if action in (LEFT, RIGHT):
            direction = -1 if action == LEFT else 1
            if w._live_session is not None and runtime.standard_cache and (live or runtime.guide_size is None):
                shifted = runtime.scroll_slot(direction)
                if shifted is False:
                    return True  # No movement at the configured edge: no redraw.
                slotted = shifted is not None
            if not slotted:
                if action == LEFT and runtime.at_now_edge():
                    return True
                edge = guide.horizontal(direction)
                if live and (edge or before == guide.bookmark()):
                    self.flush_grid()
                    runtime.cross_edge(action == LEFT)
        elif page:
            guide.page(-1 if action == UP else 1)
        else:
            guide.vertical(-1 if action == UP else 1)
        moved = before != guide.bookmark()
        if moved:
            old, new = before[1], guide.selection
            if (not slotted or (old.channel, old.event_id, old.event_start)
                    != (new.channel, new.event_id, new.event_start)):
                self.hold_preview()
            if live and action == RIGHT and not slotted:
                runtime.extend_right()
        if defer and runtime.ready:
            self.grid_dirty |= moved
            return True
        return False

    def _set_match(self, label):
        if self.match_text != label:
            self.match_text = label
            paint_match_badge(self.w, label)

    def reset_match(self, *, forget=False):
        self.match.invalidate(forget=forget)
        self._painted_facts = None
        if self.w.initialized and self.match_text:
            self._set_match('')

    def copy_proof(self):
        w = self.w
        if w.view != 'Guide' or not w._guide_runtime.ready or self.match_enabled is not True:
            return None
        event = w.selected_indexed_event()
        if event is None:
            return None
        proof = self.match.copy_proof(event)
        if type(proof) is not tuple or len(proof) != 4 or type(proof[3]) is not int or proof[2] not in ('local_match_movie', 'local_match_episode'):
            return None
        if (event.facts.kind == 'series' and proof[2] != 'local_match_episode'
                or event.facts.kind == 'movie' and proof[2] != 'local_match_movie'):
            return None
        return proof

    def series_proof(self):
        w = self.w
        if w.view != 'Guide' or not w._guide_runtime.ready or self.match_enabled is not True:
            return None
        event = w.selected_indexed_event()
        if event is None or event.facts.kind != 'series':
            return None
        proof = self.match.series_proof(event)
        return proof if type(proof) is tuple and len(proof) == 4 and type(proof[3]) is int else None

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
        selected = w.guide.selection
        return (w._chrome.layout, id(w.guide), selected.channel, selected.event_id,
                selected.event_start, id(w.guide.selected_event()))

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
                self._set_match(key or '')
                value = self.match.facts_for(event)
                facts = value if type(value) is LocalFacts else None
                if facts != self._painted_facts:
                    self._painted_facts = facts
                    w.render()

                if region == 'pane' and any(
                    (button in w._chrome.presented) != (proof is not None)
                    for button, proof in ((GUIDE_EPISODES, self.series_proof()),
                                          (GUIDE_LIBRARY, self.copy_proof()))):
                    w.render()
