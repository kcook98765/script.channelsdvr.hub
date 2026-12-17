"""Fence parent callbacks at blocking native dialog boundaries, not on idle polls."""
from contextlib import nullcontext
from functools import partial

from .kodi_compat import default_no_button


def modal_input(window):
    # The operation presenters are also used with standalone fake owners.
    guide_input = getattr(window, '_guide_input', None)
    if guide_input is not None:
        guide_input.flush_grid()
    dispatcher = getattr(window, '_dispatcher', None)
    scope = getattr(dispatcher, 'modal_input', None)
    return scope() if scope is not None else nullcontext()


def modal_call(window, method, *args, **kwargs):
    chrome = getattr(window, '_chrome', None)
    layout = chrome.layout if chrome is not None else None
    origin = chrome.focus() if chrome is not None else None
    with modal_input(window):
        result = method(*args, **kwargs)
    if (chrome is not None and origin is not None
            and chrome.layout is layout and window._owns_input()):
        chrome.restore(origin)
    return result


def dialog_for(window, gui):
    return BoundDialog(window, gui.Dialog())


class ModalGui:
    """Bind injected playback and Series dialogs to the input owner."""
    def __init__(self, window, gui):
        self.window, self.gui = window, gui

    def Dialog(self):
        return dialog_for(self.window, self.gui)


def guarded_confirmation(gui, dialog, *, matrix_deny_repeat=False):
    """Select an explicit default-No route for an audited caller."""
    default_no = default_no_button(gui.gui if isinstance(gui, ModalGui) else gui)
    if default_no is not None:
        return partial(dialog.yesno, defaultbutton=default_no)
    if isinstance(dialog, BoundDialog) and getattr(dialog.window, '_matrix_confirmation', False) is True:
        from .matrix_confirmation_ui import confirm_matrix
        if matrix_deny_repeat:
            return partial(confirm_matrix, dialog.window, deny_repeat=True)
        return partial(confirm_matrix, dialog.window)
    return None


class BoundDialog:
    def __init__(self, window, dialog):
        self.window, self.dialog = window, dialog

    def select(self, *args, **kwargs):
        return modal_call(self.window, self.dialog.select, *args, **kwargs)

    def ok(self, *args, **kwargs):
        return modal_call(self.window, self.dialog.ok, *args, **kwargs)

    def yesno(self, *args, **kwargs):
        if 'defaultbutton' in kwargs and kwargs['defaultbutton'] is None:
            return False
        return modal_call(self.window, self.dialog.yesno, *args, **kwargs)

    def input(self, *args, **kwargs):
        return modal_call(self.window, self.dialog.input, *args, **kwargs)

    def textviewer(self, *args, **kwargs):
        return modal_call(self.window, self.dialog.textviewer, *args, **kwargs)

    def notification(self, *args, **kwargs):
        return self.dialog.notification(*args, **kwargs)  # Nonmodal, no input fence.
