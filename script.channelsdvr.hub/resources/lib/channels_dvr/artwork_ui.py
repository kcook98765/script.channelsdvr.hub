"""Owner-only URL assignment to fitted Kodi images; no Python artwork I/O/worker.

An assigned reference is not a delivered/decoded image. Native asynchronous failure
cannot reliably trigger candidate fallback or text reflow through this SDK API.
"""
from .artwork import ArtKey, channel_key, event_key
from .artwork_refs import first_reference
from .guide_render import (GRID_LEFT, GUIDE_ROWS, GUIDE_STATUS_WIDTH, ROW_PITCH, ROW_TOP, RenderMemo,
                           GUIDE_STATION_LOGO, ROW_STATION_NAME_Y, ROW_STATION_SOURCE_Y, guide_inset, guide_poster, guide_station_logo)
from .ui_text import text


# Preserve room for the channel number and station name at TV resolutions.
# Kodi cannot tell us when an assigned valid URL later fails to decode.
_LOGO_X, _LOGO_SIZE = 80, 48
_STATION_TEXT_X, _STATION_WITH_LOGO_X = 88, 137
_STATION_RIGHT = GRID_LEFT - 12


class ArtworkUI:
    def __init__(self, window):
        self.window = window
        self._binding = None
        self._refs = {}
        self._selected = None
        self._guide_preview = True
        self._logos: tuple[ArtKey, ...] = ()
        self._images = []
        self._preview = None
        self._station_image = None
        self._station_key = None
        self._memo = RenderMemo()
        self._assigned = {}
        self._strip_refs = False
        self._disabled = False
        self._missing = 0

    def reset(self):
        self._station_image = None  # Native XML controls are rebound at onInit.
        self._memo.reset()
        self._assigned.clear()

    def _source(self):
        w = self.window
        session, config = w._live_session, w._development_config
        if (self._disabled or w._closed or session is None or config is None
                or w._development_blocked or w._guide_runtime._mode is not None
                or (w.view == 'Guide' and not w._guide_runtime.ready)):
            return None
        media = getattr(session, 'media_artwork', None)
        inventory = (media(w.view) if media is not None and w.view in ('Recordings', 'DVR')
                     else None if session.loading else session.artwork)
        return (session, inventory, config, w.view) if inventory is not None else None

    def _selection(self, inventory):
        w = self.window
        if w.view == 'Guide' and w._guide_runtime.ready:
            event = w.guide.selected_event()
            return event_key(event) if event is not None else None
        if w.view == 'Search':
            event = w._selected_search_event()
            return event_key(event) if event is not None else None
        if w.view == 'Recordings' or (w.view == 'DVR' and not w._dvr.passes):
            rows = w._rows()
            position = w.library.position if w.view == 'Recordings' else w.positions.get(w._position_key(), 0)
            row = rows[min(position, len(rows)-1)] if rows else None
            return inventory.rows.get(('Scheduled' if w.view == 'DVR' else w.view, row.id)) if row is not None and not row.children else None
        return None

    def _try_apply(self, control, method, *args):
        try:
            self._memo.apply(control, method, *args)
            return True
        except Exception:
            return False

    def _hide(self):
        for image in [*self._images, self._preview, self._station_image]:
            if image is not None:
                hidden = self._try_apply(image, 'setVisible', False)
                cleared = self._try_apply(image, 'setImage', '')
                if not hidden or not cleared:
                    self._disabled = True
        self._assigned.clear()
        self._refs = {}

    def _disable(self):
        self._disabled = True
        self._hide()
        self._restore_geometry()

    def _control(self, ident):
        try:
            if ident not in self._memo.controls:
                self._memo.controls[ident] = self.window.getControl(ident)
            return self._memo.controls[ident]
        except Exception:
            return None

    def _station_geometry(self, index, fitted):
        inset = guide_inset(self.window._chrome.guide_region) if self.window.view == 'Guide' else 0
        for first, offset in ((120, ROW_STATION_NAME_Y), (126, ROW_STATION_SOURCE_Y)):
            control = self._control(first + index)
            if control is not None:
                x = _STATION_WITH_LOGO_X if fitted else _STATION_TEXT_X
                self._try_apply(control, 'setPosition', x, ROW_TOP + index*ROW_PITCH + offset + inset)
                self._try_apply(control, 'setWidth', _STATION_RIGHT - x)

    def _restore_geometry(self):
        for index in range(GUIDE_ROWS):
            self._station_geometry(index, False)
        width = GUIDE_STATUS_WIDTH if self.window.view == 'Guide' else 1760
        self._try_apply(self._control(113), 'setWidth', width)

    @staticmethod
    def _reference(inventory, config, key):
        candidates = inventory.logos.get(key, ())
        if not candidates:
            primary = inventory.references.get(key)
            candidates = (primary,) if primary else ()
        return first_reference(config.origin, candidates)

    def _focused_reference(self, inventory, config, view, key):
        if view == 'Guide' and key[0] == 'event' and getattr(self.window._guide_runtime, 'cached_display', False):
            event = self.window.guide.selected_event()
            if event is not None and event_key(event) == key and event.archive_art:
                return first_reference(config.origin, (event.archive_art,))
        return self._reference(inventory, config, key)

    def guide_channel_logo_resolver(self):
        # The picker owns an immutable artwork snapshot, never live window state.
        source = self._source()
        if source is None or source[-1] != 'Guide':
            return lambda key: None
        _, inventory, config, _ = source
        return lambda key: self._reference(inventory, config, channel_key(key))

    def recording_refs(self, rows):
        """Admitted artwork for visible Library rows; folders may use a member cover."""
        source = self._source()
        self._strip_refs = False
        if source is None or source[-1] != 'Recordings':
            return tuple(None for _ in rows)
        _, inventory, config, _ = source
        refs = []
        for row in rows:
            # Only use a member of the already scoped group, never a title
            # match across providers. Bound work for large show folders.
            leaves = (leaf for child in row.children for leaf in (child.children or (child,))) if row.children else (row,)
            ref = next((resolved for _, leaf in zip(range(24), leaves)
                        if (key := inventory.rows.get(('Recordings', leaf.id))) is not None
                        and (resolved := self._reference(inventory, config, key)) is not None), None)
            refs.append(ref)
        self._strip_refs = any(refs)
        return tuple(refs)

    def clear_preview(self):
        self._guide_preview = False
        if self._preview is not None and not self._assign(self._preview, None, None):
            self._disable()

    def update(self, *, guide_preview=True):
        binding = self._source()
        if binding != self._binding:
            self._hide()  # source/view/snapshot revocation BEFORE any new assignment
            self._binding = binding
        self._selected, self._logos, self._missing = None, (), 0
        self._station_key = None
        self._guide_preview = guide_preview
        if binding is None or self._disabled:
            return
        session, inventory, config, view = binding
        self._selected = self._selection(inventory)
        w = self.window
        if view == 'Guide' and w._guide_runtime.ready:
            count = GUIDE_ROWS - (w._chrome.guide_region == 'pane')
            self._logos = tuple(channel_key(c.key) for c in w.guide.channels[w.guide.top:w.guide.top + count])
            current = w.guide.selection.channel
            if current is not None and w.guide.channel(current) is not None:
                self._station_key = channel_key(current)
        refs = {}
        # Coalesce repeated identities in one frame. Never fetch or inspect bytes.
        preview = (self._selected,) if guide_preview and self._selected is not None else ()
        station = (self._station_key,) if self._station_key is not None else ()
        for key in dict.fromkeys((*preview, *self._logos, *station)):
            ref = self._focused_reference(inventory, config, view, key)
            if ref is None:
                self._missing += 1
            else:
                refs[key] = ref
        self._refs = refs

    def poll(self) -> bool:
        # Existing owner-poll integration only revokes stale refs, never waits.
        if self._source() != self._binding:
            had_refs = bool(self._refs or self._strip_refs)
            self._strip_refs = False
            self._hide()
            self._binding = None
            self._restore_geometry()
            return had_refs
        return False

    def ready(self, key=None):
        """Resolved reference only (historical adapter name), NOT decoder readiness."""
        if self._source() != self._binding or self._binding is None:
            return None
        if self._selection(self._binding[1]) != self._selected:
            return None
        if not self._guide_preview:
            if key is None:
                return None
            if key == self._selected:
                # An explicit Details dialog still gets the exact current art.
                _, inventory, config, view = self._binding
                return self._focused_reference(inventory, config, view, key)
        return self._refs.get(self._selected if key is None else key)

    def diagnostic_text(self):
        valid = self._binding is not None and self._source() == self._binding
        return text(self.window.strings, 'art_native_status', available=len(self._refs) if valid else 0,
            assigned=len(self._assigned) if valid else 0, unavailable=self._missing if valid else 0)

    def _assign(self, image, key, ref):
        identity = (key, ref) if ref else None
        if self._assigned.get(image) == identity:
            return True
        # Clear old source/selection before replacing; never infer success of decode.
        if not self._try_apply(image, 'setVisible', False) or not self._try_apply(image, 'setImage', ''):
            return False
        self._assigned.pop(image, None)
        if ref:
            if not self._try_apply(image, 'setImage', ref) or not self._try_apply(image, 'setVisible', True):
                return False
            self._assigned[image] = identity
        return True

    def draw(self, sdk):
        if self._source() != self._binding or self._disabled:
            self._hide()
            self._restore_geometry()
            return
        guide = self.window.view == 'Guide'
        region = self.window._chrome.guide_region if guide else 'grid'
        for index in range(GUIDE_ROWS):
            key = self._logos[index] if index < len(self._logos) else None
            ref = self.ready(key) if key is not None else None
            if ref and not self._images:
                try:
                    for n in range(GUIDE_ROWS):
                        y = ROW_TOP + n*ROW_PITCH + (ROW_PITCH - _LOGO_SIZE)//2
                        image = sdk.ControlImage(_LOGO_X, y, _LOGO_SIZE, _LOGO_SIZE, '', aspectRatio=2)
                        self.window.addControls([image])
                        self._images.append(image)
                except Exception:
                    self._disable()
                    return
            self._station_geometry(index, bool(ref))
            if index < len(self._images):
                image = self._images[index]
                y = ROW_TOP + index * ROW_PITCH + (ROW_PITCH - _LOGO_SIZE) // 2 + guide_inset(region)
                if ((ref and not self._try_apply(image, 'setPosition', _LOGO_X, y))
                        or not self._assign(image, key, ref)):
                    self._disable()
                    return
        station_ref = self._refs.get(self._station_key) if guide else None
        if station_ref and self._station_image is None:
            self._station_image = self._control(GUIDE_STATION_LOGO)
        if self._station_image is not None:
            image = self._station_image
            if station_ref and not self._try_apply(image, 'setPosition', *guide_station_logo(region)):
                station_ref = None
            if not self._assign(image, self._station_key, station_ref):
                self._disable()
                return
        ref = self.ready()
        rect = (guide_poster(region) if guide else (96, 831, 222, 199)
                if self.window.view == 'Recordings' else (100, 874, 220, 80)
                if self.window.view == 'DVR' else (1600, 870, 240, 80))
        if ref and self._preview is None:
            try:
                self._preview = sdk.ControlImage(*rect, '', aspectRatio=2)
                self.window.addControls([self._preview])
            except Exception:
                self._disable()
                return
        if self._preview is not None:
            x, y, width, height = rect
            placed = not ref or all((self._try_apply(self._preview, 'setPosition', x, y),
                                     self._try_apply(self._preview, 'setWidth', width),
                                     self._try_apply(self._preview, 'setHeight', height)))
            if not placed:
                # Hide only the misplaced preview. The next draw retries the
                # uncommitted setter; admitted references and logos survive.
                hidden = self._try_apply(self._preview, 'setVisible', False)
                cleared = self._try_apply(self._preview, 'setImage', '')
                self._assigned.pop(self._preview, None)
                if not hidden or not cleared:
                    self._disable()  # Unable to prove revocation, not just a layout failure.
                ref = None
            elif not self._assign(self._preview, self._selected, ref):
                self._disable()
                return
        self._try_apply(self._control(113), 'setWidth', GUIDE_STATUS_WIDTH if guide else 1500 if ref else 1760)

    def close(self):
        self._hide()
        self._binding = None

    def detached(self):
        self._refs = {}
        self._assigned.clear()


def show_media_details(window, row, *, gui=None):
    """Show exact recording thumbnail when available, otherwise existing poster/text."""
    try:
        if not row.detail or len(row.detail.encode('utf-8')) > 32768:
            return False
        from .programme_scope_ui import show_scope
        from .recording_thumbnail import lookup, display
        current, jpeg = lookup(window, row, gui) if gui is not None else (True, None)
        if not current:
            return True  # Do not open fallback for a dismissed or stale selection.
        return display(jpeg, window._artwork_ui.ready(), lambda art_path: show_scope(
            window.path, row.label, row.detail, strings=window.strings,
            art_path=art_path, modal_owner=window)) is True
    except Exception:
        return False
