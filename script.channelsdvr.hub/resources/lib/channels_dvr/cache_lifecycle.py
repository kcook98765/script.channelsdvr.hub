"""Profile-local disposal and validation for the two rebuildable SQLite caches."""
from collections import OrderedDict
from contextlib import ExitStack, closing, contextmanager
import errno
import os
from pathlib import Path
import re
from stat import S_ISDIR, S_ISREG

from .operation_storage import normalize_profile, sqlite3

GUIDE = 'guide-preview-v1.sqlite3'
RECORDINGS = 'recording-search-v1.sqlite3'
SIDECARS = ('-journal', '-wal', '-shm')
RESET_GUIDE = 'hub-guide-reset.pending'
RESET_ALL = 'hub-all-caches-reset.pending'
_LOCKS = {GUIDE: 'hub-guide-cache.lock', RECORDINGS: 'hub-recording-search-cache.lock'}
_FORMAT = {GUIDE: 'hub-guide-format.pending', RECORDINGS: 'hub-recording-search-format.pending'}
_SCOPES = {
    RESET_GUIDE: (GUIDE,),
    RESET_ALL: (GUIDE, RECORDINGS),
    **{marker: (name,) for name, marker in _FORMAT.items()},
}
_VALIDATED = OrderedDict()
_MAGIC = b'SQLite format 3\x00'


class CacheBlocked(Exception):
    """A cache family cannot currently be opened or used to authorize work."""


def _entry(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CacheBlocked()
    return info


def _profile(profile, *, create=False):
    path = Path(normalize_profile(str(profile)))
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path.resolve()
    if not S_ISDIR(info.st_mode):
        raise CacheBlocked()
    return path.parent.resolve() / path.name


def _family(path):
    return (path, *(path.with_name(path.name + suffix) for suffix in SIDECARS))


def _open_file(path, flags):
    previous = _entry(path)
    fd = os.open(str(path), flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0), 0o600)
    try:
        current = _entry(path)
        if (current is None or not os.path.samestat(current, os.fstat(fd))
                or previous is not None and not os.path.samestat(current, previous)):
            raise CacheBlocked()
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def _lock(path, *, shared=False):
    fd = _open_file(path, os.O_RDWR | os.O_CREAT)
    try:
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBRLCK if shared else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except (ImportError, OSError):
            raise CacheBlocked() from None
        yield
    finally:
        os.close(fd)


@contextmanager
def window_lease(profile):
    """Kodi runs scripts in separate interpreters. Only one Hub owns this profile."""
    with ExitStack() as stack:
        try:
            directory = _profile(profile, create=True)
            stack.enter_context(_lock(directory / 'hub-cache-owner.lock'))
        except (OSError, ValueError):
            raise CacheBlocked() from None
        yield directory


@contextmanager
def _directory(path):
    if os.name == 'nt':
        # Windows lacks Python directory descriptors and directory fsync.
        yield None
        return
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0))
    try:
        yield fd
    finally:
        os.close(fd)


def _sync(fd):
    if fd is not None:
        os.fsync(fd)


def _marker(path, directory):
    try:
        fd = _open_file(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    except FileExistsError:
        fd = _open_file(path, os.O_RDONLY)
    try:
        _sync(fd)
        _sync(directory)
    finally:
        os.close(fd)


def mark_reset(profile, marker):
    if marker not in (RESET_GUIDE, RESET_ALL):
        raise ValueError('unknown cache reset')
    try:
        path = _profile(profile, create=True)
        with _directory(path) as directory:
            _marker(path / marker, directory)
    except OSError:
        raise CacheBlocked() from None


def _unlink(path, directory):
    if _entry(path) is None:
        return
    if directory is None:
        path.unlink()
    else:
        os.unlink(path.name, dir_fd=directory)


def _header(path):
    fd = _open_file(path, os.O_RDONLY)
    with os.fdopen(fd, 'rb') as stream:
        return stream.read(100)


def _error_code(error, code, *messages):
    number = getattr(error, 'sqlite_errorcode', None)
    return (number & 255 == code) if number is not None else str(error) in messages


def _exclusive_probe(path, stack):
    # A live SQLite transaction outside this version of Hub is an additional
    # reason to defer disposal. Normal writers are already excluded by _lock.
    if sqlite3 is None or _entry(path) is None or not _header(path).startswith(_MAGIC):
        return
    try:
        db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=.1)))
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN EXCLUSIVE')
        db.execute('PRAGMA user_version').fetchone()
    except sqlite3.Error as error:
        # A damaged file or a hot journal can still be disposed after the
        # Hub lock has drained. Keep every other failure sticky.
        if (not _error_code(error, 11, 'database disk image is malformed')
                and not _error_code(error, 26, 'file is not a database')
                and not (_error_code(error, 8, 'attempt to write a readonly database')
                         and _entry(path.with_name(path.name + '-journal')) is not None)):
            raise CacheBlocked() from None


def _clear(profile, marker, names, directory):
    _marker(profile / marker, directory)
    families = tuple(_family(profile / name) for name in names)
    for family in families:
        for path in family:
            _entry(path)  # Preflight every allowlisted name before unlinking any.
    # Keep this probe separate from filesystem cleanup. Windows cannot unlink
    # an open SQLite file. Hub's external locks still cover the whole reset.
    with ExitStack() as probe:
        for family in families:
            _exclusive_probe(family[0], probe)
    for family in families:
        _VALIDATED.pop(family[0], None)
        for path in family:
            _unlink(path, directory)
    _sync(directory)
    _unlink(profile / marker, directory)
    _sync(directory)


def finish_reset(profile, marker):
    """Resume one exact scope. Keep the marker if any preflight or cleanup fails."""
    names = _SCOPES[marker]
    try:
        path = _profile(profile)
        if _entry(path / marker) is None:
            return
        with ExitStack() as stack:
            directory = stack.enter_context(_directory(path))
            for name in names:
                stack.enter_context(_lock(path / _LOCKS[name]))
            if _entry(path / marker) is not None:
                _clear(path, marker, names, directory)
    except OSError:
        raise CacheBlocked() from None


def resume_resets(profile):
    """Called under the window lease before a new Hub session can submit work."""
    for marker in (RESET_ALL, RESET_GUIDE, *_FORMAT.values()):
        try:
            finish_reset(profile, marker)
        except CacheBlocked:
            continue  # The marker remains. Each affected cache stays blocked.


def _pending(profile, name):
    return any(_entry(profile / marker) is not None for marker, names in _SCOPES.items()
               if name in names and marker != _FORMAT[name])


def definitions(statements):
    """Match SQLite's stored, normalized CREATE declarations, including indexes/triggers."""
    result = {}
    for statement in statements:
        sql = ' '.join(statement.split()).replace(' IF NOT EXISTS ', ' ', 1)
        parts = sql.split()
        name = parts[2].split('(')[0]
        result[name] = sql
    return result


def _signature(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


def _valid(path, tag, required, *, memo):
    header = _header(path)
    if len(header) != 100 or header[:16] != _MAGIC or header[60:64] != tag.to_bytes(4, 'big'):
        return False
    info = _entry(path)
    signature = _signature(info)
    if memo and _VALIDATED.get(path) == signature:
        return True
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.1)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            rows = db.execute("SELECT name,sql FROM sqlite_master WHERE name NOT GLOB 'sqlite_*' LIMIT 64")
            schema = {name: ' '.join(sql.split()) for name, sql in rows if sql is not None}
            if (not required.keys() <= schema.keys() or len(schema) == 64
                    or any(sql != required.get(name) for name, sql in schema.items())):
                return False
            if db.execute('PRAGMA quick_check(1)').fetchone() != ('ok',):
                return False
    except sqlite3.Error as error:
        if (_error_code(error, 11, 'database disk image is malformed')
                or _error_code(error, 26, 'file is not a database')):
            return False
        raise
    _remember(path)
    return True


def _remember(path):
    info = _entry(path)
    if info is not None:
        _VALIDATED[path] = _signature(info)
        if len(_VALIDATED) > 64:
            _VALIDATED.popitem(last=False)


def _inspect(path, tag, required):
    main, journal, wal, shm = (_entry(member) for member in _family(path))
    if main is None:
        return 'invalid' if any((journal, wal, shm)) else 'empty'
    try:
        return 'ready' if _valid(path, tag, required, memo=journal is None and wal is None) else 'invalid'
    except sqlite3.Error as error:
        if journal is not None and wal is None and _error_code(error, 8, 'attempt to write a readonly database'):
            return 'recover'
        raise CacheBlocked() from None


@contextmanager
def access(path, tag, required, *, write=False, recover=None, check=lambda: None):
    """Keep healthy readers concurrent. Disposal and startup recovery are exclusive."""
    if sqlite3 is None or path.name not in _FORMAT:
        raise CacheBlocked()
    marker = _FORMAT[path.name]
    entered = False
    try:
        profile = _profile(path.parent, create=write)
        path = profile / path.name
        if not profile.exists():
            entered = True
            yield False
            return
        lock = profile / _LOCKS[path.name]
        with _lock(lock, shared=True):
            check()
            if _pending(profile, path.name):
                raise CacheBlocked()
            state = 'invalid' if _entry(profile / marker) is not None else _inspect(path, tag, required)
            if state == 'ready' or state == 'empty' and not write:
                entered = True
                yield state == 'ready'
                entered = False
                if write:
                    _remember(path)
                return
        with _lock(lock):
            check()
            if _pending(profile, path.name):
                raise CacheBlocked()
            marked = _entry(profile / marker) is not None
            state = 'invalid' if marked else _inspect(path, tag, required)
            if state == 'recover':
                if recover is None:
                    raise CacheBlocked()
                recover()
                state = _inspect(path, tag, required)
                if state == 'recover':
                    raise CacheBlocked()
            if state == 'invalid':
                with _directory(profile) as directory:
                    _clear(profile, marker, (path.name,), directory)
                state = 'empty'
            if _pending(profile, path.name):
                raise CacheBlocked()
            check()
            entered = True
            yield state == 'ready'
            entered = False
            if write:
                _remember(path)
    except OSError as error:
        # Preserve the existing disk-full signal for storage/refill policy.
        if entered or write and error.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)):
            raise
        raise CacheBlocked() from None
