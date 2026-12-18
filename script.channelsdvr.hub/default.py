"""Kodi-only custom-window entry point."""

import os
import sys

import xbmcaddon

ADDON = xbmcaddon.Addon("script.channelsdvr.hub")
sys.path.insert(0, os.path.join(ADDON.getAddonInfo("path"), "resources", "lib"))


def open_hub(view=None):
    from channels_dvr.kodi_ui import open_window

    open_window(ADDON.getAddonInfo("path"), ADDON, start_view=view)


def setup_recordings_folder():
    import xbmc
    import xbmcgui

    from channels_dvr.recordings_setup import pick_recordings_root

    pick_recordings_root(ADDON, xbmcgui.Dialog(), xbmc.executeJSONRPC, xbmc.Monitor().abortRequested,
                         lambda: xbmc.getCondVisibility('Window.IsActive(addonsettings)'))


if __name__ == "__main__":
    if sys.argv[1:] == ['setup-recordings']:
        setup_recordings_folder()
    else:
        from channels_dvr.ui_routes import launch_view

        # Kodi script arguments are closed view names, never URLs or paths.
        view = None if len(sys.argv) == 1 else launch_view(sys.argv[1] if len(sys.argv) == 2 else 'Dashboard')
        open_hub(view)
