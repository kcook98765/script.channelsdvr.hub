"""Proof of concept: bounded display/search cache, not shipped or action authority."""
import contextlib
import os
from pathlib import Path
import sqlite3
import tempfile
from hashlib import sha256
from unicodedata import normalize

HOUR = 3600
BLOCK = 6 * HOUR
MAX_BLOCKS = 84  # 21 days, includes the DVR's observed day-16 listings.
MAX_ROWS = 260_000
MAX_DB_BYTES = 128 * 1024 * 1024
MAX_BLOCK_ROWS = 8_000
MAX_RESULT = 200
MAX_SPAN_ROWS = 3_000
PAGE = 4096
SCHEMA = '''
CREATE TABLE generation(scope TEXT PRIMARY KEY, first INTEGER, last INTEGER, fetched_at INTEGER)
  WITHOUT ROWID;
CREATE TABLE coverage(start INTEGER PRIMARY KEY, end INTEGER NOT NULL, rows INTEGER NOT NULL);
CREATE TABLE airings(
  source TEXT NOT NULL, channel TEXT NOT NULL, program TEXT NOT NULL,
  start INTEGER NOT NULL, stop INTEGER NOT NULL, title TEXT NOT NULL,
  synopsis TEXT NOT NULL, search_key TEXT NOT NULL,
  UNIQUE(source, channel, program, start)
);
CREATE INDEX airings_by_time ON airings(start, stop);
CREATE INDEX airings_by_channel_and_time ON airings(source, channel, start, stop);
'''


def scope_key(origin, namespace, build):
    return sha256((origin + '\0' + namespace + '\0' + build).encode()).hexdigest()


def display_key(value):
    return normalize('NFC', ' '.join(value.split())).casefold()


def safe_row(row, start, end):
    source, channel, program, airing, stop, title, synopsis = row
    if (not all(type(v) is str and 0 < len(v) <= 256 for v in (source, channel, program))
            or not all(type(v) is int for v in (airing, stop))
            or not 0 <= airing < stop or airing >= end or stop <= start
            or not (type(title) is str and 0 < len(title) <= 512)
            or type(synopsis) is not str or len(synopsis) > 3000):
        raise ValueError('invalid normalized display row')
    return (*row, display_key(title + ' ' + synopsis))


def publish(path, scope, start, fetched, blocks, *, expected_blocks,
            cancelled=lambda: False, enable_fts=True):
    """Publish only a complete sequence; a failed read leaves the prior file."""
    path = Path(path)
    if path.is_symlink() or len(scope) != 64 or any(x not in '0123456789abcdef' for x in scope):
        raise ValueError('invalid local cache scope')
    if type(expected_blocks) is not int or not 1 <= expected_blocks <= MAX_BLOCKS:
        raise ValueError('invalid coverage budget')
    if any(type(n) is not int or n < 0 for n in (start, fetched)) or start % BLOCK:
        raise ValueError('expected an aligned, UTC cache start')
    fd, staged = tempfile.mkstemp(prefix='.guide-', suffix='.sqlite', dir=path.parent)
    os.close(fd)
    expected, slots = start, 0
    try:
        with contextlib.closing(sqlite3.connect(staged)) as db:
            db.execute('PRAGMA page_size=4096')
            db.execute('PRAGMA max_page_count=%d' % (MAX_DB_BYTES // PAGE))
            db.execute('PRAGMA trusted_schema=OFF')
            db.executescript(SCHEMA)
            indexed = False
            if enable_fts:
                try:
                    db.execute("CREATE VIRTUAL TABLE lookup USING fts5(search_key, content='', tokenize='trigram')")
                    indexed = True
                except sqlite3.OperationalError:
                    pass  # Kodi's bundled libsqlite may omit this module or tokenizer.
            with db:
                for minute, rows in blocks:
                    if (cancelled() or slots >= expected_blocks or type(minute) is not int
                            or minute != expected):
                        raise ValueError('incomplete or cancelled Guide generation')
                    count = 0
                    for row in rows:
                        count += 1
                        if count > MAX_BLOCK_ROWS or (count % 256 == 0 and cancelled()):
                            raise ValueError('Guide block exceeded its budget')
                        values = safe_row(row, minute, minute + BLOCK)
                        cur = db.execute('INSERT OR IGNORE INTO airings VALUES (?,?,?,?,?,?,?,?)', values)
                        if indexed and cur.rowcount == 1:
                            db.execute('INSERT INTO lookup(rowid,search_key) VALUES (?,?)',
                                       (cur.lastrowid, values[-1]))
                    db.execute('INSERT INTO coverage VALUES (?,?,?)', (minute, minute + BLOCK, count))
                    slots += 1
                    expected += BLOCK
                if slots != expected_blocks:
                    raise ValueError('incomplete Guide generation')
                if db.execute('SELECT COUNT(*) FROM airings').fetchone()[0] > MAX_ROWS:
                    raise ValueError('Guide cache exceeded its row budget')
                if cancelled():
                    raise ValueError('Guide generation was cancelled')
                db.execute('INSERT INTO generation VALUES (?,?,?,?)', (scope, start, expected, fetched))
        if cancelled():
            raise ValueError('Guide generation was cancelled')
        os.replace(staged, path)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)


@contextlib.contextmanager
def scoped(path, scope):
    p = Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_DB_BYTES:
        raise ValueError('no bounded local cache')
    with contextlib.closing(sqlite3.connect(p.absolute().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        if db.execute('SELECT scope FROM generation').fetchone() != (scope,):
            raise ValueError('DVR cache scope changed')
        yield db


def rows_in_window(db, start, end, channels):
    if not (type(start) is int and type(end) is int and 0 < end - start <= BLOCK
            and type(channels) is tuple and 1 <= len(channels) <= 24):
        raise ValueError('bounded display window required')
    matches = []
    for source, channel in channels:
        matches.extend(db.execute(
            'SELECT source,channel,program,start,stop,title FROM airings '
            'WHERE source=? AND channel=? AND start < ? AND stop > ? '
            'ORDER BY start LIMIT ?', (source, channel, end, start, MAX_SPAN_ROWS + 1 - len(matches))))
        if len(matches) > MAX_SPAN_ROWS:
            raise ValueError('display row limit')
    return matches


def search(db, term, *, now, limit=MAX_RESULT):
    if not (type(term) is str and 0 < len(term) <= 128 and type(limit) is int
            and 1 <= limit <= MAX_RESULT and type(now) is int and now >= 0):
        raise ValueError('bounded search query required')
    term = display_key(term)
    if not term:
        return [], False
    indexed = (len(term) >= 3 and db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='lookup'").fetchone())
    columns = 'a.source,a.channel,a.program,a.start,a.stop,a.title'
    if indexed:
        query = '"' + term.replace('"', '""') + '"'
        result = db.execute(
            f'SELECT {columns} FROM lookup JOIN airings a ON a.rowid=lookup.rowid '
            'WHERE lookup MATCH ? AND a.stop > ? AND instr(a.search_key, ?) > 0 '
            'ORDER BY a.start LIMIT ?', (query, now, term, limit + 1)).fetchall()
    else:
        result = db.execute(
            f'SELECT {columns} FROM airings a WHERE a.stop > ? AND instr(a.search_key, ?) > 0 '
            'ORDER BY a.start LIMIT ?', (now, term, limit + 1)).fetchall()
    return result[:limit], len(result) > limit
