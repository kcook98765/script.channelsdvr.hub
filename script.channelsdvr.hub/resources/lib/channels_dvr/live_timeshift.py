"""Read FFmpeg Direct availability and route explicit setup actions to Kodi."""

import json

from .ui_text import text


FFMPEGDIRECT_ID = 'inputstream.ffmpegdirect'
_DETAILS_QUERY = json.dumps({
    'jsonrpc': '2.0', 'id': 1, 'method': 'Addons.GetAddonDetails',
    'params': {'addonid': FFMPEGDIRECT_ID, 'properties': ['enabled']},
})
_SETUP_ACTIONS = {
    'enabled': ('timeshift_configure', 'Addon.OpenSettings'),
    'disabled': ('timeshift_enable', 'EnableAddon'),
    'missing': ('timeshift_install', 'InstallAddon'),
}


def availability(execute_jsonrpc):
    """Return only a closed status from Kodi's local add-on manager."""
    try:
        response = json.loads(execute_jsonrpc(_DETAILS_QUERY))
        if response['id'] == 1:
            if 'error' in response:
                # Omega returns InvalidParams for an unknown installed add-on ID.
                if response['error']['code'] == -32602:
                    return 'missing'
            else:
                addon = response['result']['addon']
                if addon['addonid'] == FFMPEGDIRECT_ID and type(addon['enabled']) is bool:
                    return 'enabled' if addon['enabled'] else 'disabled'
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        pass
    return 'unknown'


def setup(dialog, read_status, strings, *, current, execute):
    """Show the current status before any native install, enable or settings action."""
    if not current():
        return
    status = read_status()
    action = _SETUP_ACTIONS.get(status)
    title = text(strings, 'timeshift_setup')
    if action is None:
        dialog.ok(title, text(strings, 'timeshift_unknown'))
        return
    label, builtin = action
    answer = dialog.select(title, [text(strings, 'timeshift_cancel'), text(strings, label)],
                           preselect=0)
    if type(answer) is not int or answer != 1 or not current():
        return
    latest = read_status()
    if not current():
        return
    if latest != status:
        dialog.ok(title, text(strings, 'timeshift_changed'))
        return
    execute(f'{builtin}({FFMPEGDIRECT_ID})')
