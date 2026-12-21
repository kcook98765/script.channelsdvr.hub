"""Incremental 14-day preview storage. Never grants DVR action authority."""
from contextlib import closing, contextmanager
import errno
from hashlib import sha256
from itertools import islice
from pathlib import Path
import json
from unicodedata import normalize

from .artwork import event_key
from .artwork_refs import cache_poster_reference
from .guide_limits import COMPACT_SLOTS, DAY_BATCH as BLOCK, DAY_SECONDS, SLOT
from . import guide_programme_store as programmes
from . import guide_storage_budget as storage
from .operation_storage import normalize_profile, sqlite3

DEFAULT_DAYS = 3
MAX_DAYS = 14
HORIZON = MAX_DAYS * DAY_SECONDS


def guide_days(value):
    if isinstance(value,str) and value in {str(i) for i in range(2, MAX_DAYS+1)}:
        return int(value)
    return value if type(value) is int and 2 <= value <= MAX_DAYS else DEFAULT_DAYS


def browse_until(now, days):
    return now - now % SLOT + guide_days(days) * DAY_SECONDS
MAX_ROWS = 8_000
MAX_SLOT_ROWS = 2 * MAX_ROWS
MAX_SLOT_PAGE_ROWS = COMPACT_SLOTS * MAX_ROWS
MAX_VIEWPORT_KEYS = 96
MAX_DELIVERY_BYTES = 512 * 1024
# A DELETE journal can retain one copy of every original page. Budget eight
# bytes per page record and a header plus alignment at every spill, using
# SQLite's maximum pager sector size without assuming the host VFS defaults.
_JOURNAL_HEADER = 2 * 65536
SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks(
 start INTEGER PRIMARY KEY, observed INTEGER NOT NULL, scope TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS airings(
 block INTEGER NOT NULL REFERENCES blocks(start) ON DELETE CASCADE,
 source TEXT NOT NULL, channel TEXT NOT NULL, program TEXT NOT NULL,
 start INTEGER NOT NULL, stop INTEGER NOT NULL,
 title TEXT NOT NULL, synopsis TEXT NOT NULL, search_key TEXT NOT NULL,
 feed_position INTEGER,
 PRIMARY KEY(block,source,channel,program,start)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS guide_delivery(
 block INTEGER NOT NULL REFERENCES blocks(start) ON DELETE CASCADE,
 start INTEGER NOT NULL, stop INTEGER NOT NULL, rows TEXT NOT NULL,
 PRIMARY KEY(block,start)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS airing_art(
 block INTEGER NOT NULL,
 source TEXT NOT NULL, channel TEXT NOT NULL, program TEXT NOT NULL,
 start INTEGER NOT NULL, poster TEXT NOT NULL,
 PRIMARY KEY(block,source,channel,program,start),
 FOREIGN KEY(block,source,channel,program,start)
   REFERENCES airings(block,source,channel,program,start) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS guide_airings_window
 ON airings(source,channel,start,stop,block);
"""

# Additive storage for exact slots only. Older readers see the bounded base
# rows without delivery proof. Deleting their parent block removes both parts.
_EXTRA_ROWS = """CREATE TABLE IF NOT EXISTS guide_slot_extra (
 block INTEGER NOT NULL REFERENCES blocks(start) ON DELETE CASCADE,
 source TEXT NOT NULL, channel TEXT NOT NULL, program TEXT NOT NULL,
 start INTEGER NOT NULL, stop INTEGER NOT NULL, title TEXT NOT NULL,
 synopsis TEXT NOT NULL, search_key TEXT NOT NULL, feed_position INTEGER NOT NULL,
 poster TEXT NOT NULL, PRIMARY KEY(block,source,channel,program,start)
) WITHOUT ROWID"""
_EXTRA_DELIVERY = """CREATE TABLE IF NOT EXISTS guide_slot_delivery (
 block INTEGER NOT NULL REFERENCES blocks(start) ON DELETE CASCADE,
 start INTEGER NOT NULL, stop INTEGER NOT NULL, rows TEXT NOT NULL,
 PRIMARY KEY(block,start)
) WITHOUT ROWID"""


def _has_extra(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='guide_slot_extra'").fetchone()


def _fold(value):
    return normalize('NFC', ' '.join(value.split()).casefold())


def cache_scope(config, status, channel_keys):
    build = status.get('version')
    if status.get('identity_verified') is not True or not isinstance(build, str) or not build:
        raise ValueError('unverified guide identity')
    identities = sorted({(x.source_id, x.channel_id) for x in channel_keys})
    # Existing station-filtered blocks must miss and be refreshed under this policy.
    parts = (config.origin, config.namespace, build, identities, 'station-independent-display')
    return sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()


def cache_window(now, days=MAX_DAYS):
    if type(now) is not int or now < 0:
        raise ValueError('invalid guide clock')
    start = now - now % BLOCK
    cap = browse_until(now, days)
    return start, cap + (-cap % BLOCK)


def _scope(scope):
    if type(scope) is not str or len(scope) != 64 or any(x not in '0123456789abcdef' for x in scope):
        raise ValueError('invalid cache scope')


def _has_feed_position(db):
    return any(row[1] == 'feed_position' for row in db.execute('PRAGMA table_info(airings)'))


_PAGE_BOUNDS = ' WHERE a.block=? AND a.start<? AND a.stop>?'


def _page_count(db, table, filters, params):
    return db.execute('SELECT count(*) FROM (SELECT 1 FROM ' + table + ' AS a' +
                      filters + ' LIMIT ?)', (*params, MAX_ROWS + 1)).fetchone()[0]


class GuideDiskCache:
    """Worker-only. One short transaction per complete, verified block."""
    def __init__(self, profile, days=MAX_DAYS, *, storage_mode='auto'):
        self.days = guide_days(days)
        self.path = Path(normalize_profile(profile)) / 'guide-preview-v1.sqlite3'
        self.storage_mode = storage.storage_mode(storage_mode)

    def _page_info(self, files):
        if files.main:
            # SQLite header page size, available before a write-capable open.
            with self.path.open('rb') as stream:
                header = stream.read(20)
            if header[:16] != b'SQLite format 3\x00' or len(header) != 20:
                raise ValueError('guide cache unavailable')
            size = int.from_bytes(header[16:18], 'big')
            if size == 1:
                size = 65536
            if size >= 512 and size & (size - 1) == 0:
                return size, header[18:20] != b'\x01\x01'
            raise ValueError('guide cache unavailable')
        return 4096, False

    def _budget(self, files, size, unsupported_format=False, *, allow_parent=False):
        return self._space_budget(files, size, unsupported_format, allow_parent=allow_parent)[0]

    def _space_budget(self, files, size, unsupported_format=False, *, allow_parent=False):
        # Also allow a copy of the main pages being rewritten on a CoW volume.
        space = storage.profile_space(self.path.parent, allow_parent=allow_parent)
        budget = storage.storage_budget(self.storage_mode, files, space,
                                        page_size=size, journal_overhead=2 * size + 8 + _JOURNAL_HEADER,
                                        journal_header=_JOURNAL_HEADER)
        if sqlite3 is None or files.wal_files or unsupported_format:
            budget = storage.StorageBudget(budget.used, budget.target, 'unavailable')
        return budget, space

    @staticmethod
    def _headroom(budget, space, size, pages, reusable):
        total, free = space
        return storage.StorageHeadroom(budget.target - (pages - reusable) * size,
                                       free - storage.disk_reserve(total) - storage.STAGING - _JOURNAL_HEADER)

    def retry_headroom(self):
        """Read committed reusable space without opening a writer or a hot journal."""
        files = storage.footprint(self.path)
        journal = self.path.with_name(self.path.name + '-journal')
        if files.wal_files:
            return None
        size, unsupported = self._page_info(files)
        with self._open() as db:
            pages = db.execute('PRAGMA main.page_count').fetchone()[0] if db is not None else 0
            reusable = db.execute('PRAGMA main.freelist_count').fetchone()[0] if db is not None else 0
            if pages * size != files.main or storage.footprint(self.path) != files or journal.exists():
                return None
            budget, space = self._space_budget(files, size, unsupported, allow_parent=not files.main)
            if budget.reason:
                return None
            return self._headroom(budget, space, size, pages, reusable)

    def storage_status(self, reason=''):
        files = storage.footprint(self.path)
        budget = self._budget(files, *self._page_info(files), allow_parent=not files.main)
        if reason:
            return storage.StorageBudget(budget.used, budget.target, reason)
        return budget

    def require_storage(self):
        budget = self.storage_status()
        if budget.reason:
            raise storage.StoragePaused(budget.reason)
        return budget

    def interrupted_write(self, error):
        """Identify a cold read blocked by a DELETE journal awaiting recovery."""
        if sqlite3 is None or not isinstance(error, sqlite3.OperationalError):
            return False
        code = getattr(error, 'sqlite_errorcode', None)
        readonly = (str(error) == 'attempt to write a readonly database' if code is None
                    else code == getattr(sqlite3, 'SQLITE_READONLY_ROLLBACK', 776))
        return readonly and self.path.with_name(self.path.name + '-journal').is_file()

    @contextmanager
    def _open(self, write=False, *, observe_capacity=False):
        p = self.path
        if sqlite3 is None:
            raise ValueError('guide cache unavailable')
        files = storage.footprint(p)
        if write:
            with self._write(files, observe_capacity=observe_capacity) as db:
                yield db
            return
        if not files.main:
            yield None
            return
        with self._connect('ro') as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            yield db

    @contextmanager
    def _connect(self, mode):
        uri = self.path.as_uri() + '?mode=' + mode
        with closing(sqlite3.connect(uri, uri=True, timeout=.1)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA foreign_keys=ON')
            yield db

    @contextmanager
    def _write(self, files, *, observe_capacity=False):
        budget = space = None
        headroom = None
        retry_free = None
        try:
            budget, space = self._space_budget(files, *self._page_info(files), allow_parent=not files.main)
            if budget.reason:
                raise storage.StoragePaused(budget.reason)
            p = self.path
            p.parent.mkdir(parents=True, exist_ok=True)
            files = storage.footprint(p)
            budget, space = self._space_budget(files, *self._page_info(files))
            if budget.reason:
                raise storage.StoragePaused(budget.reason)
            with self._connect('rwc') as db, db:
                # Do not configure or checkpoint a legacy WAL from this writer.
                if db.execute('PRAGMA main.journal_mode').fetchone()[0] != 'delete':
                    raise storage.StoragePaused('unavailable')
                db.execute('PRAGMA main.synchronous=FULL')
                db.execute('BEGIN IMMEDIATE')
                size = db.execute('PRAGMA main.page_size').fetchone()[0]
                pages = db.execute('PRAGMA main.page_count').fetchone()[0]
                locked_files = storage.footprint(p)
                budget, space = self._space_budget(locked_files, size)
                if observe_capacity and space is not None:
                    reusable = db.execute('PRAGMA main.freelist_count').fetchone()[0]
                    headroom = self._headroom(budget, space, size, pages, reusable)
                if budget.reason or pages * size >= budget.target:
                    raise storage.StoragePaused(budget.reason or 'target')
                # SQLite clamps max_page_count to at least the current page_count.
                # Reject an over-target writer before setting it. Read opens have no cap.
                limit = db.execute('PRAGMA main.max_page_count=%d' % (budget.target // size)).fetchone()[0]
                if limit <= pages:
                    raise storage.StoragePaused('target')
                # A normal legacy DB already has the window index. Avoid an
                # unbudgeted rebuild of an existing database inside schema setup.
                if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='airings'").fetchone()
                        and not db.execute("SELECT 1 FROM sqlite_master WHERE type='index' "
                                           "AND name='guide_airings_window'").fetchone()
                        and db.execute('SELECT 1 FROM airings LIMIT 1').fetchone()):
                    raise storage.StoragePaused('unavailable')
                for statement in SCHEMA.strip().rstrip(';').split(';'):
                    db.execute(statement)
                yield db
                # The OS can consume space while the worker prepares or writes.
                # Check again before SQLite flushes the remaining dirty pages.
                space = storage.profile_space(p.parent)
                if space is None:
                    raise storage.StoragePaused('unknown')
                total, free = space
                pending = db.execute('PRAGMA main.page_count').fetchone()[0] * size
                if free <= storage.disk_reserve(total) + storage.STAGING + _JOURNAL_HEADER + pending:
                    if headroom is not None:
                        # A rollback can itself restore the pre-write free
                        # bytes by removing the journal. That is not recovery.
                        retry_free = max(pending + 1, headroom.free_above_reserve + size)
                    raise storage.StoragePaused('low')
        except Exception as exc:
            full = storage.full_error(exc, sqlite3)
            failure = storage.StoragePaused('full') if full else exc
            if (observe_capacity and budget is not None and isinstance(failure, storage.StoragePaused)
                    and failure.reason in ('full', 'low', 'target')):
                if headroom is None and space is not None and not full:
                    # A guard can reject before the lock. Preserve its actual
                    # threshold so a later writable probe can lift the pause.
                    headroom = self._headroom(budget, space, 1, files.main, 0)
                elif headroom is None and space is not None:
                    # Before locking, existing freelist space is unknown. Do
                    # not treat it as a later improvement in usable pages.
                    headroom = self._headroom(budget, space, 1, 0, 0)
                if headroom is not None and full and isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                    # Filesystem ENOSPC can clear even when a preset fixes the
                    # SQLite ceiling. Ordinary free-space drift is insufficient.
                    retry_free = headroom.free_above_reserve + storage.STAGING
                failure.retry_headroom = headroom
                failure.retry_free = retry_free
            if full:
                raise failure from None
            raise

    def prune_expired(self, now, check=lambda: None):
        """Retire expired rows even if the next provider refresh fails."""
        first, last = cache_window(now,self.days)
        check()
        # Nothing to prune must not create an empty cache on cold launch.
        with self._open() as db:
            if db is None or not (db.execute('SELECT 1 FROM blocks WHERE start>=0 AND (start<? OR start>=?) LIMIT 1',(first,last)).fetchone()
                    or db.execute('SELECT 1 FROM airings WHERE block=? AND stop<=? LIMIT 1',(first,now)).fetchone()):
                return
        with self._open(write=True) as db:
            check()
            db.execute('DELETE FROM blocks WHERE start>=0 AND (start<? OR start>=?)',(first,last))
            db.execute('DELETE FROM airings WHERE block=? AND stop<=?',(first,now))
            check()

    def next_block(self, scope, now, interval=DAY_SECONDS, *, preferred=None):
        """Near-term holes first; then the oldest observation due for refresh."""
        _scope(scope)
        first, last = cache_window(now,self.days)
        with self._open() as db:
            have = {} if db is None else dict(db.execute(
                'SELECT start,observed FROM blocks WHERE scope=? AND start>=? AND start<?',
                (scope, first, last)))
        if preferred is not None:
            if type(preferred) is not int or not first <= preferred < last or preferred%BLOCK:
                return None
            return preferred if not have.get(preferred) or have[preferred] < now-2*DAY_SECONDS else None
        for b in range(first, last, BLOCK):
            if b not in have:
                return b
        stale = [i for i, when in have.items() if interval and when + interval <= now]
        return min(stale, key=lambda i:(have[i],i)) if stale else None

    def publish_block(self, scope, block, events, now, check=lambda: None, *, art=None, delivery=()):
        """Incomplete input, cancellation and a stale writer leave old data intact."""
        _scope(scope)
        first, last = cache_window(now,self.days)
        if type(block) is not int or block % BLOCK or not first <= block < last:
            raise ValueError('out-of-window guide block')
        encoded = self.encode_rows(block, block + BLOCK, events, now, check, art=art, delivery=delivery)
        with self._open(write=True) as db:
            latest = db.execute('SELECT max(observed) FROM blocks WHERE start>=0').fetchone()[0]
            if latest is not None and latest > now:
                raise ValueError('older guide producer')
            db.execute('DELETE FROM blocks WHERE start>=0 AND (scope<>? OR start<? OR start>=?)', (scope, first, last))
            self.store_rows(db, block, scope, now, encoded)
            check()

    @staticmethod
    def encode_rows(start, stop, events, now, check, *, art=None, delivery=(), revisions=False):
        """Prepare bounded normalized records before opening the write transaction."""
        rows = {}
        posters = {}
        observations = []
        remaining = MAX_DELIVERY_BYTES
        for window in delivery:
            check()
            if not start <= window.start < window.end <= stop:
                raise ValueError('guide delivery outside block')
            keys = sorted((key.source_id, key.channel_id, key in window.delivered, key in window.suppressed)
                          for key in window.delivered | window.suppressed)
            encoded = json.dumps(keys, separators=(',', ':'))
            if len(encoded) <= remaining:
                remaining -= len(encoded)
                observations.append((window.start, window.end, encoded))
        for i,e in enumerate(events):
            if i >= MAX_ROWS:
                raise ValueError('guide block exceeded row budget')
            if i % 128 == 0:
                check()
            end = e.end if e.end is not None else e.start + SLOT
            if e.start >= stop or end <= start:
                raise ValueError('guide row outside block')
            if end <= now:
                continue
            key = (e.channel.source_id, e.channel.channel_id, e.id, e.start)
            description = e.description[:3000]
            data = (*key, end, e.title, description, _fold(e.title+' '+description))
            ref = cache_poster_reference(art.references.get(event_key(e))) if art else ''
            if revisions:
                data += (programmes.details(e),)
            if key in rows and (rows[key] != data or
                                (revisions and posters.get(key, ('',))[-1] != ref)):
                raise ValueError('conflicting guide row')
            rows.setdefault(key, data)
            if ref:
                posters[key] = (*key, ref)
        check()
        return rows, posters, observations

    @staticmethod
    def store_rows(db, block, scope, now, encoded):
        rows, posters, observations = encoded
        if rows and block < 0:
            writer = GuideDiskCache._programme_slot(db, block, scope, now)
            writer.insert_rows(0, GuideDiskCache._programme_rows(rows, posters))
        else:
            if not _has_feed_position(db):
                db.execute('ALTER TABLE airings ADD COLUMN feed_position INTEGER')
            db.execute('DELETE FROM blocks WHERE start=?', (block,))
            db.execute('INSERT INTO blocks VALUES (?,?,?)', (block, now, scope))
            db.executemany('INSERT INTO airings VALUES (?,?,?,?,?,?,?,?,?,?)',
                           ((block, *row[:8], index) for index, row in enumerate(rows.values())))
            db.executemany('INSERT INTO airing_art VALUES (?,?,?,?,?,?)',
                           ((block, *row) for row in posters.values()))
        db.executemany('INSERT INTO guide_delivery VALUES (?,?,?,?)', ((block, *row) for row in observations))

    @staticmethod
    def _programme_slot(db, block, scope, now):
        programmes.initialize(db)
        db.execute('DELETE FROM blocks WHERE start=?', (block,))
        db.execute('INSERT INTO blocks VALUES (?,?,?)', (block, -1-now, scope))
        return programmes.SlotWriter(db, block, scope)

    @staticmethod
    def _programme_rows(rows, posters, offset=0):
        for position, (key, row) in enumerate(rows.items(), offset):
            yield (*row[:8], position, posters.get(key, ('',))[-1], row[8] if len(row) > 8 else '')

    @staticmethod
    def slot_channels(db, segment):
        if programmes.tagged(db, segment):
            yield from db.execute('SELECT DISTINCT source,channel FROM ' + programmes.ROWS +
                                  ' WHERE block=?', (segment,))
            return
        yield from db.execute('SELECT DISTINCT source,channel FROM airings WHERE block=?', (segment,))
        if _has_extra(db):
            yield from db.execute('SELECT DISTINCT source,channel FROM guide_slot_extra WHERE block=?',
                                  (segment,))

    @staticmethod
    def slot_has_active_rows(db, segment, now):
        if programmes.tagged(db, segment):
            tables = (programmes.ROWS,)
        else:
            tables = ('airings', 'guide_slot_extra') if _has_extra(db) else ('airings',)
        return any(db.execute('SELECT 1 FROM ' + table + ' WHERE block=? AND stop>? LIMIT 1',
                              (segment, now)).fetchone() for table in tables)

    def store_expanded_slot(self, db, block, scope, now, encoded, extra, start, check, art):
        """Write the overflow and its proof within the base slot transaction."""
        rows, posters, observations = encoded
        if block >= 0 or len(rows) > MAX_ROWS:
            raise ValueError('invalid expanded Guide slot')
        extra = iter(extra)
        batch = tuple(islice(extra, 256))
        db.execute(_EXTRA_DELIVERY)
        writer = self._programme_slot(db, block, scope, now)
        writer.insert_rows(0, self._programme_rows(rows, posters))
        written = 0
        while batch:
            if written + len(batch) > MAX_ROWS:
                raise ValueError('Guide slot overflow exceeded row budget')
            items, extra_posters, _ = self.encode_rows(start, start + SLOT, batch, now, check, art=art,
                                                        revisions=True)
            if any(key in rows for key in items):
                raise ValueError('duplicate Guide slot row')
            writer.insert_rows(1, self._programme_rows(items, extra_posters, written))
            written += len(batch)
            batch = tuple(islice(extra, min(256, MAX_ROWS - written + 1)))
        db.executemany('INSERT INTO guide_slot_delivery VALUES (?,?,?,?)',
                       ((block, *row) for row in observations))
        check()

    def transcode_slot(self, scope, start, now, check=lambda: None, *, restore_flat=False):
        """Convert one saved exact slot, preserving its observation and receipts.

        Explicit worker maintenance only. The same write budget applies in
        both directions. Closing or cancelling rolls back the complete slot.
        """
        from .guide_fill_store import saved_slots

        _scope(scope)
        first = now-now%SLOT
        if type(start) is not int or start % SLOT or not first <= start < browse_until(now, self.days):
            raise ValueError('out-of-window Guide slot')
        check()
        with self._open() as db:
            saved = () if db is None else saved_slots(db, scope, start, start+SLOT, now)
            if not saved or programmes.tagged(db, saved[0][1]) != restore_flat:
                return False
        with self._open(write=True) as db:
            check()
            if saved_slots(db, scope, start, start+SLOT, now) != saved:
                return False
            block = saved[0][1]
            if programmes.tagged(db, block) != restore_flat:
                return False
            observed = db.execute('SELECT observed FROM blocks WHERE start=?', (block,)).fetchone()[0]
            if restore_flat:
                self._restore_flat_slot(db, block, check)
            elif not self._normalize_flat_slot(db, block, scope, check):
                return False
            db.execute('UPDATE blocks SET observed=? WHERE start=?', (-1-observed, block))
            check()
        return True

    @staticmethod
    def _normalize_flat_slot(db, block, scope, check):
        columns = 'a.source,a.channel,a.program,a.start,a.stop,a.title,a.synopsis,a.search_key'
        art_join = (' LEFT JOIN airing_art AS i ON i.block=a.block AND i.source=a.source '
                    ' AND i.channel=a.channel AND i.program=a.program AND i.start=a.start')
        position = 'a.feed_position' if _has_feed_position(db) else 'NULL'
        base = 'SELECT ' + columns + ',' + position + ",coalesce(i.poster,''),'' FROM airings AS a" + art_join
        extra = "SELECT " + columns + ",a.feed_position,a.poster,'' FROM guide_slot_extra AS a"
        writer = None
        for part, (table, select) in enumerate((('airings', base), ('guide_slot_extra', extra))):
            if part and not _has_extra(db):
                break
            rows = db.execute(select + ' WHERE a.block=? LIMIT ?', (block, MAX_ROWS + 1)).fetchall()
            if len(rows) > MAX_ROWS:
                raise ValueError('cached slot part exceeded row budget')
            if not rows:
                continue
            check()
            if writer is None:
                programmes.initialize(db)
                writer = programmes.SlotWriter(db, block, scope)
            db.execute('DELETE FROM ' + table + ' WHERE block=?', (block,))
            writer.insert_rows(part, rows)
        return writer is not None

    @staticmethod
    def _restore_flat_slot(db, block, check):
        if not _has_feed_position(db):
            db.execute('ALTER TABLE airings ADD COLUMN feed_position INTEGER')
        for part in (0, 1):
            rows = db.execute('SELECT a.source,a.channel,a.program,a.start,a.stop,p.title,p.synopsis,'
                              'p.search_key,a.feed_position,p.poster FROM ' + programmes.ROWS
                              + ' AS a' + programmes.JOIN + ' WHERE a.block=? AND a.part=? LIMIT ?',
                              (block, part, MAX_ROWS + 1)).fetchall()
            if len(rows) > MAX_ROWS:
                raise ValueError('cached slot part exceeded row budget')
            if not rows:
                continue
            check()
            db.execute('DELETE FROM ' + programmes.ROWS + ' WHERE block=? AND part=?', (block, part))
            if part:
                db.execute(_EXTRA_ROWS)
                db.executemany('INSERT INTO guide_slot_extra VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                               ((block, *row) for row in rows))
            else:
                db.executemany('INSERT INTO airings VALUES (?,?,?,?,?,?,?,?,?,?)',
                               ((block, *row[:-1]) for row in rows))
                db.executemany('INSERT INTO airing_art VALUES (?,?,?,?,?,?)',
                               ((block, *row[:4], row[-1]) for row in rows if row[-1]))

    def coverage(self, scope, now):
        _scope(scope)
        first,last=cache_window(now,self.days)
        with self._open() as db:
            return () if db is None else tuple(row[0] for row in db.execute(
                'SELECT start FROM blocks WHERE scope=? AND start>=? AND start<? ORDER BY start',
                (scope,first,last)))

    def window(self, scope, start, end, channel_keys):
        """Only covered intervals; None is a cache miss and not an empty Guide."""
        _scope(scope)
        if (type(start) is not int or type(end) is not int or start < 0 or not 0 < end-start <= BLOCK
                or not 1 <= len(channel_keys) <= 24):
            raise ValueError('invalid cache viewport')
        out = {}
        with self._open() as db:
            if db is None:
                return None
            for b in range(start-start%BLOCK,end,BLOCK):
                if not db.execute('SELECT 1 FROM blocks WHERE start=? AND scope=?',(b,scope)).fetchone():
                    return None
                for source,channel in channel_keys:
                    for row in db.execute(
                        'SELECT source,channel,program,start,stop,title,synopsis FROM airings '
                        'WHERE source=? AND channel=? AND block=? AND start<? AND stop>? '
                        'ORDER BY start,program LIMIT 3001',(source,channel,b,end,start)):
                        out[row[:4]]=row
                        if len(out)>3000:
                            raise ValueError('guide viewport exceeded row budget')
        return tuple(sorted(out.values(), key=lambda row:(row[:2],row[3],row[2])))

    def page(self, scope, start, end, now, check=lambda: None, *, include_art=False, delivery=None,
             fill_slots=False, complete_slot=False, page_end=None, revision_facts=None, viewport_keys=None):
        """Load two adjacent legacy blocks or four exact fill slots at most."""
        _scope(scope)
        selection = ''
        match = ''
        parameters = ()
        if viewport_keys is not None:
            if len(viewport_keys) > MAX_VIEWPORT_KEYS:
                raise ValueError('guide viewport exceeded key budget')
            if viewport_keys:
                placeholders = ','.join(['(?,?)'] * len(viewport_keys))
                selection = 'WITH viewport(source,channel) AS (VALUES ' + placeholders + ') '
                # Make the small exact-key set the outer loop, including for
                # WITHOUT ROWID overflow tables with only their primary index.
                match = 'viewport AS v CROSS JOIN '
                parameters = tuple(value for key in viewport_keys for value in key)
        first,last=cache_window(now,self.days)
        if type(start) is not int or type(end) is not int or not first <= start < end <= last:
            return None
        end=min(end,browse_until(now,self.days))
        if start >= end:
            return None
        if end-start > BLOCK:
            raise ValueError('guide page too wide')
        if fill_slots and (start % SLOT or end-start > COMPACT_SLOTS*SLOT):
            raise ValueError('invalid half-hour page')
        if complete_slot and (start % SLOT or end-start != SLOT or fill_slots):
            raise ValueError('invalid complete half-hour page')
        out={}
        conflicting = {}
        revisions = {}
        programme_facts = {} if revision_facts is not None else None
        observations = []
        row_count = 0
        budget_rows = 0
        uncounted = []
        visible_end = end
        with self._open() as db:
            if db is None:
                return None
            # Existing cache files remain usable until a normal refresh adds the table.
            has_art = include_art and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='airing_art'").fetchone()
            base_fields = 'a.source,a.channel,a.program,a.start,a.stop,a.title,a.synopsis'
            fields = base_fields
            order = ('a.feed_position, ' if _has_feed_position(db) else '') + 'a.source,a.channel,a.program,a.start'
            extra_order = 'a.feed_position, a.source,a.channel,a.program,a.start'
            has_extra = (fill_slots or complete_slot) and _has_extra(db)
            has_delivery = delivery is not None and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='guide_delivery'").fetchone()
            join = ''
            if has_art:
                fields += ',substr(i.poster,1,513)'
                join = (' LEFT JOIN airing_art AS i ON i.block=a.block AND i.source=a.source'
                        ' AND i.channel=a.channel AND i.program=a.program AND i.start=a.start')
            if complete_slot:
                from .guide_fill_store import saved_slots
                exact = saved_slots(db, scope, start, end, now, complete_only=True)
                ids = (start-start%BLOCK, *(segment for _, segment in exact))
                segments = tuple((start, row[0]) for row in db.execute(
                    'SELECT start FROM blocks AS b WHERE start IN (?,?) AND scope=? AND '
                    + programmes.OBSERVED + ' BETWEEN ? AND ? ORDER BY ' + programmes.OBSERVED
                    + ' DESC, start LIMIT 1',
                    (ids[0], ids[-1], scope, max(0, now-2*DAY_SECONDS), now)))
                if not segments:
                    return None
            elif fill_slots:
                from .guide_fill_store import saved_slots
                segments = saved_slots(db, scope, start, end, now)
                if not segments:
                    return None
            else:
                segments = ((b, b) for b in range(start-start%BLOCK,end,BLOCK))
            for slot, b in segments:
                check()
                if not (fill_slots or complete_slot) and not db.execute(
                        'SELECT 1 FROM blocks WHERE start=? AND scope=? AND observed BETWEEN ? AND ?',
                        (b,scope,max(0,now-2*DAY_SECONDS),now)).fetchone():
                    return None
                bounds = (b, end, start)
                where = _PAGE_BOUNDS
                normalized = (fill_slots or complete_slot) and programmes.tagged(db, b)
                if normalized:
                    expanded = db.execute('SELECT 1 FROM ' + programmes.ROWS +
                                          ' WHERE block=? AND part=1 LIMIT 1', (b,)).fetchone()
                    columns = 'a.source,a.channel,a.program,a.start,a.stop,p.title,p.synopsis'
                    if include_art:
                        columns += ",CASE a.part WHEN 0 THEN nullif(substr(p.poster,1,513),'') "
                        columns += "ELSE substr(p.poster,1,513) END"
                    # Retain the existing archive DTO. The private revision is
                    # used only to detect disagreement between exact observations.
                    columns += ",CASE WHEN p.details<>'' THEN p.id END"
                    if revision_facts is not None:
                        columns += ",nullif(p.details,''),p.poster"
                    parts = [(programmes.ROWS, columns, programmes.JOIN, extra_order, where + ' AND a.part=?',
                              (*bounds, part)) for part in range(2 if expanded else 1)]
                else:
                    expanded = has_extra and b < 0 and db.execute(
                        'SELECT 1 FROM guide_slot_extra WHERE block=? LIMIT 1', (b,)).fetchone()
                    if include_art and not has_art:
                        fields = base_fields + ",''"
                    unknown = ',NULL' if revision_facts is None else ',NULL,NULL,NULL'
                    parts = [('airings', fields + unknown, join, order, where, bounds)]
                    if expanded:
                        extra_fields = base_fields + (',substr(a.poster,1,513)' if include_art else '')
                        parts.append(('guide_slot_extra', extra_fields + unknown, '', extra_order, where, bounds))
                if fill_slots and viewport_keys is not None:
                    # Keep the same time horizon at every vertical offset.
                    # Count the full slot only when the stored part ceilings
                    # alone can't prove the entire prefix is within budget.
                    uncounted.extend((table, filters, params) for table, _, _, _, filters, params in parts)
                    if budget_rows + len(uncounted) * MAX_ROWS > MAX_SLOT_PAGE_ROWS:
                        for table, filters, params in uncounted:
                            check()
                            budget_rows += _page_count(db, table, filters, params)
                        uncounted.clear()
                        if budget_rows > MAX_SLOT_PAGE_ROWS:
                            if page_end is None:
                                raise ValueError('cached page exceeded row budget')
                            visible_end = slot
                            break
                elif fill_slots and row_count + len(parts) * MAX_ROWS > MAX_SLOT_PAGE_ROWS:
                    remaining = sum(_page_count(db, table, filters, params)
                                    for table, _, _, _, filters, params in parts)
                    if row_count + remaining > MAX_SLOT_PAGE_ROWS:
                        if page_end is None:
                            raise ValueError('cached page exceeded row budget')
                        visible_end = slot
                        break
                for table, columns, art_join, ordering, filters, params in parts if viewport_keys != () else ():
                    # Seek the exact keys within the current segment and part.
                    index = ' INDEXED BY sqlite_autoindex_' + table + '_1' if match else ''
                    exact = ' AND a.source=v.source AND a.channel=v.channel' if match else ''
                    rows = db.execute(selection + 'SELECT ' + columns + ' FROM ' + match + table +
                                      ' AS a' + index + art_join + filters + exact + ' ORDER BY ' +
                                      ordering + ' LIMIT ?', (*parameters, *params, MAX_ROWS + 1))
                    for i, item in enumerate(rows):
                        if revision_facts is not None:
                            row = item[:-3]
                            revision, details, poster = item[-3:]
                        else:
                            row, revision = item[:-1], item[-1]
                        if i % 128 == 0:
                            check()
                        if i >= MAX_ROWS:
                            raise ValueError('cached page part exceeded row budget')
                        row_count += 1
                        key = row[:4]
                        if fill_slots:
                            if key in conflicting:
                                conflicting[key] = max(conflicting[key], row[4])
                                continue
                            previous = out.get(key)
                            old_revision = revisions.get(key)
                            if previous is not None and (previous[4:7] != row[4:7] or
                                    (old_revision is not None and revision is not None and old_revision != revision)):
                                conflicting[key] = max(previous[4], row[4])
                                del out[key]
                                continue
                            if revision is not None:
                                revisions[key] = revision
                        out[key] = row
                        if revision_facts is not None and details is not None:
                            programme_facts[key] = details, poster
                if has_delivery:
                    ledger = 'guide_slot_delivery' if expanded else 'guide_delivery'
                    observations.extend(db.execute('SELECT start,stop,rows FROM ' + ledger + ' '
                                                   'WHERE block=? AND start<? AND stop>? AND length(rows)<=? '
                                                   'ORDER BY start LIMIT ?',
                                                   (b,end,start,MAX_DELIVERY_BYTES,BLOCK // SLOT)))
        check()
        if delivery is not None:
            for begin, end, encoded in observations:
                check()
                try:
                    keys = json.loads(encoded)
                except (ValueError, RecursionError, TypeError):
                    continue
                if (type(begin) is int and type(end) is int and 0 <= begin < end
                        and type(keys) is list and all(type(row) is list and len(row) == 4
                            and type(row[0]) is str and type(row[1]) is str
                            and type(row[2]) is bool and type(row[3]) is bool for row in keys)):
                    if conflicting:
                        ambiguous = {key[:2] for key, stop in conflicting.items() if key[3] < end and stop > begin}
                        for row in keys:
                            if tuple(row[:2]) in ambiguous:
                                row[3] = True
                    delivery.append((begin, end, keys))
        if page_end is not None:
            page_end.append(visible_end)
        if revision_facts is not None:
            revision_facts.update((key, facts) for key, facts in programme_facts.items() if key in out)
        return tuple(out.values())

    def search(self, scope, text, now, limit=200, *, same=None, interrupted=lambda: False):
        """Future visible metadata, optionally same title and exact provider ID."""
        rows, more, _ = self.search_with_coverage(scope, text, now, limit, same=same, interrupted=interrupted)
        return rows, more

    def search_with_coverage(self, scope, text, now, limit=200, *, same=None,
                             interrupted=lambda: False, fill_slots=False):
        """Atomic result/coverage report from the same bounded read transaction."""
        _scope(scope)
        first,last=cache_window(now,self.days)
        if type(text) is not str or not 1 <= len(text) <= 128 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError('invalid guide cache search')
        term=_fold(text)
        if not term:
            return (), False, 0
        args = [now, browse_until(now, self.days), term]
        where = ''
        if same is not None:
            source,channel,program,start=same
            where = ' AND a.program=? AND NOT (a.source=? AND a.channel=? AND a.start=?)'
            args.extend((program,source,channel,start))
        with self._open() as db:
            if db is None:
                return (), False, 0
            db.set_progress_handler(lambda: int(interrupted()),1000)
            blocks = db.execute(
                'SELECT start FROM blocks WHERE scope=? AND start>=? AND start<? '
                'AND observed BETWEEN ? AND ? ORDER BY start LIMIT ?',
                (scope, first, last, max(0, now-2*DAY_SECONDS), now, (last-first)//BLOCK)).fetchall()
            count = len(blocks)
            if fill_slots:
                from .guide_fill_store import legacy_slots, saved_slots
                first = now-now%SLOT
                end = browse_until(now,self.days)
                covered = legacy_slots(db, scope, first, end, now)
                supplement = tuple((segment,) for start, segment in saved_slots(db, scope, first, end, now)
                                   if start not in covered)
                blocks.extend(supplement)
                count = len(covered.keys() | {start for start, _ in saved_slots(
                    db, scope, first, end, now, complete_only=True)})
            # The global first N unique events must occur in the first N of at
            # least one block. Keep each SQLite sort and the merge bounded even
            # when a common title or synopsis matches across the whole archive.
            keep = limit + 1 if same is None else 201
            matches = {}
            extra = fill_slots and _has_extra(db)
            for (block,) in blocks:
                if programmes.tagged(db, block):
                    parts = [(programmes.ROWS + ' AS a' + programmes.JOIN, 'p', ' AND a.part=?', (part,))
                             for part in (0, 1)]
                else:
                    tables = ('airings', 'guide_slot_extra') if extra and block < 0 else ('airings',)
                    parts = [(table + ' AS a', 'a', '', ()) for table in tables]
                for table, meta, part_filter, part in parts:
                    for row in db.execute(
                            'SELECT a.source,a.channel,a.program,a.start,a.stop,' + meta + '.title FROM ' + table +
                            ' WHERE a.block=? AND a.stop>? AND a.start<? AND instr(' + meta + '.search_key,?)>0'
                            + where + part_filter + ' ORDER BY a.start,a.source,a.channel,a.program LIMIT ?',
                            (block, *args, *part, keep)):
                        old = matches.get(row[:4])
                        if old is None or row[4] > old[4]:
                            matches[row[:4]] = row
                keys = sorted(matches, key=lambda key: (key[3], key[:3]))[:keep]
                matches = {key: matches[key] for key in keys}
            rows = tuple(matches.values())
        if same is not None:
            rows=[row for row in rows if _fold(row[-1])==term]
        return tuple(rows[:limit]), len(rows)>limit, count
