"""Bounded profile-local title index. All access belongs to its search worker."""
from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path

from . import cache_lifecycle as lifecycle
from .models import Recording
from .operation_storage import normalize_profile, sqlite3

CACHE_NAME = lifecycle.RECORDINGS
_FORMAT_TAG = 0x48525301
MAX_BYTES = 64 * 1024 * 1024
MAX_ROWS = 50000
RESULT_LIMIT = 100
_WRITE_PAGE_LIMIT = 100
SCHEMA = """
CREATE TABLE IF NOT EXISTS index_control (
    id INTEGER PRIMARY KEY CHECK(id=1),
    active INTEGER NOT NULL CHECK(active IN (0,1)),
    scope TEXT NOT NULL,
    indexed INTEGER NOT NULL,
    total INTEGER,
    complete INTEGER NOT NULL CHECK(complete IN (0,1)),
    limited INTEGER NOT NULL CHECK(limited IN (0,1)),
    observed INTEGER NOT NULL,
    stale INTEGER NOT NULL CHECK(stale IN (0,1)),
    writer TEXT
);
INSERT OR IGNORE INTO index_control VALUES(1,0,'',0,NULL,0,0,0,0,NULL);
CREATE TABLE IF NOT EXISTS index_recordings (
    bank INTEGER NOT NULL CHECK(bank IN (0,1)),
    id TEXT NOT NULL,
    title TEXT NOT NULL,
    show TEXT NOT NULL,
    season INTEGER,
    episode INTEGER,
    movie INTEGER NOT NULL CHECK(movie IN (0,1)),
    added_at INTEGER NOT NULL,
    programme TEXT,
    searchable TEXT NOT NULL,
    PRIMARY KEY(bank,id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS recording_index_order
    ON index_recordings(bank,added_at DESC,id);
CREATE TABLE IF NOT EXISTS index_seen (
    bank INTEGER NOT NULL CHECK(bank IN (0,1)),
    id TEXT NOT NULL,
    PRIMARY KEY(bank,id)
) WITHOUT ROWID;
"""


class IndexUnavailable(Exception):
    """Closed error with no filesystem paths or database details."""


class WriterChanged(Exception):
    """Another local search worker replaced this index stage."""


_STATEMENTS = tuple(statement.strip() for statement in SCHEMA.strip().rstrip(';').split(';'))
_REQUIRED = lifecycle.definitions(s for s in _STATEMENTS if s.startswith('CREATE '))


def _connect(path):
    return closing(sqlite3.connect(path.as_uri() + '?mode=rwc', uri=True, timeout=.1))


def _recover(path):
    try:
        with _connect(path) as db, db:
            db.execute('BEGIN IMMEDIATE')
    except sqlite3.Error:
        raise lifecycle.CacheBlocked() from None


@contextmanager
def open_store(profile, check=lambda: None):
    p = Path(normalize_profile(profile)) / CACHE_NAME
    with lifecycle.access(p, _FORMAT_TAG, _REQUIRED, write=True, recover=lambda: _recover(p), check=check) as exists:
        if exists and p.stat().st_size > MAX_BYTES:
            raise IndexUnavailable()
        with _connect(p) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            # Every stage transaction is one small page. Publication is atomic.
            if db.execute('PRAGMA journal_mode').fetchone() != ('delete',):
                raise IndexUnavailable()
            db.execute('PRAGMA temp_store=MEMORY')
            page = db.execute('PRAGMA page_size').fetchone()[0]
            if exists and db.execute('PRAGMA page_count').fetchone()[0] * page > MAX_BYTES:
                raise IndexUnavailable()
            db.execute('PRAGMA max_page_count=%d' % (MAX_BYTES // page))
            if not exists:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    for statement in _STATEMENTS:
                        db.execute(statement)
                    db.execute('PRAGMA user_version=%d' % _FORMAT_TAG)
            yield RecordingSearchStore(db)


class RecordingSearchStore:
    def __init__(self, db):
        self.db = db

    def _control(self):
        return self.db.execute(
            'SELECT active,scope,indexed,total,complete,limited,observed,stale,writer '
            'FROM index_control WHERE id=1').fetchone()

    def start(self, token):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            bank = 1 - self._control()[0]
            self.db.execute('UPDATE index_control SET writer=? WHERE id=1', (token,))
            self.db.execute('DELETE FROM index_recordings WHERE bank=?', (bank,))
            self.db.execute('DELETE FROM index_seen WHERE bank=?', (bank,))
        return bank

    def _assert_writer(self, bank, token):
        control = self._control()
        if control[0] == bank or control[-1] != token:
            raise WriterChanged()
        return control

    def append(self, bank, token, entries):
        """Stage one validated page, quarantining every occurrence of duplicate IDs."""
        # Normalize the bounded provider page before taking the SQLite writer
        # lock. Keep seen-only IDs even when their metadata could not be saved.
        page = {}
        invalid = False
        for position, (identity, row) in enumerate(entries):
            if position >= _WRITE_PAGE_LIMIT:
                raise ValueError('recording index write page is oversized')
            if identity is None:
                invalid = True
                continue
            if identity in page:
                row = None
            invalid |= row is None
            page[identity] = row

        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self._assert_writer(bank, token)
            if not page:
                return 0, invalid
            args = ','.join('?' for _ in page)
            existing = tuple(i for (i,) in self.db.execute(
                f'SELECT id FROM index_seen WHERE bank=? AND id IN ({args})', (bank, *page)))
            old = set(existing)
            fresh = tuple((i, row) for i, row in page.items() if i not in old)
            self.db.executemany('INSERT INTO index_seen VALUES(?,?)',
                                ((bank, i) for i, _ in fresh))
            added = self.db.executemany('INSERT INTO index_recordings VALUES(?,?,?,?,?,?,?,?,?,?)',
                                        ((bank, i, *row) for i, row in fresh if row is not None)).rowcount
            removed = 0
            if existing:
                duplicate_args = ','.join('?' for _ in existing)
                removed = self.db.execute(
                    f'DELETE FROM index_recordings WHERE bank=? AND id IN ({duplicate_args})',
                    (bank, *existing)).rowcount
        return added - removed, bool(invalid or existing)

    def freeze(self, bank, token, scope, indexed, total, complete, limited, observed, *, publish, check):
        """Promote complete or usable partial stage. Never downgrade good same-scope data."""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            active, old_scope, old_indexed, _, old_complete, _, _, _, _ = self._assert_writer(bank, token)
            check()
            usable = indexed or (total is not None and (scope != old_scope or not old_indexed))
            replace = publish and (complete or (usable and not (scope == old_scope and old_complete)))
            if replace:
                self.db.execute(
                    'UPDATE index_control SET active=?,scope=?,indexed=?,total=?,complete=?,limited=?,'
                    'observed=?,stale=0,writer=NULL WHERE id=1',
                    (bank, scope, indexed, total, complete, limited, observed))
            else:
                self.db.execute('UPDATE index_control SET writer=NULL,stale=CASE WHEN scope=? THEN 1 '
                                'ELSE stale END WHERE id=1', (scope,))
            self.db.execute('DELETE FROM index_recordings WHERE bank=?', (active if replace else bank,))
            self.db.execute('DELETE FROM index_seen WHERE bank=?', (bank,))
            check()
        return replace

    def abort(self, bank, token):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self._assert_writer(bank, token)
            self.db.execute('UPDATE index_control SET writer=NULL WHERE id=1')
            self.db.execute('DELETE FROM index_recordings WHERE bank=?', (bank,))
            self.db.execute('DELETE FROM index_seen WHERE bank=?', (bank,))

    def mark_stale(self, scope):
        with self.db:
            self.db.execute('UPDATE index_control SET stale=1 WHERE id=1 AND scope=?', (scope,))

    def search(self, scope, namespace, terms, *, stage=None):
        # A consistent read covers both the metadata header and its exact rows
        # even if another process publishes between these SELECT statements.
        with self.db:
            self.db.execute('BEGIN')
            control = self._control()
            if stage is not None:
                bank, token = stage
                self._assert_writer(bank, token)
                coverage = None
            elif control[1] == scope:
                bank = control[0]
                coverage = control[2:8]
            else:
                return (), False, None
            if not terms:
                return (), False, coverage
            clauses = ' AND '.join('instr(searchable,?) > 0' for _ in terms)
            rows = self.db.execute(
                'SELECT id,title,show,season,episode,movie,added_at,programme '
                'FROM index_recordings WHERE bank=? AND ' + clauses
                + ' ORDER BY added_at DESC,id LIMIT ?',
                (bank, *terms, RESULT_LIMIT + 1)).fetchall()
        items = tuple(Recording(i, title, show, season, episode, bool(movie), created, None,
                                namespace=namespace, watched_known=False, resume_known=False,
                                progress_program=programme)
                      for i, title, show, season, episode, movie, created, programme in rows[:RESULT_LIMIT])
        return items, len(rows) > RESULT_LIMIT, coverage
