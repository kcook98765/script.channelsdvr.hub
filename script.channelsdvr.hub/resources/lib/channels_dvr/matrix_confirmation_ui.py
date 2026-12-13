"""Owner-bound, one-use confirmation for the private Matrix candidate."""
from time import monotonic
from uuid import uuid4

import xbmcgui

from .ui_dispatch import CONFIRMATION_INPUT_QUIET
from .ui_modal import modal_call

NO = 100
YES = 101
SCROLL = 202
LEFT, RIGHT, UP = 1, 2, 3
_IDENTITY = 'Hub.MatrixConfirmation'


class MatrixConfirmation(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, title, message, decline, accept, hint, deny_repeat=False):
        super().__init__(*args)
        self._labels = title, message, decline, accept, hint
        self._marker = uuid4().hex
        self._ready = self._armed = self._closed = self._accepted = self._failed = False
        self._yes_clicked = False
        self._deny_repeat = deny_repeat

    def _finish(self, accept=False):
        if self._closed:
            return
        self._closed = True
        try:
            self.close()
            self._accepted = accept is True
        except Exception:
            self._failed = True

    def _fail(self):
        self._failed = True
        self._finish()

    def _assert_dialog(self):
        ident = xbmcgui.getCurrentWindowDialogId()
        if type(ident) is not int or ident == 9999 or xbmcgui.Window(ident).getProperty(_IDENTITY) != self._marker:
            raise RuntimeError('Matrix dialog is no longer current')

    def _disarm(self):
        self._armed = self._yes_clicked = False
        self._yes.setEnabled(False)

    def _focus_id(self):
        focus = self.getFocusId()
        if type(focus) is not int or focus not in (NO, YES, SCROLL):
            raise RuntimeError('Unknown Matrix dialog focus')
        return focus

    def onInit(self):
        if self._closed:
            return
        try:
            if self._ready:
                raise RuntimeError('Repeated Matrix dialog initialization')
            self.setProperty(_IDENTITY, self._marker)
            self._assert_dialog()
            title, message, decline, accept, hint = self._labels
            self.getControl(200).setLabel(title)
            body = self.getControl(201)
            body.reset()
            body.setText(message)
            body.scroll(0)
            self.getControl(NO).setLabel(decline)
            self._yes = self.getControl(YES)
            self._yes.setLabel(accept)
            self._disarm()
            self.getControl(203).setLabel(hint)
            self.setFocusId(NO)
            if self._focus_id() != NO:
                raise RuntimeError('default No focus unavailable')
            self._arm_after = monotonic() + CONFIRMATION_INPUT_QUIET
            self._ready = True
        except Exception:
            self._fail()

    def onAction(self, action):
        if self._closed:
            return
        try:
            ident = action.getId()
            if type(ident) is not int:
                raise RuntimeError('Invalid Matrix dialog action')
            if not self._ready or ident in (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU):
                self._finish()
                return
            self._assert_dialog()
            focus = self._focus_id()
            if self._yes_clicked:
                # Matrix queues the native button click before onAction. A
                # matching Select must follow while this exact modal owns Yes.
                self._finish(ident == xbmcgui.ACTION_SELECT_ITEM and self._armed and focus == YES)
            elif ident == RIGHT and self._armed and self._deny_repeat:
                self._finish()
            elif ident == RIGHT and focus == NO and not self._armed:
                now = monotonic()
                if now < self._arm_after:
                    self._arm_after = now + CONFIRMATION_INPUT_QUIET
                    return
                self._yes.setEnabled(True)
                self.setFocusId(YES)
                # The later click/action must independently observe Yes focus.
                self._armed = True
            elif ident == LEFT and focus != SCROLL:
                self._disarm()
                self.setFocusId(NO)
            elif ident == UP and focus in (YES, NO):
                self._disarm()
                self.setFocusId(SCROLL)
            elif ident == RIGHT and focus == SCROLL:
                self._disarm()
                self.setFocusId(NO)
            elif self._armed and ident != RIGHT:
                self._disarm()
                self.setFocusId(NO)
        except Exception:
            self._fail()

    def onFocus(self, control_id):
        if self._closed or not self._ready:
            return
        try:
            self._assert_dialog()
            if type(control_id) is not int or control_id not in (NO, YES, SCROLL):
                self._fail()
            elif self._armed and control_id != YES:
                self._disarm()
        except Exception:
            self._fail()

    def onClick(self, control_id):
        if self._closed:
            return
        try:
            if type(control_id) is not int:
                raise RuntimeError('Invalid Matrix dialog control')
            if not self._ready or control_id == NO:
                self._finish()
            elif control_id == YES:
                self._assert_dialog()
                if self._armed and not self._yes_clicked and self._focus_id() == YES:
                    self._yes_clicked = True
                else:
                    self._finish()
        except Exception:
            self._fail()


def confirm_matrix(owner, heading, message, *, deny_repeat=False):
    try:
        dispatcher = owner._dispatcher
        dispatcher.assert_owner()
        if owner._matrix_confirmation is not True or owner._owns_playback_foreground() is not True:
            return False
        decline, accept, hint = (owner.t(key) for key in ('no', 'yes', 'matrix_confirm_hint'))
        if (not all(type(value) is str and value.strip() for value in
                    (owner.path, heading, message, decline, accept, hint))
                or len(message.encode('utf-8')) > 32768):
            return False
        dialog = MatrixConfirmation('MatrixConfirmation.xml', owner.path, 'Default', '1080i',
                                    title=heading, message=message, decline=decline, accept=accept, hint=hint,
                                    deny_repeat=deny_repeat)

        def show():
            with dispatcher.matrix_confirmation_input() as current:
                try:
                    dialog.doModal()
                finally:
                    dialog._finish()
            return current

        input_current = modal_call(owner, show)
        return (dialog._ready and dialog._accepted and not dialog._failed
                and owner._matrix_confirmation is True and owner._owns_playback_foreground() is True
                and input_current())
    except Exception:
        return False
