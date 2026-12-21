"""Bounded, local diagnostics for listing sync and idle Guide slot fill."""
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
import os
import tempfile
import time
from typing import Optional


@dataclass(frozen=True)
class GuideRequestTiming:
    request_ms: int
    body_ms: Optional[int]
    json_ms: Optional[int]
    body_bytes: Optional[int]
    body_complete: bool
    phase: str


_COUNTS = (
    ('raw_rows', 'rows received'), ('joined_rows', 'joined rows'),
    ('accepted', 'accepted airings before deduplication and window filtering'),
    ('invalid_rows', 'invalid rows'), ('invalid_airings', 'invalid airings'),
    ('unjoined', 'unmatched rows'), ('quarantined_guide_rows', 'quarantined rows'),
    ('conflicts', 'conflicting airings'),
)
FOREGROUND_RESULTS = {
    'ready': 'Listings received', 'empty': 'Empty reply', 'row_rejected': 'Data rejected',
    'envelope_rejected': 'Data envelope rejected', 'read_failed': 'Guide read failed',
    'response_oversized': 'Oversized response', 'conflict': 'Conflicting airings',
    'time_budget': 'Skipped before request — batch deadline',
    'not_attempted': 'Skipped after an earlier window stopped the batch',
    'listing_limit': 'Guide batch listing limit reached',
}
_CACHE = {
    'saved_preview': 'complete saved slots used',
    'no_saved_preview': 'no eligible saved slots',
    'read_failed': 'cache read failed',
    'rows_saved': 'rows saved',
    'empty_slot_saved': 'empty slot saved',
    'receipt_saved': 'attempt recorded',
    'saved_retained': 'previous saved slot retained',
    'coverage_rejected': 'coverage rejected; previous saved slot retained',
    'superseded': 'cache claim superseded',
    'write_failed': 'cache write failed',
    'claim_failed': 'cache claim failed',
}
IDLE_RESULTS = {
    'listings': 'Listings received', 'known_empty': 'Empty reply',
    'row_gap': 'Matched rows without usable listings', 'data_rejected': 'Data rejected',
    'native_omissions': 'Native Guide returned a subset of visible channel/source keys',
    'coverage_gap': 'Coverage gap', 'row_limit': 'Cache row limit exceeded',
    'preflight': 'Identity or lineup check failed',
}
REPORT_NAME = 'guide-sync-report.txt'


def elapsed_ms(started, ended):
    return max(0, int((ended - started) * 1000))


def _number(value):
    limit = 999_999_999
    return str(max(0, value)) if value <= limit else f'>{limit}'


class GuideAttempt:
    """Collect one window's scalar measurements on its existing worker."""

    def __init__(self):
        self.request = None
        self.normalization_ms = None
        self.counts = ()
        self.visible_listings = None
        self.visible_delivery = None
        self.read_failure = None
        self.result = ''
        self.cache_ms = None
        self.cache = ''
        self.recheck = False

    def read(self, client, start, duration):
        try:
            return client.guide_window(start, duration=duration)
        finally:
            timing = getattr(client, 'guide_request_timing', None)
            if type(timing) is GuideRequestTiming:
                self.request = timing

    def normalize(self, lookup, payload, start, duration, art, coverage, *, archive_revisions=False):
        started = time.monotonic()
        if archive_revisions:
            page = lookup.display_window(payload, start, duration=duration, art=art, coverage=coverage,
                                         archive_revisions=True)
        else:
            page = lookup.display_window(payload, start, duration=duration, art=art, coverage=coverage)
        self.normalization_ms = elapsed_ms(started, time.monotonic())
        if isinstance(payload, list):
            counts = dict(page.counts)
            self.counts = tuple((label, counts.get(key, 0)) for key, label in _COUNTS)
        return page

    def failed_read(self, error):
        if error.code == 'response_timeout':
            phase = self.request.phase if self.request is not None else None
            self.read_failure = {
                'open': 'Request timed out before reading the body',
                'body': 'Response body read timed out',
                'json': 'Request deadline exceeded by the end of JSON decode',
            }.get(phase, 'Guide request timed out')
        elif error.code == 'response_too_large':
            self.read_failure = 'Oversized response'
        elif error.code in ('content_type', 'content_encoding', 'malformed_json'):
            self.read_failure = 'Data envelope rejected'
        elif error.code == 'request_budget':
            self.read_failure = 'Skipped before request — client request limit'
        else:
            self.read_failure = 'Guide read failed'

    def lines(self, label):
        lines = [f'{label} — {self.read_failure or self.result}']
        timing = self.request
        if timing is not None:
            metrics = [f'request elapsed {_number(timing.request_ms)} ms']
            if timing.body_ms is not None:
                metrics.append(f'body read {_number(timing.body_ms)} ms')
            if timing.json_ms is not None:
                metrics.append(f'UTF-8 and JSON decode {_number(timing.json_ms)} ms')
            if timing.body_bytes is not None:
                suffix = '' if timing.body_complete else ' (incomplete body)'
                metrics.append(f'body bytes read {_number(timing.body_bytes)}{suffix}')
            lines.append('  ' + ' · '.join(metrics))
        if self.normalization_ms is not None:
            lines.append(f'  normalization {_number(self.normalization_ms)} ms')
        if self.counts:
            counts = [f'{name} {_number(value)}' for name, value in self.counts]
            if self.visible_listings is not None:
                counts.append(f'normalized visible listings {_number(self.visible_listings)}')
            lines.append('  ' + ' · '.join(counts))
        if self.visible_delivery is not None:
            matched, total = self.visible_delivery
            lines.append(f'  matched visible channel/source keys {_number(matched)}/{_number(total)}'
                         f' · omitted visible keys {_number(total-matched)}')
        if self.cache:
            label = 'cache claim' if self.cache == 'claim_failed' else 'cache preparation and commit'
            lines.append(_cache_line(self.cache, self.cache_ms, label))
        return lines


def _cache_line(result, duration, label):
    measurement = f'{label} {_number(duration)} ms · ' if duration is not None else ''
    return '  ' + measurement + _CACHE[result]


class GuideSyncHistory:
    """Keep foreground diagnostics available during a long idle fill."""

    def __init__(self):
        self._lock = Lock()
        self._foreground = deque(maxlen=4)
        self._idle = deque(maxlen=12)

    def foreground(self, attempts, cache_result=None, cache_ms=None):
        lines = []
        for index, attempt in enumerate(attempts, 1):
            lines.extend(attempt.lines(f'Window {index}'))
        if cache_result is not None:
            lines.append(_cache_line(cache_result, cache_ms, 'saved preview lookup and merge'))
        if lines:
            with self._lock:
                self._foreground.appendleft('\n'.join(lines))

    def idle(self, attempt, stage, *, retry=None):
        label = ('Initial slot attempt', 'Repair retry', 'Final retry')[stage] if stage is not None else 'Slot selection'
        if attempt.recheck:
            label = 'Scheduled slot recheck'
        lines = attempt.lines(label)
        if retry is not None:
            lines.append('  ' + retry)
        with self._lock:
            self._idle.appendleft('\n'.join(lines))

    def clear(self):
        with self._lock:
            self._foreground.clear()
            self._idle.clear()

    def text(self):
        parts = ['Guide sync report (redacted, this Hub session)',
                 'Foreground listing batches (newest first)']
        with self._lock:
            parts.extend(self._foreground or ('No foreground Guide batches recorded.',))
            parts.append('Background saved Guide attempts (newest first)')
            parts.extend(self._idle or ('No background Guide attempts recorded.',))
        return '\n\n'.join(parts)

    def export(self, profile):
        """Replace only the fixed report in the private profile on explicit export."""
        directory = Path(profile)
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / REPORT_NAME
        staged = None
        try:
            with tempfile.NamedTemporaryFile(mode='wb', dir=directory, delete=False) as stream:
                staged = stream.name
                stream.write((self.text() + '\n').encode('utf-8'))
            os.replace(staged, destination)
            staged = None
        finally:
            if staged is not None:
                os.unlink(staged)
        return destination
