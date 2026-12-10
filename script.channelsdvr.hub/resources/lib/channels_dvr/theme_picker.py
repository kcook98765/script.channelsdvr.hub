"""Owned Kodi dialog: focus previews only; the Hub owner commits a closed choice."""
import xbmcgui

from .hub_theme import THEME_CHOICES, THEME_CONTROL_IDS, THEME_LABELS
from .ui_modal import dialog_for, modal_call


class ThemePicker(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, strings, saved):
        super().__init__(*args)
        self.translate, self.saved = strings, saved
        self.result = None
        self.ready = self.finished = False

    def onInit(self):
        if self.finished:
            return
        try:
            self.getControl(100).setLabel(self.translate('hub_theme'))
            saved = self.translate(THEME_LABELS[self.saved])
            self.getControl(101).setLabel(self.translate('theme_preview_saved', theme=saved))
            self.getControl(102).setLabel(self.translate('theme_preview_keys'))
            self.getControl(207).setLabel(self.translate('close'))
            for ident, name in THEME_CONTROL_IDS.items():
                self.getControl(ident).setLabel(self.translate(THEME_LABELS[name]))
            self.setFocusId(next(ident for ident, name in THEME_CONTROL_IDS.items() if name == self.saved))
            self.ready = True
        except Exception:
            self.close()

    def onClick(self, ident):
        if not self.ready or self.finished:
            return
        if ident == 207:
            self.close()
        elif ident in THEME_CONTROL_IDS and self.getFocusId() == ident:
            self.result = THEME_CONTROL_IDS[ident]
            self.close()

    def onAction(self, action):
        if action.getId() in (10, 92):
            self.close()

    def close(self):
        if not self.finished:
            self.finished = True
            super().close()


def choose(w, saved):
    control = ThemePicker('ThemePicker.xml', w.path, 'Default', '1080i', strings=w.t, saved=saved)
    try:
        modal_call(w, control.doModal)
        return control.result
    finally:
        control.close()


def show_picker(w, gui):
    w._dispatcher.assert_owner()
    if not w._owns_input() or w.view != 'Settings':
        return
    route, layout = w._route, w._chrome.layout
    try:
        before = w.get_setting('hub_theme')
        saved = before if before in THEME_CHOICES else 'purple'
        selection = choose(w, saved)
        if (selection not in THEME_CHOICES or selection == saved or not w._owns_input()
                or w._route is not route or w._chrome.layout is not layout
                or w.get_setting('hub_theme') != before):
            return
        if w.save_theme(selection):
            return
    except (AttributeError, RuntimeError, TypeError, ValueError):
        pass
    if w._owns_input() and not w._closed and w._route is route:
        dialog_for(w, gui).ok(w.t('hub_theme'), w.t('theme_preview_failed'))
