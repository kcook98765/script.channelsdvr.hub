"""Bridge specific Kodi SDK differences without changing item or action admission."""
import re

_VIDEO_SETTERS = {
    'dbid': 'setDbId',
    'mediatype': 'setMediaType',
    'title': 'setTitle',
    'plot': 'setPlot',
    'filenameandpath': 'setFilenameAndPath',
    'tvshowtitle': 'setTvShowTitle',
    'year': 'setYear',
    'season': 'setSeason',
    'episode': 'setEpisode',
    'genre': 'setGenres',
    'mpaa': 'setMpaa',
    'playcount': 'setPlaycount',
}


def set_video_metadata(item, labels):
    """Apply labels to an already admitted item using the available binding."""
    getter = getattr(item, 'getVideoInfoTag', None)
    tag = getter() if callable(getter) else None
    setters = [(getattr(tag, _VIDEO_SETTERS[key], None), value) for key, value in labels.items()]
    # Matrix exposes a read-only tag. Choose the binding before writing any
    # fields so a failing setter on newer Kodi is never retried as a legacy write.
    if all(callable(setter) for setter, _ in setters):
        for setter, value in setters:
            setter(value)
    else:
        item.setInfo('video', labels)


def default_no_button(gui):
    value = getattr(gui, 'DLG_YESNO_NO_BTN', None)
    return value if type(value) is int else None


def matrix_confirmation_available(host, gui):
    """Admit the private dialog only on the verified Matrix SDK/skin family."""
    try:
        if (hasattr(gui, 'DLG_YESNO_NO_BTN') or not callable(getattr(gui, 'WindowXMLDialog', None))
                or host.getSkinDir() != 'skin.estuary'):
            return False
        build = host.getInfoLabel('System.BuildVersion')
        return type(build) is str and re.fullmatch(
            r'19\.5(?:\.0)?(?: \(19\.5\.0\))?(?: Git:[A-Za-z0-9._+-]+)?', build) is not None
    except Exception:
        return False


def confirm_discard(dialog, default_no, heading, message, no, yes):
    """Confirm discard of a local-only draft, with No selected on Matrix too."""
    if default_no is None:
        choice = dialog.select(heading, [no, yes], preselect=0)
        return type(choice) is int and choice == 1
    return dialog.yesno(heading, message, defaultbutton=default_no) is True


def no_native_modal(gui):
    # Kodi returns WINDOW_INVALID when there is no topmost modal.
    dialog_id = gui.getCurrentWindowDialogId()
    return type(dialog_id) is int and dialog_id == 9999


def connection_host(origin):
    """Return the display host used by the existing connection editor."""
    authority = origin[len('http://'):] if origin.startswith('http://') else origin
    if authority.endswith(':8089'):
        authority = authority[:-len(':8089')]
    return authority[1:-1] if authority.startswith('[') and authority.endswith(']') else authority
