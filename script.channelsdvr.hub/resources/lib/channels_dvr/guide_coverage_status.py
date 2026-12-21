"""Bounded worker readings for the saved Guide status."""
from dataclasses import dataclass
import errno
from typing import Optional

from .guide_disk_cache import browse_until
from .guide_fill_store import (LISTING_OUTCOMES, MAX_AGE, NATIVE_OMISSIONS, SPARSE_EXPANDED, SPARSE_LISTINGS,
                               _FAILED, _GOOD, has_retained_complete, has_slots)
from .guide_limits import SLOT
from .guide_programme_store import OBSERVED
from .operation_storage import sqlite3


@dataclass(frozen=True)
class SavedCoverage:
    checked_at: int
    total: int
    contiguous: int
    saved: int
    empty: int
    unproven: int
    retry: int
    reopen: int
    exhausted: int
    estimate: Optional[int]
    native: int = 0


def read_only_error(error):
    if isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return True
    return (sqlite3 is not None and isinstance(error, sqlite3.OperationalError)
            and (getattr(error, 'sqlite_errorcode', 0) & 255 == 8
                 or str(error) == 'attempt to write a readonly database'))


def read_coverage(cache, scope, owner, now, samples, budget):
    first, end = now - now % SLOT, browse_until(now, cache.days)
    total = (end-first)//SLOT
    positive, empty, normalized, native = {}, set(), set(), set()
    schema = None
    retry = reopen = exhausted = unproven = 0
    with cache._open() as db:
        if db is not None and has_slots(db):
            schema = db.execute('PRAGMA main.schema_version').fetchone()[0]
            extra = db.execute("SELECT 1 FROM sqlite_master WHERE name='guide_slot_delivery' "
                               "AND type='table'").fetchone()
            retained = has_retained_complete(db)
            saved_outcome = 'coalesce(c.outcome,s.outcome)' if retained else 's.outcome'
            retained_join = 'LEFT JOIN guide_fill_retained_complete c ON c.block=b.start ' if retained else ''
            # Writer outcomes distinguish matched lineup delivery from native subsets.
            # Both need the delivery ledger to count as saved.
            proof = ('EXISTS(SELECT 1 FROM {ledger} d WHERE d.block=b.start '
                     'AND d.start=s.start AND d.stop=s.start+{slot})')
            base = proof.format(ledger='guide_delivery', slot=SLOT)
            overflow = proof.format(ledger='guide_slot_delivery', slot=SLOT) if extra else '0'
            rows = db.execute(
                'SELECT s.start,s.stage,s.owner=?,s.outcome,s.populated,' + OBSERVED + ',b.observed<0,'
                + saved_outcome + ',CASE WHEN ' + saved_outcome + ' IN (?, ?) THEN ' + overflow +
                ' WHEN ' + saved_outcome + " IN ('listings', ?, 'row_gap') THEN " + base +
                ' WHEN ' + saved_outcome + '=? THEN (' + base + ' OR ' + overflow + ') ELSE 0 END '
                'FROM guide_fill_attempts s LEFT JOIN blocks b ON b.start=s.segment AND b.scope=s.scope '
                'AND b.start<0 ' + retained_join +
                'WHERE s.scope=? AND s.start>=? AND s.start<? AND s.start % ?=0 '
                'AND s.attempted<=? ORDER BY s.start LIMIT ?',
                (owner, 'expanded', SPARSE_EXPANDED, SPARSE_LISTINGS, NATIVE_OMISSIONS,
                 scope, first, end, SLOT, now, total))
            for start, stage, same_owner, outcome, populated, observed, tagged, saved, delivered in rows:
                if outcome in _FAILED:
                    if stage == 2:
                        exhausted += 1
                    elif stage == 1 and same_owner:
                        reopen += 1
                    else:
                        retry += 1
                if delivered and observed is not None and 0 <= now-observed <= MAX_AGE:
                    if saved == NATIVE_OMISSIONS:
                        native.add(start)
                    if saved in LISTING_OUTCOMES and populated:
                        positive[start] = observed
                        if tagged:
                            normalized.add(start)
                        continue
                    if saved == 'row_gap' and not populated:
                        empty.add(start)
                        continue
                    if saved == NATIVE_OMISSIONS:
                        continue
                if saved in _GOOD:
                    unproven += 1
    covered = positive.keys() | empty | native
    contiguous = 0
    for start in range(first, end, SLOT):
        if start not in covered:
            break
        contiguous += 1
    estimate = None
    growth = [size for start, observed, size, version in samples
              if version == schema and start in normalized and positive[start] == observed]
    if budget is not None and not budget.reason and len(growth) >= 4:
        # Use the most expensive recent positive slot and no speculative
        # capacity from expired rows or reusable pages.
        additional = max(0, budget.target-budget.used-1) // max(growth)
        estimate = min(total, len(covered)+additional)
    return SavedCoverage(now, total, contiguous, len(covered), len(empty), unproven,
                         retry, reopen, exhausted, estimate, len(native))
