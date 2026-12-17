"""Read-only preflight for OS-mounted Channels recordings."""

import os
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


def _mounted_file(root, parts, expired):
    try:
        directory = Path(os.path.realpath(root))
        # Check the canonical path too because Kodi receives that exact spelling.
        if not _parts(str(directory)[1:]) or expired() or not stat.S_ISDIR(directory.lstat().st_mode):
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


def probe_recording(root, relative_path, cancelled):
    """Return (native path, MIME) before the deadline, or keep the stream.

    A mounted share can hang in a filesystem call. The serial metadata worker
    only waits for the bounded result, even across cancellations and reconnects.
    """
    if os.name != 'posix' or type(root) is not str or not root.startswith('/') or cancelled():
        return None
    # Single leading slash, absolute non-system-root directory, optional trailing slash.
    root_path = root[:-1] if root.endswith('/') else root
    if not _parts(root_path[1:]):
        return None
    parts = _parts(relative_path)
    if not parts:
        return None
    mime = _VIDEO_MIME.get(os.path.splitext(parts[-1])[1].lower())
    if mime is None or not _PROBE_SLOT.acquire(blocking=False):
        return None

    results = Queue(maxsize=1)
    deadline = monotonic() + _PROBE_SECONDS

    def expired():
        return cancelled() or monotonic() >= deadline

    def check_file():
        try:
            path = None if expired() else _mounted_file(root_path, parts, expired)
        finally:
            _PROBE_SLOT.release()
        results.put_nowait(path)

    try:
        Thread(target=check_file, name='channels-recording-file', daemon=True).start()
    except RuntimeError:
        _PROBE_SLOT.release()
        return None
    while not cancelled():
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            path = results.get(timeout=min(remaining, 0.05))
        except Empty:
            continue
        return (path, mime) if path and not expired() else None
    return None
