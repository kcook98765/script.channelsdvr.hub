"""Temporarily yield the whole Hub window to Kodi's native Video Info."""
from time import monotonic

from .kodi_compat import no_native_modal
from .ui_modal import modal_input


def show(w, xbmc, gui, dialog, item):
    w._dispatcher.assert_owner()
    if not w._owns_playback_foreground() or w.view != 'Guide':
        return False
    open_info = getattr(dialog, 'info', None)
    if not callable(open_info):
        return False
    window = gui.getCurrentWindowId()
    focus = w._chrome.focus()
    route = w._route
    monitor = xbmc.Monitor()
    was_playing = xbmc.getCondVisibility('Player.HasMedia')
    original_media = xbmc.getInfoLabel('Player.Filenameandpath') if was_playing else ''

    def can_return(previous):
        if w._route is not route or gui.getCurrentWindowId() != previous or not no_native_modal(gui):
            return False
        if not xbmc.getCondVisibility('Player.HasMedia'):
            return True
        return was_playing and xbmc.getInfoLabel('Player.Filenameandpath') == original_media

    with modal_input(w):
        # Base close returns to the previous Kodi window without shutting
        # down this Hub or touching its selection, controller or DVR state.
        gui.WindowXML.close(w)
        deadline = monotonic() + .5
        previous = gui.getCurrentWindowId()
        while previous == window and monotonic() < deadline and not monitor.waitForAbort(.025):
            previous = gui.getCurrentWindowId()
        if previous == window or monitor.abortRequested():
            return False
        restored = False
        try:
            opened = can_return(previous) and open_info(item) is True
        finally:
            if not w._closed and not monitor.abortRequested():
                if can_return(previous):
                    w._native_focus_return = (route, focus)
                    w.show()
                    restored = True
                else:
                    # Don't cover playback or another Kodi destination chosen
                    # from Info with the Guide. End the hidden Hub instead.
                    w.shutdown(close_native=False)
        return opened or not restored
