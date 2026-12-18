"""Read-only preflight for OS-mounted Channels recordings."""

import os
from functools import partial
from pathlib import Path
import stat
from queue import Empty, Queue
from threading import Lock, Thread
from time import monotonic
from unicodedata import category


_PROBE_SECONDS = 2.0
_PROBE_SLOT = Lock()
_VIDEO_MIME = {'.mpg': 'video/mpeg', '.mpeg': 'video/mpeg', '.ts': 'video/mp2t'}


def _parts(path):
    if (type(path) is not str or len(path) > 4096 or any(
            char in '\\:%?#|;' or category(char) in ('Cc', 'Cf', 'Cs') for char in path)):
        return ()
    parts = tuple(path.split('/'))
    if any(not part.strip() or part in ('.', '..') for part in parts):
        return ()
    return parts


def recordings_root_path(root):
    """Accept the same absolute POSIX spelling for setup and playback."""
    if type(root) is not str or not root.startswith('/'):
        return ''
    # Single leading slash, absolute non-system-root directory, optional trailing slash.
    path = root[:-1] if root.endswith('/') else root
    return path if _parts(path[1:]) else ''


def _canonical_root(root, expired):
    directory = Path(os.path.realpath(root))
    # Check the canonical path too because Kodi receives that exact spelling.
    if recordings_root_path(str(directory)) and not expired() and stat.S_ISDIR(directory.lstat().st_mode):
        return directory
    return None


def _mounted_file(root, parts, expired):
    try:
        directory = _canonical_root(root, expired)
        if directory is None:
            return None
        # Reject symlinks below the trusted root before inspecting their targets.
        for part in parts[:-1]:
            directory /= part
            if expired() or not stat.S_ISDIR(directory.lstat().st_mode):
                return None
        candidate = directory / parts[-1]
        if (expired() or not stat.S_ISREG(candidate.lstat().st_mode)
                or expired() or not os.access(candidate, os.R_OK)):
            return None
        return str(candidate)
    except (OSError, RuntimeError, ValueError):
        return None


def _readable_directory(root, expired):
    try:
        directory = _canonical_root(root, expired)
        if directory is not None and not expired() and os.access(directory, os.R_OK | os.X_OK) and not expired():
            with os.scandir(directory) as entries:
                next(entries, None)
            return True
    except (OSError, RuntimeError, ValueError):
        pass
    return False


def _bounded_probe(check, cancelled):
    """Return only a timely result, with one in-flight OS probe per interpreter.

    An OS call on a mounted share can hang. The calling thread stops waiting at
    the deadline, and the busy slot prevents a second probe in this interpreter.
    """
    if cancelled() or not _PROBE_SLOT.acquire(blocking=False):
        return None

    results = Queue(maxsize=1)
    deadline = monotonic() + _PROBE_SECONDS

    def expired():
        return cancelled() or monotonic() >= deadline

    def run():
        try:
            result = None if expired() else check(expired)
        finally:
            _PROBE_SLOT.release()
        results.put_nowait(result)

    try:
        Thread(target=run, name='channels-recording-file', daemon=True).start()
    except RuntimeError:
        _PROBE_SLOT.release()
        return None
    while not cancelled():
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            result = results.get(timeout=min(remaining, 0.05))
        except Empty:
            continue
        return result if not expired() else None
    return None


def probe_recordings_root(root, cancelled):
    """Check that Kodi's OS account can list the folder without opening media."""
    path = recordings_root_path(root)
    return bool(os.name == 'posix' and path and _bounded_probe(partial(_readable_directory, path), cancelled))


def probe_recording(root, relative_path, cancelled):
    """Return (native path, MIME) before the deadline, or keep the stream."""
    if os.name != 'posix' or cancelled():
        return None
    root_path = recordings_root_path(root)
    parts = _parts(relative_path)
    if not root_path or not parts:
        return None
    mime = _VIDEO_MIME.get(os.path.splitext(parts[-1])[1].lower())
    if mime is None:
        return None
    path = _bounded_probe(partial(_mounted_file, root_path, parts), cancelled)
    return (path, mime) if path else None
