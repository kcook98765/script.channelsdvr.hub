"""Explicit, read-only recording continuation and bounded archive windows."""
from __future__ import annotations

from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

from .artwork import ArtBuilder
from .metadata_http import ChannelsMetadataClient, MAX_FILE_OFFSET, MetadataError
from .metadata_models import files_page
from .models import Recording
from .normalization import DataState

MAX_VISIBLE = 5000
SLICE_PAGES = 3
PAGE_ROWS = SLICE_PAGES * 100
ANCHOR_ROWS = 20


class Shifted(Exception):
    """Offset coverage changed or could not be proven."""


class Cancelled(Exception):
    pass


def _reader(client, version, total, cancel, clock, seconds):
    deadline = clock() + seconds

    def check():
        if cancel.is_set():
            raise Cancelled()
        if clock() >= deadline:
            raise MetadataError('recordings_slice_timeout')

    def status():
        check()
        client.verify_status()
        check()
        if client.reported_version != version:
            raise Shifted()

    def page(offset, size, *, art=None):
        check()
        raw = client.files_page(limit=size, offset=offset)
        check()
        if (not isinstance(raw, dict) or type(raw.get('total')) is not int
                or raw['total'] != total or not isinstance(raw.get('items'), list)
                or len(raw['items']) != size):
            raise Shifted()
        validated = files_page(raw, client.namespace, art=art)
        if validated.state != DataState.READY or len(validated.items) != size:
            raise Shifted()
        return validated.items

    def prove(offset, want):
        if not _same_rows(page(offset, len(want)), want):
            raise Shifted()

    return status, page, prove


def _same_rows(a, b):
    return a == b and all(x.facts == y.facts for x, y in zip(a, b))


def extend(client, version, prefix, total, cancel, *, clock=monotonic, progress=lambda *args: None):
    """Read up to 300 more rows; reject any sign of an offset shift.

    Re-read both ends of the accepted prefix before the slice and re-read the
    head after it. These checks detect common shifts, not atomic DVR snapshots.
    A change inside unchecked spans may not be detectable from this API.
    """
    status, page, prove = _reader(client, version, total, cancel, clock, 3.0)
    status()
    start = len(prefix)
    edge = min(start, ANCHOR_ROWS)
    head = prefix[:edge]
    prove(0, head)
    if start > edge:
        prove(start - edge, prefix[-edge:])
    seen = {r.id for r in prefix}
    additions = []
    end = min(total, MAX_VISIBLE)
    planned = min(PAGE_ROWS, max(0, end - start))
    for _ in range(SLICE_PAGES):
        offset = start + len(additions)
        if offset >= end:
            break
        for item in page(offset, min(100, end - offset)):
            if item.id in seen:
                raise Shifted()
            seen.add(item.id)
            additions.append(item)
        progress(len(additions), planned)
    prove(0, head)
    return tuple(additions)


@dataclass(frozen=True)
class RecordingWindow:
    """Browse cursor only; positional evidence must never authorize a DVR action."""
    generation: int
    version: str
    total: int
    offset: int
    head: tuple[Recording, ...] = field(compare=False)
    items: tuple[Recording, ...] = field(compare=False)

    def choices(self):
        end = self.offset + len(self.items)
        result = []
        if end < self.total and end <= MAX_FILE_OFFSET:
            result.append(('recordings_page_older', end))
        if self.offset:
            result.append(('recordings_page_newer', max(0, self.offset - PAGE_ROWS)))
        if self.offset > PAGE_ROWS:
            result.append(('recordings_page_newest', 0))
        # Oldest keeps the last full-sized window, so its Newer link exactly
        # adjoins it without needing to retain a history of previous pages.
        tail = max(0, self.total - PAGE_ROWS)
        if self.offset < tail <= MAX_FILE_OFFSET and end < tail:
            result.append(('recordings_page_oldest', tail))
        return tuple(result)


def read_window(client, cursor, target, cancel, *, clock=monotonic, progress=lambda *args: None):
    """Read one adjoined/jump window, without retaining a catalogue-wide index."""
    if type(target) is not int or all(target != offset for _, offset in cursor.choices()):
        raise Shifted()
    status, page, prove = _reader(client, cursor.version, cursor.total, cancel, clock, 5.0)
    status()
    prove(0, cursor.head)
    edge = min(len(cursor.items), ANCHOR_ROWS)
    if cursor.offset or len(cursor.items) > edge:
        prove(cursor.offset + len(cursor.items) - edge, cursor.items[-edge:])
    # For a known position, a different ID/facts or the same ID elsewhere is
    # evidence of a changed feed. Unseen ranges are not a snapshot guarantee.
    known = {i: row for i, row in enumerate(cursor.head)}
    known.update(enumerate(cursor.items, cursor.offset))
    known_locations = {row.id: i for i, row in known.items()}
    art = ArtBuilder()
    seen = set()
    result = []
    for offset in range(target, min(target + PAGE_ROWS, cursor.total), 100):
        size = min(100, cursor.total - offset, target + PAGE_ROWS - offset)
        for i, row in enumerate(page(offset, size, art=art), offset):
            if (row.id in seen or (row.id in known_locations and known_locations[row.id] != i)
                    or (i in known and not _same_rows((row,), (known[i],)))):
                raise Shifted()
            seen.add(row.id)
            result.append(row)
        progress(len(result), min(PAGE_ROWS, cursor.total - target))
    prove(0, cursor.head)
    status()
    return tuple(result), art.freeze()


class OlderRecordings:
    """At most one active request chain; no timers, Kodi objects or disk I/O."""
    def __init__(self, window):
        self.w = window
        self.thread = None
        self.cancel = None
        self.intent = None
        self.target = None
        self._progress = None
        self.blocked = None
        self.notice = ''
        self.notice_scope = None
        self.results = SimpleQueue()

    def _current(self):
        w = self.w
        session = w._live_session
        config = w._development_config
        if w.view != 'Recordings' or session is None or config is None or w._development_blocked:
            return None
        window_method = getattr(session, 'recordings_window', None)
        archive = window_method() if window_method is not None else None
        if archive is not None:
            return session, config, archive.version, archive.total, archive.items, archive
        cursor_method = getattr(session, 'recordings_cursor', None)
        cursor = cursor_method() if cursor_method is not None else None
        return (session, config, *cursor) if cursor else None

    @staticmethod
    def _same(current, old):
        return (current is not None and old is not None
                and current[0] is old[0] and current[1:4] == old[1:4]
                and current[4] is old[4] and current[5:] == old[5:])

    @property
    def listing_progress(self):
        if self.intent is None or self.cancel is None or self.cancel.is_set():
            return None
        progress = self._progress
        if progress is not None and progress[0] is self.cancel:
            return 'sync_recordings_page', progress[1], progress[2]
        return 'sync_recordings', None, None

    def label(self):
        current = self._current()
        if self.intent is not None and self._same(current, self.intent):
            return 'recordings_stop_older'
        if self.thread is None and current is not None and not self._same(current, self.blocked):
            if len(current) == 5:
                return 'recordings_load_older'
            if current[5].choices():
                return 'recordings_page_browse'
        return None

    def choices(self):
        current = self._current()
        if self.label() == 'recordings_page_browse' and current is not None:
            return current[5].choices(), current
        return (), None

    def action(self, target=None, *, expected=None):
        current = self._current()
        if self._same(current, self.intent):
            self.close()
            return
        label = self.label()
        if current is None or label not in ('recordings_load_older', 'recordings_page_browse'):
            return
        scope = current[5] if len(current) > 5 else None
        if scope is not None and (not self._same(current, expected) or
                type(target) is not int or all(target != offset for _, offset in scope.choices())):
            return
        _, config, version, total, prefix = current[:5]
        cancel, results = Event(), self.results

        def progress(count, planned):
            self._progress = cancel, count, planned  # one immutable, token-bound scalar

        def worker():
            try:
                client = ChannelsMetadataClient(config.origin, namespace=config.namespace,
                                                expected_version=config.expected_version,
                                                request_budget=8 if scope is not None else 7, timeout=2)
                result = ('', read_window(client, scope, target, cancel, progress=progress) if scope is not None
                          else extend(client, version, prefix, total, cancel, progress=progress))
            except Shifted:
                result = ('recordings_older_changed', ())
            except Cancelled:
                result = ('', ())
            except Exception:
                result = ('recordings_older_unavailable', ())
            results.put(result)

        self.cancel, self.intent, self.notice, self.target = cancel, current, '', target
        self.thread = Thread(target=worker, daemon=True, name='HubOlderRecordings')
        self.thread.start()

    def poll(self):
        changed = False
        current = self._current()
        if self.notice_scope is not None and not self._same(current, self.notice_scope):
            self.notice = ''
            self.notice_scope = None
            changed = True
        if self.blocked is not None and not self._same(current, self.blocked):
            self.blocked = None
        if self.intent is not None and not self._same(current, self.intent):
            self.close()
            changed = True
        if self.thread is None:
            return changed
        try:
            notice, additions = self.results.get_nowait()
        except Empty:
            return changed
        old, target = self.intent, self.target
        self.thread = self.cancel = self.intent = self.target = None
        if self._same(current, old):
            self.notice = notice
            self.notice_scope = old if notice else None
            if notice == 'recordings_older_changed':
                self.blocked = old
            if additions:
                session, _, version, total, prefix = old[:5]
                if len(old) > 5:
                    items, art = additions
                    accepted = session.accept_recordings_window(old[5], target, items, art)
                else:
                    accepted = session.accept_older_recordings(version, total, prefix, additions)
                if accepted:
                    self.w._clear_search_cache()
        return True

    def close(self):
        if self.cancel is not None:
            self.cancel.set()
        self.intent = self.target = None
        self.notice = ''
        self.notice_scope = None
