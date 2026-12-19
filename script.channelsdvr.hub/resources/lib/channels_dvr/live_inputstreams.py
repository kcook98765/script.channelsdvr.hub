"""Read live inputstream availability and route explicit setup actions to Kodi."""

import json

from .ui_text import text


FFMPEGDIRECT_ID = 'inputstream.ffmpegdirect'
ADAPTIVE_ID = 'inputstream.adaptive'
LABEL_PREFIX = {FFMPEGDIRECT_ID: 'timeshift', ADAPTIVE_ID: 'adaptive'}
_DETAILS_QUERIES = {
    addon_id: json.dumps({
        'jsonrpc': '2.0', 'id': 1, 'method': 'Addons.GetAddonDetails',
        'params': {'addonid': addon_id, 'properties': ['enabled']},
    })
    for addon_id in LABEL_PREFIX
}
_VERSION_QUERY = json.dumps({
    'jsonrpc': '2.0', 'id': 1, 'method': 'Application.GetProperties',
    'params': {'properties': ['version']},
})
_SETUP_ACTIONS = {
    'enabled': ('configure', 'Addon.OpenSettings'),
    'disabled': ('enable', 'EnableAddon'),
    'missing': ('install', 'InstallAddon'),
}


def availability(execute_jsonrpc, addon_id):
    """Return only a closed status from Kodi's local add-on manager."""
    try:
        response = json.loads(execute_jsonrpc(_DETAILS_QUERIES[addon_id]))
        if response['id'] == 1:
            if 'error' in response:
                # Omega returns InvalidParams for an unknown installed add-on ID.
                if response['error']['code'] == -32602:
                    return 'missing'
            else:
                addon = response['result']['addon']
                if addon['addonid'] == addon_id and type(addon['enabled']) is bool:
                    return 'enabled' if addon['enabled'] else 'disabled'
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        pass
    return 'unknown'


def kodi_major(execute_jsonrpc):
    """Read the Kodi application version using the supported JSON-RPC property."""
    try:
        response = json.loads(execute_jsonrpc(_VERSION_QUERY))
        if response['id'] == 1 and 'error' not in response:
            major = response['result']['version']['major']
            if type(major) is int and major >= 19:
                return major
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        pass
    return None


def setup(addon_id, dialog, read_status, strings, *, current, execute):
    """Show the current status before any native install, enable or settings action."""
    if not current():
        return
    status = read_status()
    action = _SETUP_ACTIONS.get(status)
    prefix = LABEL_PREFIX[addon_id] + '_'
    title = text(strings, prefix + 'setup')
    if action is None:
        dialog.ok(title, text(strings, prefix + 'unknown'))
        return
    label, builtin = action
    answer = dialog.select(title, [text(strings, 'timeshift_cancel'), text(strings, prefix + label)],
                           preselect=0)
    if type(answer) is not int or answer != 1 or not current():
        return
    latest = read_status()
    if not current():
        return
    if latest != status:
        dialog.ok(title, text(strings, prefix + 'changed'))
        return
    execute(f'{builtin}({addon_id})')
