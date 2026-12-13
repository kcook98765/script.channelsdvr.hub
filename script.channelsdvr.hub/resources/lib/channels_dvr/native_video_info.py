"""Temporarily yield the whole Hub window to Kodi's native Video Info."""
from time import monotonic

from .ui_modal import modal_input


def show(w, xbmc, gui, dialog, item):
    w._dispatcher.assert_owner()
    if not w._owns_playback_foreground() or w.view != 'Guide':
        return False
    window = gui.getCurrentWindowId()
    focus = w._chrome.focus()
    route = w._route
    monitor = xbmc.Monitor()
    was_playing = xbmc.getCondVisibility('Player.HasMedia')
    original_media = xbmc.getInfoLabel('Player.Filenameandpath') if was_playing else ''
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
        try:
            return dialog.info(item) is True
        finally:
            if not w._closed and not monitor.abortRequested():
                playing = xbmc.getCondVisibility('Player.HasMedia')
                new_media = playing and (not was_playing or
                                         xbmc.getInfoLabel('Player.Filenameandpath') != original_media)
                if gui.getCurrentWindowId() == previous and not new_media and w._route is route:
                    w._video_info_return = (route, focus)
                    w.show()
                else:
                    # Don't cover playback or another Kodi destination chosen
                    # from Info with the Guide. End the hidden Hub instead.
                    w.shutdown(close_native=False)
