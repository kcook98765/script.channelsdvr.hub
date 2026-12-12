"""Kodi modal for comparing two local display templates, without touching DVR data."""
import xbmcgui

from .ui_modal import modal_call


class LayoutPicker(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, owner, saved, alternate):
        super().__init__(*args)
        self.owner = owner
        self.modes = {200: 'details', 201: alternate}
        self.saved = saved
        self.result = None
        self.ready = self.finished = False

    def onInit(self):
        try:
            self.getControl(100).setLabel(self.owner.t('list_layout'))
            self.getControl(101).setLabel(self.owner.t('list_layout_keys'))
            for ident, mode in self.modes.items():
                label = self.owner.t(f'list_layout_{mode}')
                self.getControl(ident).setLabel(label)
                self.getControl(ident + 100).setImage(self.owner._texture_file(f'layout-{mode}.png'))
                self.getControl(ident + 200).setLabel(self.owner.t(f'list_layout_{mode}_hint'))
            self.setFocusId(next(k for k, v in self.modes.items() if v == self.saved))
            self.ready = True
        except (AttributeError, RuntimeError, TypeError, ValueError):
            self.close()

    def onClick(self, ident):
        if self.ready and not self.finished and ident in self.modes and self.getFocusId() == ident:
            self.result = self.modes[ident]
            self.close()

    def onAction(self, action):
        if action.getId() in (10, 92):
            self.close()

    def close(self):
        if not self.finished:
            self.finished = True
            super().close()


def choose(w, saved, alternate):
    picker = LayoutPicker('LayoutPicker.xml', w.path, 'Default', '1080i',
                          owner=w, saved=saved, alternate=alternate)
    try:
        modal_call(w, picker.doModal)
        return picker.result
    finally:
        picker.close()
