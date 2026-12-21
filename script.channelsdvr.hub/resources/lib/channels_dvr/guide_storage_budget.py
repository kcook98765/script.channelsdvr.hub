"""Worker-side policy for saved Guide bytes on the Kodi profile filesystem."""
from dataclasses import dataclass
import errno
import shutil
from stat import S_ISREG

from .guide_limits import MIB

SETTING = 'guide_cache_storage'
PRESETS = {'128': 128 * MIB, '512': 512 * MIB, '2048': 2048 * MIB}
FALLBACK = 96 * MIB
AUTO_MAX = 2048 * MIB
STAGING = 16 * MIB
MAX_PAGES = 2**32 - 2
SIDECARS = ('-journal', '-wal', '-shm')
disk_usage = getattr(shutil, 'disk_usage', None)


def storage_mode(value):
    return value if type(value) is str and (value == 'available' or value in PRESETS) else 'auto'


@dataclass(frozen=True)
class Footprint:
    main: int
    allocated: int
    sidecars: int
    wal_files: bool

    @property
    def used(self):
        return self.main + self.sidecars


@dataclass(frozen=True)
class StorageBudget:
    used: int
    target: int
    reason: str = ''


class StoragePaused(ValueError):
    def __init__(self, reason):
        super().__init__('saved Guide storage paused')
        self.reason = reason
        self.retry_headroom = None
        self.retry_free = None


@dataclass(frozen=True)
class StorageHeadroom:
    writable: int
    free_above_reserve: int


def full_error(error, sqlite):
    if isinstance(error, OSError):
        return error.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC))
    # Python 3.8 does not expose sqlite_errorcode on exceptions.
    return (sqlite is not None and isinstance(error, sqlite.Error)
            and (getattr(error, 'sqlite_errorcode', 0) & 255 == 13
                 or str(error) == 'database or disk is full'))


def footprint(path):
    """Only stat the cache family. Reject symlinks, special files and hardlinks."""
    if path.parent.is_symlink():
        raise ValueError('guide cache unavailable')
    sizes = []
    allocated = 0
    wal_files = False
    for suffix in ('', *SIDECARS):
        entry = path.with_name(path.name + suffix)
        try:
            info = entry.lstat()
        except FileNotFoundError:
            sizes.append(0)
            continue
        if not S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('guide cache unavailable')
        sizes.append(info.st_size)
        if not suffix:
            allocated = min(info.st_size, getattr(info, 'st_blocks', 0) * 512)
        elif suffix in ('-wal', '-shm'):
            wal_files = True
    return Footprint(sizes[0], allocated, sum(sizes[1:]), wal_files)


def profile_space(profile, *, allow_parent=False):
    """A missing addon_data directory may use its nearest existing parent.

    The writer probes the actual directory again after creation and locking.
    """
    if disk_usage is None:
        return None
    try:
        for directory in (profile, *profile.parents) if allow_parent else (profile,):
            try:
                usage = disk_usage(directory)
            except FileNotFoundError:
                continue
            if 0 <= usage.free <= usage.total and usage.total > 0:
                return usage.total, usage.free
            break
    except (OSError, NotImplementedError):
        pass
    return None


def disk_reserve(total):
    return max(256 * MIB, min(total // 20, 4 * 1024 * MIB))


def storage_budget(mode, files, space, *, page_size=4096, journal_overhead=0, journal_header=0):
    """Compute a sustainable steady target before page rounding.

    journal_overhead is the adapter's worst-case extra bytes per main page.
    Existing allocated main bytes have already been charged to filesystem free space.
    """
    mode = storage_mode(mode)
    requested = PRESETS.get(mode, FALLBACK)
    if space is None:
        return StorageBudget(files.used, min(requested, FALLBACK), 'unknown')
    total, free = space
    reserve = disk_reserve(total)
    room = max(0, free + files.allocated - reserve - STAGING - journal_header)
    physical = room * page_size // (page_size + journal_overhead)
    if mode == 'auto':
        # 32 MiB steps keep ordinary filesystem fluctuations from moving Auto
        # continuously. Physical pressure always overrides the requested size.
        step = 32 * MIB
        requested = min(AUTO_MAX, max(FALLBACK, room // (8 * step) * step))
    elif mode == 'available':
        requested = physical
    target = min(requested, physical, MAX_PAGES * page_size) // page_size * page_size
    reason = ''
    if free <= reserve + STAGING + journal_header or target < page_size:
        reason = 'low'
    elif files.used >= target:
        reason = 'low' if physical <= requested else 'target'
    return StorageBudget(files.used, target, reason)
