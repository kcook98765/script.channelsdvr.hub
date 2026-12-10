"""Optional, exact recording image with bounded same-origin GETs and no redirects."""
import json
import re
import tempfile
from os import unlink
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from .metadata_http import _NoRedirect, _origin, _unique_object
from .ui_modal import modal_input

_WAIT = 1.5
_MAX_JSON = 64 * 1024
_MAX_ART = 512 * 1024


def _read(opener, url, mime, cap, deadline, cancelled):
    def remaining():
        timeout = deadline - monotonic()
        if timeout <= 0 or cancelled():
            raise TimeoutError
        return timeout

    try:
        with opener.open(Request(url, method='GET', headers={'Accept': mime, 'Accept-Encoding': 'identity'}),
                         timeout=remaining()) as response:
            types = response.headers.get_all('Content-Type', [])
            encoding = response.headers.get_all('Content-Encoding', [])
            if (response.status != 200 or response.geturl() != url or len(types) != 1
                    or types[0].split(';', 1)[0].strip().lower() != mime
                    or (encoding and encoding != ['identity'])):
                raise ValueError
            result = bytearray()
            while True:
                remaining()
                chunk = response.read1(min(8192, cap + 1 - len(result)))
                if not chunk:
                    remaining()
                    return bytes(result)
                result.extend(chunk)
                if len(result) > cap:
                    raise ValueError
    except HTTPError as error:
        error.close()
        raise


def fetch(origin, file_id, deadline, cancelled, *, opener=None):
    if type(file_id) is not str or not re.fullmatch('[1-9][0-9]{0,18}', file_id):
        return None
    try:
        origin = _origin(origin)
        if opener is None:
            opener = build_opener(ProxyHandler({}), _NoRedirect())
        episode = json.loads(_read(opener, origin + '/api/v1/episodes/' + file_id,
                                  'application/json', _MAX_JSON, deadline, cancelled),
                             object_pairs_hook=_unique_object)
        if type(episode) is not dict or type(episode.get('id')) not in (str, int) or str(episode['id']) != file_id:
            return None
        path = '/dvr/files/' + file_id + '/preview.jpg'
        if episode.get('thumbnail_url') not in (path, origin + path):
            return None
        jpeg = _read(opener, origin + path, 'image/jpeg', _MAX_ART, deadline, cancelled)
        if len(jpeg) >= 5 and jpeg.startswith(b'\xff\xd8\xff') and jpeg.endswith(b'\xff\xd9'):
            return jpeg
    except Exception:
        pass  # Optional art; network, format and timeout errors use the original poster.
    return None


class ThumbnailRun:
    def __init__(self, origin, file_id, deadline):
        self.cancel = Event()
        self.result = Queue(maxsize=1)

        def run():
            self.result.put_nowait(fetch(origin, file_id, deadline, self.cancel.is_set))

        self.thread = Thread(target=run, name='channels-recording-thumbnail', daemon=True)


def lookup(window, row, gui):
    """Return (still-current, optional JPEG); never join the network worker."""
    if window.view != 'Recordings' or row.children:
        return True, None
    config = window._recording_ui._current_config()
    recording = window.library.selected_recording() if window.library.selected is row else None
    if (config is None or recording is None or recording.namespace != config.namespace
            or recording.provenance not in ('dvr', 'unknown')):
        return True, None
    session = window._live_session
    revision = getattr(session, '_generation', None)

    def current():
        return (not window._closed and window._owns_input()
                and window.view == 'Recordings' and window.library.selected is row
                and window._live_session is session and getattr(session, '_generation', None) == revision
                and window._recording_ui._current_config() == config)

    if not current():
        return False, None
    old_run = getattr(window, '_thumbnail_run', None)
    if old_run is not None and old_run.thread.is_alive():
        return True, None
    progress = gui.DialogProgress()
    deadline = monotonic() + _WAIT
    run = window._thumbnail_run = ThumbnailRun(config.origin, recording.id, deadline)
    jpeg = None
    dismissed = False
    with modal_input(window):
        try:
            progress.create(window.t('recordings'))
            run.thread.start()
            while monotonic() < deadline:
                if progress.iscanceled():
                    dismissed = True
                    break
                try:
                    jpeg = run.result.get(timeout=.05)
                    dismissed = progress.iscanceled()
                    if monotonic() >= deadline:
                        jpeg = None
                    break
                except Empty:
                    continue
        finally:
            run.cancel.set()
            progress.close()
    return not dismissed and current(), jpeg


def display(jpeg, poster, show):
    """Scoped host temp file; no provider URL is handed to Kodi for loading."""
    if jpeg is None:
        return show(poster)
    name = None
    try:
        try:
            with tempfile.NamedTemporaryFile(mode='wb', prefix='channels-preview-', suffix='.jpg', delete=False) as stream:
                name = stream.name
                stream.write(jpeg)
        except OSError:
            return show(poster)
        return show(name)
    finally:
        if name is not None:
            try:
                unlink(name)
            except OSError:
                pass
