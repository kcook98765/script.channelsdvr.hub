"""Explicit, read-only continuation of a verified newest-first prefix."""
from __future__ import annotations

from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

from .metadata_http import ChannelsMetadataClient, MetadataError
from .metadata_models import files_page
from .normalization import DataState

MAX_VISIBLE = 5000
SLICE_PAGES = 3
ANCHOR_ROWS = 20


class Shifted(Exception):
    """Offset coverage changed or could not be proven."""


class Cancelled(Exception):
    pass


def extend(client, version, prefix, total, cancel, *, clock=monotonic):
    """Read up to 300 more rows; reject any sign of an offset shift.

    Re-read both ends of the accepted prefix before the slice and re-read the
    head after it. These checks detect common shifts, not atomic DVR snapshots.
    A change inside unchecked spans may not be detectable from this API.
    """
    deadline = clock() + 3.0

    def check():
        if cancel.is_set():
            raise Cancelled()
        if clock() >= deadline:
            raise MetadataError('recordings_slice_timeout')

    def page(offset, size):
        check()
        raw = client.files_page(limit=size, offset=offset)
        check()
        if (not isinstance(raw, dict) or type(raw.get('total')) is not int
                or raw['total'] != total or not isinstance(raw.get('items'), list)
                or len(raw['items']) != size):
            raise Shifted()
        validated = files_page(raw, client.namespace)
        if validated.state != DataState.READY or len(validated.items) != size:
            raise Shifted()
        return validated.items

    def prove(offset, want):
        got = page(offset, len(want))
        if got != want or any(a.facts != b.facts for a, b in zip(got, want)):
            raise Shifted()

    check()
    client.verify_status()
    if client.reported_version != version:
        raise Shifted()
    start = len(prefix)
    edge = min(start, ANCHOR_ROWS)
    head = prefix[:edge]
    prove(0, head)
    if start > edge:
        prove(start - edge, prefix[-edge:])
    seen = {r.id for r in prefix}
    additions = []
    end = min(total, MAX_VISIBLE)
    for _ in range(SLICE_PAGES):
        offset = start + len(additions)
        if offset >= end:
            break
        for item in page(offset, min(100, end - offset)):
            if item.id in seen:
                raise Shifted()
            seen.add(item.id)
            additions.append(item)
    prove(0, head)
    return tuple(additions)


class OlderRecordings:
    """At most one active request chain; no timers, Kodi objects or disk I/O."""
    def __init__(self, window):
        self.w = window
        self.thread = None
        self.cancel = None
        self.intent = None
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
        cursor_method = getattr(session, 'recordings_cursor', None)
        cursor = cursor_method() if cursor_method is not None else None
        return (session, config, *cursor) if cursor else None

    @staticmethod
    def _same(current, old):
        return (current is not None and old is not None
                and current[0] is old[0] and current[1:4] == old[1:4]
                and current[4] is old[4])

    def label(self):
        current = self._current()
        if self.intent is not None and self._same(current, self.intent):
            return 'recordings_stop_older'
        if self.thread is None and current is not None and not self._same(current, self.blocked):
            return 'recordings_load_older'
        return None

    def action(self):
        current = self._current()
        if self._same(current, self.intent):
            self.close()
            return
        if self.label() != 'recordings_load_older' or current is None:
            return
        _, config, version, total, prefix = current
        cancel, results = Event(), self.results

        def worker():
            try:
                client = ChannelsMetadataClient(config.origin, namespace=config.namespace,
                                                expected_version=config.expected_version,
                                                request_budget=7, timeout=2)
                result = ('', extend(client, version, prefix, total, cancel))
            except Shifted:
                result = ('recordings_older_changed', ())
            except Cancelled:
                result = ('', ())
            except Exception:
                result = ('recordings_older_unavailable', ())
            results.put(result)

        self.cancel, self.intent, self.notice = cancel, current, ''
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
        old = self.intent
        self.thread = self.cancel = self.intent = None
        if self._same(current, old):
            self.notice = notice
            self.notice_scope = old if notice else None
            if notice == 'recordings_older_changed':
                self.blocked = old
            if additions:
                session, _, version, total, prefix = old
                session.accept_older_recordings(version, total, prefix, additions)
                self.w._clear_search_cache()
        return True

    def close(self):
        if self.cancel is not None:
            self.cancel.set()
        self.intent = None
        self.notice = ''
        self.notice_scope = None
