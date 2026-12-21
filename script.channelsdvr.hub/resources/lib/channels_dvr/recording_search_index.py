"""On-demand, read-only provider collection for a bounded local title index."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
from threading import Condition, Thread
from time import monotonic, time
from uuid import uuid4

from .metadata_http import ChannelsMetadataClient, MetadataError, _origin
from .metadata_models import files_page
from .newbuild_compatibility import supported_build
from .recording_search_store import MAX_ROWS, WriterChanged, open_store
from .search import normalize_query, normalize_search_text

PAGE = 100
ANCHOR = 20
GROUP_PAGES = 25
MAX_REQUESTS = 580
MAX_RESPONSE = 512 * 1024
MAX_WIRE_BYTES = 192 * 1024 * 1024
MAX_SECONDS = 300
STALE_SECONDS = 24 * 3600
RETRY_SECONDS = 5 * 60
_PATHLIKE = re.compile(r'://|(?:^|\s)(?:/[^\s/]|[a-zA-Z]:[\\/]|\\\\)')
_TOKEN = re.compile(r'[A-Za-z0-9_.:-]{1,128}')


class Cancelled(Exception):
    pass


class Shifted(Exception):
    pass


class BudgetStop(Exception):
    pass


@dataclass(frozen=True)
class _Scope:
    key: str
    origin: str = field(repr=False)
    namespace: str = field(repr=False)
    expected: str
    version: str


@dataclass(frozen=True)
class _Request:
    sequence: int
    epoch: int
    connection: _Scope
    query: str


@dataclass(frozen=True)
class RecordingSearchResult:
    query: str
    items: tuple = ()
    indexed: int = 0
    total: int | None = None
    complete: bool = False
    building: bool = False
    stale: bool = False
    limited: bool = False
    status: str = 'unavailable'
    truncated: bool = False


def _scope(config, version):
    origin = _origin(config.origin)
    namespace, expected = config.namespace, config.expected_version
    if (type(namespace) is not str or _TOKEN.fullmatch(namespace) is None or ':' in namespace
            or not supported_build(version) or not supported_build(expected)):
        raise ValueError()
    key = sha256(json.dumps((origin, namespace, version), separators=(',', ':')).encode()).hexdigest()
    return _Scope(key, origin, namespace, expected, version)


def _id(value):
    return (value if type(value) is str and value not in ('.', '..')
            and _TOKEN.fullmatch(value) is not None else None)


def _label(value):
    if (type(value) is not str or not 0 < len(value) <= 256
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or _PATHLIKE.search(value)):
        return None
    return value


def _number(value, upper):
    return value is None or (type(value) is int and 0 <= value <= upper)


def _read_entries(raw, namespace):
    validated = files_page(raw, namespace)
    known = {r.id: r for r in validated.items}
    for item in raw['items']:
        ident = _id(item.get('ID')) if isinstance(item, dict) else None
        record = known.get(ident)
        if record is None:
            yield ident, None
            continue
        title, show = _label(record.title), _label(record.show)
        if (title is None or show is None or not _number(record.episode, 2**31-1)
                or not _number(record.season, 2**31-1)
                or type(record.created) is not int or not _number(record.created, 253402300799)):
            yield ident, None
            continue
        searchable = normalize_search_text(title + ' ' + show)
        if not searchable or len(searchable) > 1024:
            yield ident, None
            continue
        # Do not serialize the raw response, origin, file Paths, URLs, artwork,
        # descriptions, duration, progress or credentials into this index.
        yield ident, (title, show, record.season, record.episode, int(record.is_movie),
                      record.created, _id(record.progress_program), searchable)


def _digest(items):
    # Anchors are ephemeral. Digest the received fields, so a changed identity
    # or provider metadata cannot masquerade as the same observed anchor.
    payload = json.dumps(items, sort_keys=True, ensure_ascii=True, separators=(',', ':'))
    return sha256(payload.encode('ascii')).digest()


class _Collect:
    def __init__(self, scope, store, bank, token, check, *, client_factory, clock, emit):
        self.scope, self.store, self.bank, self.token = scope, store, bank, token
        self.check, self.clock, self.emit = check, clock, emit
        self.client_factory = client_factory
        self.deadline = clock() + MAX_SECONDS
        self.requests = self.bytes = self.indexed = 0
        self.total = None
        self.bad = False
        self.client = None

    def _request(self, fn, *args, **kwargs):
        self.check()
        if self.requests >= MAX_REQUESTS or self.clock() >= self.deadline or self.bytes >= MAX_WIRE_BYTES:
            raise BudgetStop()
        self.requests += 1
        try:
            value = fn(*args, **kwargs)
        finally:
            receipts = getattr(self.client, 'receipts', ())
            if receipts:
                size = receipts[-1].get('bytes')
                if type(size) is int and 0 <= size <= MAX_RESPONSE + 1:
                    self.bytes += size
        self.check()
        if self.clock() >= self.deadline or self.bytes > MAX_WIRE_BYTES:
            raise BudgetStop()
        return value

    def _status(self):
        status = self._request(self.client.verify_status)
        if (not isinstance(status, dict) or status.get('version') != self.scope.version
                or status.get('identity_verified') is not True):
            raise Shifted()

    def _page(self, offset, size, *, probe=False):
        raw = self._request(self.client.files_page, limit=size, offset=offset)
        total = raw.get('total') if type(raw) is dict else None
        if (type(total) is not int or not 0 <= total < 2**63 or not isinstance(raw.get('items'), list)
                or (self.total is not None and total != self.total)
                or len(raw['items']) != min(size, max(0, total - offset))):
            raise Shifted()
        if not probe:
            self.total = total
        return raw

    def _prove(self, offset, size, want):
        if _digest(self._page(offset, size, probe=True)['items']) != want:
            raise Shifted()

    def scan(self):
        head = tail = None
        for i in range((MAX_ROWS + PAGE - 1) // PAGE):
            offset = i * PAGE
            if i % GROUP_PAGES == 0:
                self.client = self.client_factory(self.scope.origin, namespace=self.scope.namespace,
                    expected_version=self.scope.expected, request_budget=GROUP_PAGES + 6,
                    max_bytes=MAX_RESPONSE, timeout=2)
                self._status()
                if head is not None:
                    self._prove(*head)
                    if tail != head:
                        self._prove(*tail)
            raw = self._page(offset, min(PAGE, MAX_ROWS - offset))
            data = raw['items']
            if data:
                width = min(len(data), ANCHOR)
                if head is None:
                    head = (0, width, _digest(data[:width]))
                tail = (offset + len(data) - width, width, _digest(data[-width:]))
            self.check()
            delta, invalid = self.store.append(self.bank, self.token,
                                                _read_entries(raw, self.scope.namespace))
            self.indexed += delta
            self.bad |= invalid
            self.emit(self, i)
            if offset + len(data) >= self.total:
                break
        if head is not None:
            self._prove(*head)
            if tail != head:
                self._prove(*tail)
        # The empty library must be verified at both ends too, not merely in
        # one initial response surrounded by matching version checks.
        elif self.total != 0 or self._page(0, 1, probe=True)['items']:
            raise Shifted()
        self._status()
        if self.total > MAX_ROWS:
            return 'limit'
        if self.bad or self.total != self.indexed:
            return 'partial'
        return 'ready'


class RecordingSearchIndex:
    """Lazy owner API; one SQLite/network worker, latest query wins in scope."""
    def __init__(self, profile, *, client_factory=ChannelsMetadataClient, clock=monotonic, wall=time):
        self.profile = profile
        self._client_factory, self._clock, self._wall = client_factory, clock, wall
        self._gate = Condition()
        self._thread = None
        self._closed = False
        self._request = None
        self._result = None
        self._seq = self._epoch = 0
        self._building_epoch = self._refresh_epoch = None
        self._retry_after = (None, 0.0)

    def request(self, config, version, query, *, refresh=False):
        try:
            connection = _scope(config, version)
            normalized = normalize_query(query)
            if not normalized or len(normalized) > 1024:
                return False
        except (AttributeError, MetadataError, TypeError, UnicodeError, ValueError):
            return False
        with self._gate:
            if self._closed:
                return False
            old = self._request
            same = old is not None and old.connection == connection
            active = same and old.epoch == self._building_epoch
            pending = same and old.epoch == self._refresh_epoch
            if same and old.query == normalized and (not refresh or active or pending):
                return True
            if not same or (refresh and not active and not pending):
                self._epoch += 1
                self._refresh_epoch = self._epoch if refresh else None
            self._seq += 1
            self._request = _Request(self._seq, self._epoch, connection, normalized)
            self._result = None
            if self._thread is None:
                self._thread = Thread(target=self._loop, daemon=True, name='HubRecordingTitleIndex')
                self._thread.start()
            self._gate.notify()
            return True

    def poll(self):
        with self._gate:
            result, self._result = self._result, None
            return result

    def cancel(self):
        with self._gate:
            self._epoch += 1
            self._request = self._result = None
            self._gate.notify()

    def close(self):
        with self._gate:
            self._closed = True
            self._request = self._result = None
            self._gate.notify()

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def _latest(self, req):
        with self._gate:
            latest = self._request
            if self._closed or latest is None or latest.epoch != req.epoch:
                raise Cancelled()
            return latest

    def _send(self, req, **values):
        with self._gate:
            if self._request is req and not self._closed:
                self._result = RecordingSearchResult(req.query, **values)
                return req.sequence
        return -1  # A changed term must never receive the previous term's result.

    def _values(self, store, req, *, status=None, building=False, old=False, stage=None,
                indexed=0, total=None, limited=False):
        found, cut, header = store.search(req.connection.key, req.connection.namespace,
                                          req.query.split(), stage=stage)
        complete = False
        stale = bool(old and header is not None)
        if header is not None:
            indexed, total, complete, storage_limited, observed, storage_stale = header
            stale |= bool(storage_stale) or not 0 <= self._wall() - observed <= STALE_SECONDS
            limited |= bool(storage_limited)
        if status is None:
            status = ('unavailable' if header is None else
                      'ready' if complete else 'limit' if limited else 'partial')
        return dict(items=found, indexed=indexed, total=total, complete=bool(complete),
                    building=building, stale=stale, status=status, limited=limited or cut,
                    truncated=cut), header

    def _update(self, store, req):
        with self._gate:
            self._latest(req)
            self._building_epoch = req.epoch
            if self._refresh_epoch == req.epoch:
                self._refresh_epoch = None
        token = uuid4().hex
        bank = None
        previous = None

        def emit(collector, index):
            nonlocal previous
            latest = self._latest(req)
            if previous == latest.sequence and index % GROUP_PAGES:
                return
            current, header = self._values(store, latest, status='building', building=True, old=True)
            if header is None or not header[2]:
                current, _ = self._values(store, latest, status='building', building=True,
                                            stage=(bank, token), indexed=collector.indexed,
                                            total=collector.total)
            previous = self._send(latest, **current)

        try:
            bank = store.start(token)
            collector = _Collect(req.connection, store, bank, token, lambda: self._latest(req),
                                 client_factory=self._client_factory, clock=self._clock, emit=emit)
            emit(collector, 0)
            try:
                status = collector.scan()
            except Shifted:
                status = 'changed'
            except BudgetStop:
                status = 'limit'
            except MetadataError as error:
                status = ('changed' if error.code == 'identity_mismatch' else
                          'partial' if collector.indexed else 'unavailable')
            self._latest(req)
            promoted = store.freeze(bank, token, req.connection.key, collector.indexed,
                                    collector.total, status == 'ready', status == 'limit',
                                    int(self._wall()), publish=status not in ('changed', 'unavailable'),
                                    check=lambda: self._latest(req))
            latest = self._latest(req)
            result, _ = self._values(store, latest, status=status, old=not promoted,
                                     total=collector.total if status != 'changed' else None,
                                     limited=status == 'limit')
            return self._send(latest, **result)
        except Exception:
            if bank is not None:
                try:
                    store.abort(bank, token)
                except Exception:
                    pass
            raise
        finally:
            with self._gate:
                if self._building_epoch == req.epoch:
                    self._building_epoch = None

    def _loop(self):
        consumed = -1
        while True:
            with self._gate:
                self._gate.wait_for(lambda: self._closed or (
                    self._request is not None and self._request.sequence != consumed))
                if self._closed:
                    return
                req = self._request
                force = req.epoch == self._refresh_epoch
            try:
                with open_store(self.profile, check=lambda: self._latest(req)) as store:
                    cached, header = self._values(store, req)
                    key, retry_at = self._retry_after
                    expired = (header is not None and header[2] and cached['stale']
                               and (key != req.connection.key or self._clock() >= retry_at))
                    hold = key == req.connection.key and self._clock() < retry_at
                    if not force and ((header is not None and not expired) or (header is None and hold)):
                        consumed = self._send(req, **cached)
                    else:
                        self._retry_after = (req.connection.key, self._clock() + RETRY_SECONDS)
                        consumed = self._update(store, req)
            except Cancelled:
                consumed = req.sequence
            except Exception as error:
                # Keep the exact approved local scope's existing publication
                # available even if the refresh was blocked by SQLite limits.
                try:
                    latest = self._latest(req)
                    limit = getattr(error, 'sqlite_errorcode', None) == 13  # SQLITE_FULL
                    status = ('changed' if isinstance(error, WriterChanged) else
                              'limit' if limit else 'unavailable')
                    with open_store(self.profile, check=lambda: self._latest(req)) as store:
                        if not isinstance(error, WriterChanged):
                            store.mark_stale(latest.connection.key)
                        result, _ = self._values(store, latest, status=status, old=True, limited=limit)
                    consumed = self._send(latest, **result)
                except Exception:
                    consumed = self._send(req, status='unavailable')
