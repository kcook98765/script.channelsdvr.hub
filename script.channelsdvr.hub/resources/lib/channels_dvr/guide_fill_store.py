"""Durable half-hour observations in the existing budgeted Guide database."""
from __future__ import annotations

from dataclasses import dataclass

from .guide_disk_cache import BLOCK, MAX_ROWS, browse_until, cache_window
from .guide_limits import DAY_SECONDS, SLOT
from .guide_programme_store import OBSERVED
from .operation_storage import sqlite3

CADENCE = 10
REPAIR_DELAY = 60
MAX_AGE = 2 * DAY_SECONDS
REFRESH_PACE = 60
NEAR_SLOTS = 4
NEAR_REFRESH_AGE = 3600
NATIVE_OMISSIONS = 'native_omissions'
EMPTY_REPLY_RETAINED = 'empty_reply_retained'
SPARSE_LISTINGS = 'sparse_listings'
SPARSE_EXPANDED = 'sparse_expanded'
_EXPANDED = frozenset(('expanded', SPARSE_EXPANDED))
LISTING_OUTCOMES = _EXPANDED | {'listings', SPARSE_LISTINGS, NATIVE_OMISSIONS}
_COMPLETE = (LISTING_OUTCOMES - {NATIVE_OMISSIONS}) | {'known_empty', 'row_gap'}
_GOOD = _COMPLETE | {NATIVE_OMISSIONS, EMPTY_REPLY_RETAINED}
_NEAR_REFRESH = frozenset(('known_empty', 'row_gap', NATIVE_OMISSIONS, EMPTY_REPLY_RETAINED,
                           SPARSE_LISTINGS, SPARSE_EXPANDED))
_FAILED = frozenset(('partial', 'transport', 'oversized', 'malformed'))
_ATTEMPTS = """CREATE TABLE IF NOT EXISTS guide_fill_attempts (
    scope TEXT NOT NULL, start INTEGER NOT NULL, attempted INTEGER NOT NULL,
    owner TEXT NOT NULL, stage INTEGER NOT NULL, outcome TEXT NOT NULL, preset TEXT NOT NULL,
    segment INTEGER CHECK(segment < 0) REFERENCES blocks(start) ON DELETE SET NULL,
    populated INTEGER NOT NULL,
    PRIMARY KEY(scope, start)
) WITHOUT ROWID"""
_RUNS = """CREATE TABLE IF NOT EXISTS guide_fill_runs (
    scope TEXT PRIMARY KEY, token TEXT NOT NULL, next_at INTEGER NOT NULL
) WITHOUT ROWID"""
# A failed attempt may retain a previous successful block. Keep proof with
# that block so replacing or pruning the block also retires its proof.
_RETAINED_COMPLETE = """CREATE TABLE IF NOT EXISTS guide_fill_retained_complete (
    block INTEGER PRIMARY KEY CHECK(block < 0) REFERENCES blocks(start) ON DELETE CASCADE,
    outcome TEXT NOT NULL
)"""


@dataclass(frozen=True)
class FillProgress:
    checked: int
    total: int
    available: int
    pending: int
    failed: int
    refresh_at: int | None = None


@dataclass(frozen=True)
class SlotPlan:
    start: int
    stage: int
    token: str
    refresh: bool = False


def has_slots(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='guide_fill_attempts'").fetchone()


def has_retained_complete(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='guide_fill_retained_complete' "
                      "AND type='table'").fetchone()


def _occupied_bytes(db):
    """Optional status measurement on the same connection as publication."""
    try:
        size = db.execute('PRAGMA main.page_size').fetchone()[0]
        pages = db.execute('PRAGMA main.page_count').fetchone()[0]
        free = db.execute('PRAGMA main.freelist_count').fetchone()[0]
    except sqlite3.Error:
        return None
    return (pages-free)*size


def saved_slots(db, scope, start, end, now, *, complete_only=False, roster_only=False):
    """Return saved row IDs in time order, including exact empty observations."""
    if not has_slots(db):
        return ()
    complete = ''
    proof = ()
    if complete_only or roster_only:
        outcomes = (_COMPLETE - {'known_empty'}) | {NATIVE_OMISSIONS} if roster_only else _COMPLETE
        proof = tuple(sorted(outcomes))
        outcomes = ','.join('?' for _ in proof)
        complete = f'AND (s.outcome IN ({outcomes})'
        if has_retained_complete(db):
            complete += (' OR EXISTS (SELECT 1 FROM guide_fill_retained_complete c WHERE c.block=b.start'
                         f' AND c.outcome IN ({outcomes}))')
            proof += proof
        complete += ') '
    return tuple(db.execute(
        'SELECT s.start,b.start FROM guide_fill_attempts s JOIN blocks b ON b.start=s.segment '
        'WHERE s.scope=? AND b.scope=s.scope AND b.start<0 AND s.start>=? AND s.start<? '
        'AND ' + OBSERVED + ' BETWEEN ? AND ? ' + complete + 'ORDER BY s.start',
        (scope, start, end, max(0, now-MAX_AGE), now, *proof)))


def legacy_slots(db, scope, first, end, now):
    """Map only exact half-hours covered by compatible, recent legacy blocks."""
    blocks = db.execute('SELECT start,observed FROM blocks WHERE scope=? AND start>=? AND start<? '
                        'AND observed BETWEEN ? AND ?',
                        (scope, first-first%BLOCK, end, max(0, now-MAX_AGE), now))
    return {start: observed for block, observed in blocks
            for start in range(max(first, block), min(end, block+BLOCK), SLOT)}


class SlotFillStore:
    def __init__(self, cache, scope, owner, preset):
        self.cache = cache
        self.scope = scope
        self.owner = owner
        self.preset = preset
        # Actual catalog scopes are hex digests. This separate pace row keeps
        # initial fill independent and survives restart using the same table.
        self._refresh_scope = 'refresh:' + scope

    def _bounds(self, now):
        return now-now%SLOT, browse_until(now, self.cache.days)

    def _current(self, db, now):
        start, end = self._bounds(now)
        if db is None:
            return {}, {}
        legacy = legacy_slots(db, self.scope, start, end, now)
        if not has_slots(db):
            return {}, legacy
        rows = db.execute(
            'SELECT s.start,s.attempted,s.owner,s.stage,s.outcome,s.preset,' + OBSERVED + ',s.populated '
            'FROM guide_fill_attempts s LEFT JOIN blocks b ON b.start=s.segment AND b.scope=s.scope '
            'WHERE s.scope=? AND s.start>=? AND s.start<? ORDER BY s.start',
            (self.scope, start, end))
        return {row[0]: row[1:] for row in rows}, legacy

    def progress(self, now, *, refresh_wait=False):
        with self.cache._open() as db:
            rows, legacy = self._current(db, now)
            refresh_at = self._refresh_at(db, now) if refresh_wait else None
        first, end = self._bounds(now)
        active = {start: row for start, row in rows.items() if row[0] <= now}
        available = {start for start, row in active.items()
                     if row[6] and row[5] is not None and 0 <= now-row[5] <= MAX_AGE}
        failures = [row[2] for row in active.values() if row[3] in _FAILED]
        return FillProgress(len(legacy.keys() | active.keys()), (end-first)//SLOT,
                            len(legacy.keys() | available), sum(stage < 2 for stage in failures),
                            sum(stage == 2 for stage in failures), refresh_at)

    def _refresh_at(self, db, now):
        if db is not None:
            pace = db.execute('SELECT next_at FROM guide_fill_runs WHERE scope=?', (self._refresh_scope,)).fetchone()
            if pace is not None and pace[0] > now:
                return pace[0]

    def _choose(self, db, now, interval):
        rows, legacy = self._current(db, now)
        first, end = self._bounds(now)
        first_fill = None
        for start in range(first, end, SLOT):
            row = rows.get(start)
            if row is not None and row[0] > now:
                continue  # Keep later committed evidence across a clock rollback.
            if start not in legacy and (row is None or
                    (row[3] == 'oversized' and row[4] != self.preset) or
                    (row[3] in _GOOD and row[5] is None)):
                first_fill = start
                break
        near_end = min(end, first + NEAR_SLOTS * SLOT)
        if first_fill is not None and first_fill < near_end:
            return first_fill, 0, False
        if first_fill is None:
            for stage in (0, 1):
                for start, (attempted, owner, previous_stage, outcome, _, _, _) in rows.items():
                    if (outcome in _FAILED and stage == previous_stage
                            and now-attempted >= REPAIR_DELAY*(stage+1)
                            and (stage == 0 or owner != self.owner)):
                        return start, stage+1, False

        # The owner already reads a bounded receipt list. Rechecks use those
        # timestamps plus one indexed pace read, with no programme scan.
        if (rows or legacy) and self._refresh_at(db, now) is None:
            if interval:
                for start in range(first, near_end, SLOT):
                    row = rows.get(start)
                    if row is not None and row[3] in _NEAR_REFRESH and now-row[0] >= NEAR_REFRESH_AGE:
                        return start, 0, True
            if first_fill is None:
                due = [(observed, start) for start, observed in legacy.items()
                       if interval and now-observed >= interval and start not in rows]
                # A clean reply can retain older listings. Pace the next
                # check from the reply, while the saved rows keep their age.
                due.extend((attempted, start) for start, (attempted, _, _, outcome, _, observed, _) in rows.items()
                           if outcome in _GOOD and observed is not None
                           and (now-attempted > MAX_AGE or interval and now-attempted >= interval))
                if due:
                    return min(due)[1], 0, True
        return (first_fill, 0, False) if first_fill is not None else None

    def claim(self, now, interval, token, check):
        check()
        try:
            with self.cache._open() as db:
                if self._choose(db, now, interval) is None:
                    return None
        except Exception as error:
            if not self.cache.interrupted_write(error):
                raise
            # SQLite performs recovery on the normal budgeted writer open below.
        with self.cache._open(write=True) as db:
            check()
            db.execute(_ATTEMPTS)
            db.execute(_RUNS)
            pace = db.execute('SELECT next_at FROM guide_fill_runs WHERE scope=?', (self.scope,)).fetchone()
            if pace is not None and pace[0] > now:
                return None
            choice = self._choose(db, now, interval)
            if choice is None:
                return None
            start, stage, refresh = choice
            self._prune(db, now)
            db.execute('INSERT OR REPLACE INTO guide_fill_runs VALUES (?,?,?)',
                       (self.scope, token, now+CADENCE))
            if refresh:
                db.execute('INSERT OR REPLACE INTO guide_fill_runs VALUES (?,?,?)',
                           (self._refresh_scope, '', now+REFRESH_PACE))
            check()
        return SlotPlan(start, stage, token, refresh)

    def _prune(self, db, now):
        # Limit deletion work to one retired slot per eligible worker tick.
        first, end = self._bounds(now)
        old = db.execute('SELECT scope,start,segment FROM guide_fill_attempts '
                         'WHERE start<? OR (scope=? AND start>=?) ORDER BY start LIMIT 1',
                         (first, self.scope, end)).fetchone()
        if old is not None:
            scope, start, segment = old
            db.execute('DELETE FROM guide_fill_attempts WHERE scope=? AND start=?', (scope, start))
            if type(segment) is int and segment < 0:
                db.execute('DELETE FROM blocks WHERE start=? AND scope=?', (segment, scope))
        cutoff = max(0, now-MAX_AGE)
        db.execute('DELETE FROM guide_fill_runs WHERE next_at<?', (cutoff,))

    def reclaim_expired(self, now, check):
        """Retire one expired slot in this scope, with the regular write guards."""
        def expired(db):
            if db is None or not has_slots(db):
                return None
            row = db.execute(
                'SELECT s.start,b.start FROM guide_fill_attempts s LEFT JOIN blocks b '
                'ON b.start=s.segment AND b.scope=s.scope '
                'WHERE s.scope=? AND s.start<=? AND s.attempted<=? ORDER BY s.start LIMIT 1',
                (self.scope, now-now%SLOT-SLOT, now)).fetchone()
            if row is not None and row[1] is not None and self.cache.slot_has_active_rows(db, row[1], now):
                return None
            return row

        check()
        with self.cache._open() as db:
            if expired(db) is None:
                return False
        with self.cache._open(write=True) as db:
            check()
            row = expired(db)
            if row is None:
                return False
            start, segment = row
            db.execute('DELETE FROM guide_fill_attempts WHERE scope=? AND start=?', (self.scope, start))
            if segment is not None:
                db.execute('DELETE FROM blocks WHERE start=? AND scope=?', (segment, self.scope))
            check()
        return True

    def finish(self, plan, now, outcome, check, *, encoded=None, extra=None, art=None,
               delivered=(), observed_result=None, observe_capacity=False, growth=None):
        if outcome not in _GOOD | _FAILED:
            raise ValueError('invalid Guide slot outcome')
        expanded = extra is not None
        if ((expanded and (encoded is None or outcome not in _EXPANDED | {NATIVE_OMISSIONS}))
                or (outcome in _EXPANDED and not expanded)):
            raise ValueError('invalid expanded Guide slot outcome')
        native_omissions = outcome == NATIVE_OMISSIONS
        if native_omissions and (not delivered or encoded is None
                                 or [row[:2] for row in encoded[2]] != [(plan.start, plan.start+SLOT)]):
            raise ValueError('native Guide delivery could not be saved')
        cache_result = 'receipt_saved'
        before = after = schema = None
        with self.cache._open(write=True, observe_capacity=observe_capacity and outcome in _GOOD) as db:
            check()
            current = db.execute('SELECT token FROM guide_fill_runs WHERE scope=?', (self.scope,)).fetchone()
            if current != (plan.token,):
                return False
            first, end = self._bounds(now)
            if not first <= plan.start < end or plan.start % SLOT:
                return False
            previous = db.execute(
                'SELECT b.start,s.populated,' + OBSERVED + ',s.outcome FROM guide_fill_attempts s '
                'LEFT JOIN blocks b ON b.start=s.segment AND b.scope=s.scope AND b.start<0 '
                'WHERE s.scope=? AND s.start=?',
                (self.scope, plan.start)).fetchone()
            segment, populated, observed, previous_outcome = previous or (None, 0, None, None)
            if observed is not None and observed > now:
                return False
            if segment is not None and outcome == 'partial':
                cache_result = 'saved_retained'
                encoded = None  # Preserve an earlier observation, including an exact empty slot.
            if encoded is not None and outcome == 'known_empty' and segment is not None:
                proof = (db.execute('SELECT outcome FROM guide_fill_retained_complete WHERE block=?',
                                    (segment,)).fetchone() if has_retained_complete(db) else None)
                saved_outcome = proof[0] if proof else previous_outcome
                if populated or saved_outcome in ('row_gap', NATIVE_OMISSIONS):
                    # Record the clean reply and retain the last positive
                    # channel delivery. The reply cannot prove those rows empty.
                    outcome, encoded = EMPTY_REPLY_RETAINED, None
                    cache_result = 'saved_retained'
            if encoded is not None and not native_omissions:
                missing = populated and any(key not in delivered for key in self.cache.slot_channels(db, segment))
                if missing:
                    outcome, encoded = 'partial', None
                    cache_result = 'coverage_rejected'
            if encoded is not None:
                if len(encoded[0]) > MAX_ROWS:
                    raise ValueError('Guide slot exceeds row budget')
                if (growth is not None and segment is None and outcome in LISTING_OUTCOMES
                        and encoded[0] and encoded[2]):
                    before = _occupied_bytes(db)
                # Negative IDs allow the legacy blocks and exact slots to share
                # the indexed airings tables without changing any old time key.
                if segment is None:
                    segment = min(0, db.execute('SELECT min(start) FROM blocks').fetchone()[0] or 0)-1
                if expanded:
                    self.cache.store_expanded_slot(db, segment, self.scope, now, encoded, extra, plan.start,
                                                   check, art)
                else:
                    self.cache.store_rows(db, segment, self.scope, now, encoded)
                populated = int(bool(encoded[0]))
                cache_result = 'rows_saved' if populated else 'empty_slot_saved'
            elif (segment is not None and previous_outcome in _COMPLETE | {NATIVE_OMISSIONS}
                  and outcome in _FAILED | {EMPTY_REPLY_RETAINED}):
                db.execute(_RETAINED_COMPLETE)
                db.execute('INSERT OR IGNORE INTO guide_fill_retained_complete VALUES (?,?)',
                           (segment, previous_outcome))
            db.execute('INSERT OR REPLACE INTO guide_fill_attempts VALUES (?,?,?,?,?,?,?,?,?)',
                       (self.scope, plan.start, now, self.owner, plan.stage, outcome,
                        self.preset, segment, populated))
            db.execute("UPDATE guide_fill_runs SET token='' WHERE scope=?", (self.scope,))
            if before is not None:
                after = _occupied_bytes(db)
                schema = db.execute('PRAGMA main.schema_version').fetchone()[0]
            check()
        if after is not None and after > before:
            growth.append((plan.start, now, after-before, schema))
        if observed_result is not None:
            observed_result(cache_result, outcome in _FAILED)
        return True
