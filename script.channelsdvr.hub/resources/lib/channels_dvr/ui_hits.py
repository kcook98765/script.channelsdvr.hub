"""Bounded native hit controls over the Hub's existing drawn content.

The target never changes underneath a control ID. Replace moved/rebound hits
instead of recycling a visible slot; delayed callbacks for removed IDs are inert.
"""

from __future__ import annotations

from dataclasses import dataclass
from .guide import GuideController


@dataclass(frozen=True)
class Hit:
    rect: tuple[int, int, int, int]
    key: tuple


class ContentHits:
    def __init__(self, window):
        self.window = window
        self.controls = {}
        self.scope = None
        self.plan = ()
        self.last_id = 0
        self.disabled = False
        self._retired = []

    def clear(self, *, batch=False):
        controls, self.controls = self.controls, {}
        retired, self._retired = self._retired, []
        self.plan, self.scope = (), None
        for control in retired:
            self._remove_control(control)
        self._remove_many([control for _, control in controls.values()], batch=batch)

    def _remove_control(self, control):
        try:
            self.window.removeControl(control)
        except Exception:
            self.disabled = True  # a broken removal must not grow the overlay pool
            self._retired.append(control)  # retry on reset/shutdown, not each idle paint
            for method in ('setEnabled', 'setVisible'):
                try:
                    getattr(control, method)(False)
                except Exception:
                    pass  # Unpublished controls can never dispatch.

    def _remove_many(self, controls, *, batch):
        remove_many = getattr(self.window, 'removeControls', None) if batch else None
        if len(controls) > 1 and callable(remove_many):
            try:
                remove_many(controls)
                return
            except Exception:
                # A partial failure must not allow old pointer targets back in.
                self.disabled = True
        for control in controls:
            self._remove_control(control)

    def _register(self, hit, button):
        try:
            ident = button.getId()
            if type(ident) is int and ident > self.last_id and ident >= 1000:
                self.last_id = ident
                button.setNavigation(button, button, button, button)
                self.controls[hit] = ident, button
                return
        except Exception:
            pass
        # Never publish a recycled or incompletely initialized pointer ID.
        self._remove_control(button)

    def _add_many(self, gui, plan, *, batch):
        pending = []
        seen = set(self.controls)
        for hit in plan:
            if hit in seen:
                continue
            try:
                # Missing textures keep Kodi's button art off the painted cell.
                button = gui.ControlButton(*hit.rect, '', focusTexture='-', noFocusTexture='-')
                pending.append((hit, button))
                seen.add(hit)
            except Exception:
                pass
        if not pending:
            return
        add_many = getattr(self.window, 'addControls', None) if batch else None
        if len(pending) > 1 and callable(add_many):
            try:
                add_many([button for _, button in pending])
            except Exception:
                # The API may have attached a prefix; clean up and fail closed.
                self.disabled = True
                for _, button in pending:
                    self._remove_control(button)
                return
            for hit, button in pending:
                if self.disabled:
                    self._remove_control(button)
                else:
                    self._register(hit, button)
        else:
            for hit, button in pending:
                if self.disabled:
                    break
                try:
                    self.window.addControl(button)
                except Exception:
                    self._remove_control(button)
                    continue
                self._register(hit, button)

    def sync(self, gui, scope, plan, *, batch=False):
        if self.disabled:
            return ()
        plan = plan[:GuideController.max_cells]
        if scope != self.scope:
            self.clear(batch=batch)
        if self.disabled:
            return ()
        if scope != self.scope or plan != self.plan:
            self.scope, self.plan = scope, plan
            wanted = set(plan)
            removed = [self.controls.pop(hit)[1] for hit in tuple(self.controls) if hit not in wanted]
            self._remove_many(removed, batch=batch)
            if not self.disabled:
                self._add_many(gui, plan, batch=batch)
        if self.disabled:
            self.clear(batch=batch)
            return ()
        return tuple((ident, hit) for hit, (ident, _) in self.controls.items())
