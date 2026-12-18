"""Pick and check a POSIX recordings folder from add-on Playback settings."""

import json
import os

from .recording_files import probe_recordings_root, recordings_root_path
from .ui_text import capture


def _video_source_paths(execute_jsonrpc):
    reply = json.loads(execute_jsonrpc(json.dumps({
        'jsonrpc': '2.0', 'id': 1, 'method': 'Files.GetSources', 'params': {'media': 'video'},
    })))
    items = reply['result'].get('sources', [])
    if not isinstance(items, list):
        raise ValueError('Invalid Kodi sources response')
    # Use supported paths only. Kodi's source labels are arbitrary user text.
    paths = (recordings_root_path(item.get('file')) for item in items if isinstance(item, dict))
    return list(dict.fromkeys(path for path in paths if path))


def pick_recordings_root(addon, dialog, execute_jsonrpc, cancelled, settings_open):
    def can_apply():
        return not cancelled() and settings_open()

    if not can_apply():
        return
    strings = capture(addon.getLocalizedString, keys=(
        'recordings_setup', 'recordings_setup_browse', 'recordings_setup_sources',
        'recordings_setup_no_sources', 'recordings_setup_bad_path', 'recordings_setup_unreadable',
        'recordings_setup_ready', 'recordings_setup_error',
    ))
    title = strings['recordings_setup']

    def notice(key):
        if can_apply():
            dialog.ok(title, strings[key])

    if os.name != 'posix':
        notice('recordings_setup_bad_path')
        return

    try:
        method = dialog.select(title, [strings['recordings_setup_browse'], strings['recordings_setup_sources']])
        if method not in (0, 1) or not can_apply():
            return
        before = addon.getSettingString('recordings_root')
        current = recordings_root_path(before)
        if method == 0:
            default = current + '/' if current and probe_recordings_root(current, cancelled) else ''
            if not can_apply():
                return
            # Kodi returns the supplied default on Back. Keep the manual value verbatim.
            selected = dialog.browseSingle(0, title, 'local', '', False, False, default)
            if not selected or selected == default:
                return
        else:
            paths = _video_source_paths(execute_jsonrpc)
            if not paths:
                notice('recordings_setup_no_sources')
                return
            if not can_apply():
                return
            preselect = paths.index(current) if current in paths else -1
            index = dialog.select(strings['recordings_setup_sources'], paths, preselect=preselect)
            if not 0 <= index < len(paths):
                return
            selected = paths[index]

        if not can_apply():
            return
        path = recordings_root_path(selected)
        if not path:
            notice('recordings_setup_bad_path')
        elif not probe_recordings_root(path, cancelled):
            notice('recordings_setup_unreadable')
        elif can_apply():
            if path != current and (addon.getSettingString('recordings_root') != before
                                    or not addon.setSettingString('recordings_root', path)):
                notice('recordings_setup_error')
                return
            notice('recordings_setup_ready')
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        notice('recordings_setup_error')
